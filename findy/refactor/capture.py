"""Capture & Privacy Engine v8.

Single entry point for ESP32, webcam, replay and user uploads.  It writes the
canonical ``captures`` row, applies privacy processing, quality assessment,
optional enhancement, verifies the enhanced image again, and enqueues exactly
one ``vision_jobs`` row.  It does not perform recognition or identity work.
"""

from __future__ import annotations

import io
import json
import logging
import time
from pathlib import Path

from PIL import Image

from ..config import Config, REPO_ROOT
from ..db import Database
from ..imaging import assess_image_quality, load_image, save_bytes
from ..privacy import PrivacyProcessor
from ..sources import CaptureMeta
from ..superres import enhance_if_needed
from ..util import sha256_bytes, utc_now_iso
from .store import V8Store

log = logging.getLogger(__name__)


def _resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else REPO_ROOT / p


class V8CaptureEngine:
    def __init__(self, cfg: Config, db: Database, *, camera_id: int | None = None):
        self.cfg = cfg
        self.db = db
        self.store = V8Store(db)
        self.privacy = PrivacyProcessor(cfg)
        self.camera_id = camera_id or db.ensure_camera(
            name="v8-default",
            source="multi",
            model="capture-engine-v8",
            width=0,
            height=0,
            tz_name=cfg.app.tz,
        )
        self.originals_dir = Path(cfg.data_dir) / "originals"
        self.images_dir = Path(cfg.images_dir)
        self.crops_dir = Path(cfg.crops_dir)

    # ---------------- capture ----------------
    def capture(
        self,
        jpeg: bytes,
        meta: CaptureMeta,
        *,
        task_id: str | None = None,
        enqueue: bool = True,
        retain_original: bool | None = None,
        cloud_authorized: bool | None = None,
    ) -> dict:
        started = time.perf_counter()
        image = load_image(jpeg)
        width, height = image.size
        received = utc_now_iso()
        raw_sha = sha256_bytes(jpeg)
        source_kind = meta.source if meta.source in {
            "esp32", "replay", "upload", "android", "webcam", "esp32_serial"
        } else "unknown"

        day = (meta.captured_at_utc or received)[:10].replace("-", "/")
        stamp = (meta.captured_at_utc or received).replace(":", "").replace("-", "")
        original_path: Path | None = None
        keep_original = (
            bool(getattr(self.cfg.privacy, "retain_original", False))
            if retain_original is None
            else bool(retain_original)
        )
        if keep_original:
            original_path = self.originals_dir / day / f"{stamp}_{raw_sha[:8]}.jpg"
            save_bytes(original_path, jpeg)

        privacy = self.privacy.process(image, source_kind=source_kind)
        processed = privacy.image
        privacy_meta = privacy.metadata()
        privacy_passed = bool(privacy.passed)
        if source_kind == "esp32_serial":
            # The frame was already masked on the ESP32 and independently
            # verified pixel-by-pixel by the serial bridge before reaching us.
            # Without that evidence the frame must NOT be persisted or uploaded.
            if not meta.device_privacy:
                privacy_passed = False
                privacy_meta.update({
                    "status": "failed",
                    "passed": False,
                    "error": "串口采集缺少 ESP32 设备隐私处理证据，禁止上传",
                })
            else:
                device_evidence = meta.device_privacy.get("device") or {}
                privacy_meta["device"] = device_evidence
                privacy_meta["host_verification"] = meta.device_privacy.get("host_verification") or {}
                privacy_meta["device_metrics"] = meta.device_metrics or {}
                methods = list(privacy_meta.get("methods") or [])
                for method in ("esp32_device_fixed_regions", "host_verify_regions"):
                    if method not in methods:
                        methods.append(method)
                privacy_meta["methods"] = methods
                privacy_meta["raw_retained"] = False
        if not privacy_passed:
            processed = Image.new("RGB", image.size, (0, 0, 0))

        quality = None
        if self.cfg.quality.enabled:
            quality = assess_image_quality(
                processed,
                blur_threshold=self.cfg.quality.blur_threshold,
                overexposed_ratio=self.cfg.quality.overexposed_ratio,
                underexposed_ratio=self.cfg.quality.underexposed_ratio,
            )

        image_path = self.images_dir / day / f"{stamp}_{raw_sha[:8]}.jpg"
        buf = io.BytesIO()
        processed.convert("RGB").save(buf, format="JPEG", quality=90)
        save_bytes(image_path, buf.getvalue())

        capture_id, created = self.db.add_capture(
            {
                "camera_id": self.camera_id,
                "device_seq": meta.device_seq,
                "captured_at_utc": meta.captured_at_utc,
                "captured_at_local": meta.captured_at_local,
                "epoch_s": meta.epoch_s,
                "time_synced": int(meta.time_synced),
                "time_source": meta.time_source,
                "uptime_ms": meta.uptime_ms,
                "received_at_utc": received,
                "file_path": self._relative(image_path),
                "image_width": width,
                "image_height": height,
                "image_bytes": len(buf.getvalue()),
                "sha256": sha256_bytes(buf.getvalue()),
                "source_ref": meta.source_ref,
                "source_kind": source_kind,
                "device_id": meta.device_id,
                "task_id": task_id,
                "status": "captured" if privacy_passed else "privacy_failed",
                "quality_json": json.dumps(
                    {
                        **(quality.to_dict() if quality else {}),
                        **({"motion": meta.motion} if getattr(meta, "motion", None) else {}),
                    },
                    ensure_ascii=False,
                ) if (quality or getattr(meta, "motion", None)) else None,
                "privacy_status": privacy.status,
                "privacy_json": json.dumps(privacy_meta, ensure_ascii=False),
                "original_path": self._relative(original_path) if original_path else None,
                "processing_status": "v2_queued" if privacy_passed else "failed",
                "processing_error": privacy.error,
                "phash": None,
                "pipeline_version": "v8",
                "vlm_upload_authorized": int(
                    bool(self.cfg.vision.v2_cloud_upload_authorized)
                    if cloud_authorized is None
                    else bool(cloud_authorized)
                ),
            }
        )
        if not created:
            return {
                "ok": True,
                "duplicate": True,
                "capture_id": capture_id,
                "capture": self.db.get_capture(capture_id),
                "privacy": privacy_meta,
            }

        queued = False
        if privacy_passed and enqueue:
            job = self.store.enqueue_vision_job(capture_id)
            queued = True
        elif privacy_passed:
            self.db.update_capture_processing(capture_id, processing_status="v2_captured")
        else:
            self.db.update_capture_processing(
                capture_id,
                processing_status="failed",
                processing_finished_at_utc=utc_now_iso(),
                skip_reason="privacy_failed",
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": bool(privacy_passed),
            "duplicate": False,
            "capture_id": capture_id,
            "queued": queued,
            "privacy": privacy_meta,
            "quality": quality.to_dict() if quality else None,
            "capture": self.db.get_capture(capture_id),
            "elapsed_ms": elapsed_ms,
        }

    def _relative(self, path: Path | None) -> str | None:
        if path is None:
            return None
        try:
            return str(path.relative_to(REPO_ROOT))
        except ValueError:
            return str(path)

    # ---------------- recognition preparation ----------------
    def prepare_for_vision(self, capture: dict) -> dict:
        if str(capture.get("pipeline_version") or "") != "v8":
            return {"ok": False, "stage": "capture", "error": "不是 v8 采集的帧"}
        if capture.get("privacy_status") != "passed":
            return {"ok": False, "stage": "privacy", "error": "隐私门未通过"}
        path = _resolve(str(capture.get("file_path") or ""))
        # R0/R1 privacy guard: the historical unredacted originals under
        # data/originals must never enter the upload path.  This is a runtime
        # enforcement of the marker recorded in docs/privacy/.
        try:
            from ..privacy_guard import assert_not_uploadable

            assert_not_uploadable(path, context="v8 prepare_for_vision")
        except Exception as guard_exc:  # ProtectedMediaError or import issue
            if type(guard_exc).__name__ == "ProtectedMediaError":
                return {"ok": False, "stage": "privacy_guard", "error": str(guard_exc)}
            raise
        if not path.exists():
            return {"ok": False, "stage": "image", "error": "处理图不存在"}
        processed_bytes = path.read_bytes()
        quality_flags: list[str] = []
        try:
            quality = json.loads(capture.get("quality_json") or "{}")
            quality_flags = list(quality.get("flags") or [])
        except (TypeError, ValueError):
            pass
        enhanced, sr_meta = enhance_if_needed(
            processed_bytes,
            enabled=self.cfg.superres.enabled,
            min_edge=self.cfg.superres.min_edge,
            blur_threshold=self.cfg.superres.blur_threshold,
            quality_flags=quality_flags,
            quality=self.cfg.superres.jpeg_quality,
            max_scale=self.cfg.superres.max_scale,
        )
        if sr_meta.get("used"):
            enhanced_path = path.with_name(path.stem + "_sr.jpg")
            save_bytes(enhanced_path, enhanced)
        else:
            enhanced_path = path
        with Image.open(io.BytesIO(enhanced)) as im:
            enhanced_image = im.convert("RGB")
        verify = self.privacy.verify_enhanced(
            enhanced_image, source_kind=str(capture.get("source_kind") or "unknown")
        )
        # Keep the original (device) privacy evidence and add the enhanced-image
        # re-verification to it: overwriting privacy_json here used to erase the
        # ESP32 frame id / mask boxes from the audit trail.
        merged_privacy: dict = {}
        try:
            merged_privacy = json.loads(capture.get("privacy_json") or "{}")
        except (TypeError, ValueError):
            merged_privacy = {}
        verify_meta = verify.metadata()
        original_regions = list(merged_privacy.get("regions") or [])
        device_evidence = merged_privacy.get("device")
        merged_privacy.update(verify_meta)
        if original_regions:
            merged_regions = list(verify_meta.get("regions") or [])
            for region in original_regions:
                if region not in merged_regions:
                    merged_regions.append(region)
            merged_privacy["regions"] = merged_regions
        if device_evidence:
            merged_privacy["device"] = device_evidence
            merged_privacy["device_verified_before_enhance"] = True
        self.db.update_capture_processing(
            capture.get("id"),
            enhanced_path=self._relative(enhanced_path),
            superres_json=json.dumps(sr_meta, ensure_ascii=False),
            privacy_json=json.dumps(merged_privacy, ensure_ascii=False),
        )
        if not verify.passed:
            return {
                "ok": False,
                "stage": "privacy",
                "error": verify.error or "增强图隐私校验失败",
                "superres": sr_meta,
                "privacy": verify.metadata(),
            }
        return {
            "ok": True,
            "bytes": enhanced,
            "image": enhanced_image,
            "enhanced_path": enhanced_path,
            "superres": sr_meta,
            "privacy": verify.metadata(),
            "metrics": {"superres_ms": int(sr_meta.get("elapsed_ms") or 0),
                        "privacy_ms": int(verify.elapsed_ms or 0)},
        }
