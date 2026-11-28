"""持续观察：采集与处理解耦的本地任务系统。

- Capture worker 只抓图、隐私处理、质量评估、落盘、入队；不运行 OWLv2/VLM。
- Processing worker 从 SQLite 队列取帧，做超分、VLM、身份关联；慢任务不会阻塞采集。
- 任务、队列、每帧处理状态均落库，刷新页面/服务重启后仍可追踪。
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from .classes import ObjectCatalog
from .config import Config, REPO_ROOT
from .db import Database
from .imaging import assess_image_quality
from .pipeline import FindyPipeline
from .privacy import PrivacyProcessor
from .sources import CaptureMeta, SourceError, create_source
from .superres import enhance_if_needed, process_memory_mb
from .util import sha256_bytes, to_iso, utc_now, utc_now_iso
from .vlm_capture import analyze_bytes, _pick
from .vlm_identity import VlmIdentityIngestor

log = logging.getLogger(__name__)


def _save_jpeg(image: Image.Image, path: Path, quality: int = 92) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=quality)
    path.write_bytes(buf.getvalue())


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def average_hash(image: Image.Image, size: int = 8) -> str:
    """64-bit average hash；用于场景变化触发，不做身份识别。"""
    small = image.convert("L").resize((size, size), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())
    avg = sum(pixels) / max(1, len(pixels))
    bits = "".join("1" if p >= avg else "0" for p in pixels)
    return f"{int(bits, 2):016x}"


def hash_distance(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 1.0
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1") / 64.0
    except ValueError:
        return 1.0


@dataclass
class TaskState:
    task_id: str | None = None
    state: str = "STOPPED"
    interval_seconds: float = 5.0
    cycles: int = 0
    successes: int = 0
    failures: int = 0
    last_success_at_utc: str | None = None
    last_error: str | None = None
    last_error_at_utc: str | None = None
    last_capture_id: int | None = None
    queue_depth: int = 0
    degraded_reason: str | None = None
    started_at_utc: str | None = None
    stopped_at_utc: str | None = None

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "state": self.state,
            "running": self.state in {"STARTING", "RUNNING", "DEGRADED", "STOPPING", "ERROR"},
            "interval_seconds": self.interval_seconds,
            "cycles": self.cycles,
            "successes": self.successes,
            "failures": self.failures,
            "last_success_at_utc": self.last_success_at_utc,
            "last_error": self.last_error,
            "last_error_at_utc": self.last_error_at_utc,
            "last_capture_id": self.last_capture_id,
            "queue_depth": self.queue_depth,
            "degraded_reason": self.degraded_reason,
            "started_at_utc": self.started_at_utc,
            "stopped_at_utc": self.stopped_at_utc,
        }


class ObservationStore:
    """单帧采集：原图本地保存 → 隐私门 → 质量 → 落盘 → capture/job 入库。"""

    def __init__(self, pipeline: FindyPipeline, cfg: Config):
        self.pipeline = pipeline
        self.cfg = cfg
        self.db = pipeline.db
        self.privacy = PrivacyProcessor(cfg)
        self.originals_dir = Path(cfg.data_dir) / "originals"

    def capture(self, jpeg: bytes, meta: CaptureMeta, *, task_id: str | None = None, enqueue: bool = True) -> dict:
        started = time.perf_counter()
        with Image.open(io.BytesIO(jpeg)) as im:
            image = im.convert("RGB")
        width, height = image.size
        received = utc_now_iso()
        raw_sha = sha256_bytes(jpeg)
        day = (meta.captured_at_utc or received)[:10].replace("-", "/")
        stamp = (meta.captured_at_utc or received).replace(":", "").replace("-", "")
        original_path = self.originals_dir / day / f"{stamp}_{raw_sha[:8]}.jpg"
        if self.cfg.privacy.store_original:
            _save_jpeg(image, original_path, quality=95)

        privacy = self.privacy.process(image, source_kind=meta.source or "unknown")
        processed = privacy.image
        if not privacy.passed:
            processed = Image.new("RGB", image.size, (0, 0, 0))
        quality = None
        if self.cfg.quality.enabled:
            quality = assess_image_quality(
                processed,
                blur_threshold=self.cfg.quality.blur_threshold,
                overexposed_ratio=self.cfg.quality.overexposed_ratio,
                underexposed_ratio=self.cfg.quality.underexposed_ratio,
            )
        image_path = self.cfg.images_dir / day / f"{stamp}_{raw_sha[:8]}.jpg"
        _save_jpeg(processed, image_path, quality=90)
        processed_bytes = image_path.read_bytes()
        capture_id, created = self.db.add_capture(
            {
                "camera_id": self.pipeline.camera_id,
                "device_seq": meta.device_seq,
                "captured_at_utc": meta.captured_at_utc,
                "captured_at_local": meta.captured_at_local,
                "epoch_s": meta.epoch_s,
                "time_synced": int(meta.time_synced),
                "time_source": meta.time_source,
                "uptime_ms": meta.uptime_ms,
                "received_at_utc": received,
                "file_path": _rel(image_path),
                "image_width": width,
                "image_height": height,
                "image_bytes": len(processed_bytes),
                "sha256": sha256_bytes(processed_bytes),
                "source_ref": meta.source_ref,
                "source_kind": meta.source if meta.source in {"esp32", "replay", "upload", "android", "webcam"} else "unknown",
                "device_id": meta.device_id,
                "task_id": task_id,
                "status": "captured" if privacy.passed else "privacy_failed",
                "quality_json": json.dumps(quality.to_dict(), ensure_ascii=False) if quality else None,
                "privacy_status": privacy.status,
                "privacy_json": json.dumps(privacy.metadata(), ensure_ascii=False),
                "original_path": _rel(original_path) if self.cfg.privacy.store_original else None,
                "processing_status": "queued" if privacy.passed else "failed",
                "phash": average_hash(processed),
                "processing_error": privacy.error,
            }
        )
        if not created:
            existing = self.db.get_capture(capture_id) or {}
            return {"ok": True, "duplicate": True, "capture": existing, "privacy": privacy.metadata()}
        if privacy.passed:
            if not enqueue:
                self.db.update_capture_processing(capture_id, processing_status="processing")
            elif self.db.queue_depth() >= int(self.cfg.processing.max_queue):
                self.db.update_capture_processing(
                    capture_id,
                    processing_status="skipped",
                    skip_reason="queue_full",
                    processing_finished_at_utc=utc_now_iso(),
                )
            else:
                self.db.enqueue_processing(capture_id, task_id)
        else:
            self.db.update_capture_processing(
                capture_id,
                processing_status="failed",
                processing_finished_at_utc=utc_now_iso(),
                skip_reason="privacy_failed",
            )
        elapsed = int((time.perf_counter() - started) * 1000)
        return {
            "ok": privacy.passed,
            "duplicate": False,
            "capture_id": capture_id,
            "capture": self.db.get_capture(capture_id),
            "privacy": privacy.metadata(),
            "quality": quality.to_dict() if quality else None,
            "elapsed_ms": elapsed,
        }


class ObservationProcessor:
    def __init__(
        self,
        pipeline: FindyPipeline,
        cfg: Config,
        catalog: ObjectCatalog,
        *,
        vlm_callable: Callable[..., dict] | None = None,
    ):
        self.pipeline = pipeline
        self.cfg = cfg
        self.catalog = catalog
        self.db = pipeline.db
        self.privacy = PrivacyProcessor(cfg)
        self.ingestor = VlmIdentityIngestor(pipeline, cfg, catalog)
        self.vlm_callable = vlm_callable or analyze_bytes
        self._custom_vlm = vlm_callable is not None

    def _last_vlm_state(self) -> tuple[str | None, str | None]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT phash, processing_finished_at_utc FROM captures"
                " WHERE vlm_provider IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return (
            row["phash"] if row else None,
            row["processing_finished_at_utc"] if row else None,
        )

    def prepare_for_recognition(self, capture: dict) -> dict[str, Any]:
        """统一入口：隐私图 → 质量触发超分 → 再验隐私。

        所有识别入口（自动处理队列、手动抓拍、重处理）都必须使用同一份增强图，
        避免“展示图超分了、识别仍用原图”的链路分叉。
        """
        capture_id = int(capture["id"])
        path = Path(str(capture.get("file_path") or ""))
        if not path.is_absolute():
            path = REPO_ROOT / path
        if not path.exists():
            return {"ok": False, "stage": "image", "error": "处理图不存在"}
        processed_bytes = path.read_bytes()
        with Image.open(io.BytesIO(processed_bytes)) as im:
            original_image = im.convert("RGB")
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
            enhanced_path.write_bytes(enhanced)
        else:
            enhanced_path = path
        with Image.open(io.BytesIO(enhanced)) as im:
            enhanced_image = im.convert("RGB")
        verify = self.privacy.verify_enhanced(
            enhanced_image, source_kind=str(capture.get("source_kind") or "unknown")
        )
        self.db.update_capture_processing(
            capture_id,
            enhanced_path=_rel(enhanced_path),
            superres_json=json.dumps(sr_meta, ensure_ascii=False),
            privacy_json=json.dumps(verify.metadata(), ensure_ascii=False),
        )
        log.info(
            "recognition_chain capture=%s privacy=%s enhanced=%s src=%sx%s out=%sx%s "
            "scale=%s sr_ms=%s privacy_ms=%s reason=%s",
            capture_id,
            verify.status,
            sr_meta.get("method"),
            sr_meta.get("input_width"),
            sr_meta.get("input_height"),
            sr_meta.get("output_width"),
            sr_meta.get("output_height"),
            sr_meta.get("scale"),
            sr_meta.get("elapsed_ms"),
            verify.elapsed_ms,
            sr_meta.get("reason"),
        )
        if not verify.passed:
            self.db.update_capture_processing(
                capture_id,
                privacy_status="failed",
                processing_error=verify.error or "增强图隐私校验失败",
            )
            return {
                "ok": False,
                "stage": "privacy",
                "error": verify.error or "增强图隐私校验失败",
                "superres": sr_meta,
                "privacy": verify.metadata(),
                "metrics": {
                    "superres_ms": int(sr_meta.get("elapsed_ms") or 0),
                    "privacy_ms": int(verify.elapsed_ms or 0),
                },
            }
        return {
            "ok": True,
            "bytes": enhanced,
            "image": enhanced_image,
            "original_image": original_image,
            "enhanced_path": enhanced_path,
            "superres": sr_meta,
            "privacy": verify.metadata(),
            "metrics": {
                "superres_ms": int(sr_meta.get("elapsed_ms") or 0),
                "privacy_ms": int(verify.elapsed_ms or 0),
            },
        }

    def process_job(self, job: dict) -> dict[str, Any]:
        started = time.perf_counter()
        capture_id = int(job["capture_id"])
        capture = self.db.get_capture(capture_id)
        if not capture:
            self.db.finish_processing_job(int(job["id"]), status="failed", error="capture 不存在")
            return {"ok": False, "error": "capture 不存在"}
        if capture.get("privacy_status") != "passed":
            self.db.finish_processing_job(
                int(job["id"]), status="failed", stage="privacy",
                error=capture.get("processing_error") or "隐私门未通过",
            )
            self.db.update_capture_processing(
                capture_id, processing_status="failed", processing_finished_at_utc=utc_now_iso(),
                skip_reason="privacy_failed",
            )
            return {"ok": False, "stage": "privacy"}
        self.db.update_capture_processing(
            capture_id, processing_status="processing",
            processing_started_at_utc=utc_now_iso(),
        )
        prepared = self.prepare_for_recognition(capture)
        metrics: dict[str, int] = dict(prepared.get("metrics") or {})
        if not prepared.get("ok"):
            stage = str(prepared.get("stage") or "privacy")
            self.db.update_capture_processing(
                capture_id, processing_status="failed",
                processing_finished_at_utc=utc_now_iso(),
                processing_error=prepared.get("error") or "增强图隐私校验失败",
                skip_reason="privacy_failed" if stage == "privacy" else None,
            )
            self.db.finish_processing_job(
                int(job["id"]), status="failed", stage=stage,
                error=prepared.get("error") or "处理失败", metrics=metrics,
            )
            return {"ok": False, "stage": stage}
        enhanced = prepared["bytes"]
        enhanced_image = prepared["image"]
        sr_meta = prepared.get("superres") or {}
        enhanced_path = prepared.get("enhanced_path")


        # 场景变化 / 最小云调用间隔：相似帧跳过昂贵调用，但 capture 与状态保留。
        last_hash, last_vlm_at = self._last_vlm_state()
        change = hash_distance(str(capture.get("phash") or ""), last_hash)
        skip_reason: str | None = None
        if not self.cfg.vision.auto_vlm_enabled:
            skip_reason = "vlm_disabled"
        elif not self._custom_vlm and _pick(self.cfg) is None:
            skip_reason = "vlm_unconfigured"
        elif last_vlm_at:
            try:
                from datetime import datetime, timezone

                elapsed = (utc_now() - datetime.fromisoformat(last_vlm_at.replace("Z", "+00:00"))).total_seconds()
            except (ValueError, TypeError):
                elapsed = 1e9
            if change < self.cfg.vision.scene_change_threshold and elapsed < self.cfg.vision.vlm_min_interval_seconds:
                skip_reason = "no_scene_change"
        self.db.update_capture_processing(
            capture_id, enhanced_path=_rel(enhanced_path),
            superres_json=json.dumps(sr_meta, ensure_ascii=False),
            scene_change_score=round(change, 4),
        )
        if skip_reason:
            self.db.update_capture_processing(
                capture_id, processing_status="skipped", skip_reason=skip_reason,
                processing_finished_at_utc=utc_now_iso(),
            )
            self.db.finish_processing_job(
                int(job["id"]), status="skipped", stage="vlm", skip_reason=skip_reason,
                metrics=metrics,
            )
            return {"ok": True, "skipped": skip_reason}
        result = self.vlm_callable(
            enhanced,
            self.cfg,
            capture_id=capture_id,
        )
        vlm_latency = int(float(result.get("latency_ms") or 0))
        metrics["vlm_latency_ms"] = vlm_latency
        self.db.add_vlm_observation(
            {
                "capture_id": capture_id,
                "provider": result.get("provider"),
                "model_id": result.get("model_id"),
                "status": "ok" if result.get("ok") else "error",
                "detections_json": json.dumps(result.get("detections") or [], ensure_ascii=False),
                "latency_ms": vlm_latency,
                "cost_cny": result.get("cost_cny"),
                "error": result.get("error"),
                "raw_text": result.get("raw_text"),
                "created_at_utc": utc_now_iso(),
            }
        )
        if not result.get("ok"):
            self.db.update_capture_processing(
                capture_id, processing_status="failed",
                processing_finished_at_utc=utc_now_iso(),
                processing_error=result.get("error") or "VLM 识别失败",
            )
            self.db.finish_processing_job(
                int(job["id"]), status="failed", stage="vlm",
                error=result.get("error") or "VLM 识别失败", metrics=metrics,
            )
            return {"ok": False, "stage": "vlm", "error": result.get("error")}
        ingest_started = time.perf_counter()
        ingested = self.ingestor.ingest(
            capture_id=capture_id,
            image=enhanced_image,
            vlm_result=result,
            provider=result.get("provider"),
            model_id=result.get("model_id"),
        )
        metrics["identity_ms"] = int((time.perf_counter() - ingest_started) * 1000)
        metrics["total_ms"] = int((time.perf_counter() - started) * 1000)
        # 只有通过隐私、VLM 成功且来源可信的观察才算有效机会。
        source_kind = str(capture.get("source_kind") or "unknown")
        self.db.record_opportunity(
            camera_id=int(capture["camera_id"]),
            capture_id=capture_id,
            observed_at_utc=capture.get("captured_at_utc"),
            source_kind=source_kind,
            valid=source_kind in set(self.cfg.lifecycle.valid_sources),
        )
        self.db.update_capture_processing(
            capture_id, processing_status="done", status="ok",
            processing_finished_at_utc=utc_now_iso(),
            vlm_provider=result.get("provider"), vlm_model=result.get("model_id"),
        )
        self.db.finish_processing_job(
            int(job["id"]), status="done", stage="identity", metrics=metrics
        )
        return {"ok": True, "ingest": ingested.to_dict(), "superres": sr_meta}


class ProcessingWorker:
    def __init__(self, processor: ObservationProcessor, *, poll_seconds: float = 0.2):
        self.processor = processor
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def recover(self) -> None:
        with self.processor.db.connect() as conn:
            conn.execute(
                "UPDATE processing_jobs SET status='queued', error=COALESCE(error, '服务重启后重新排队')"
                " WHERE status='running'"
            )
            conn.execute(
                "UPDATE captures SET processing_status='queued' WHERE processing_status='processing'"
            )

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return False
        self.recover()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="findy-processing", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> bool:
        if not (self._thread and self._thread.is_alive()):
            return False
        self._stop.set()
        self._thread.join(timeout=10)
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = self.processor.db.next_queued_job()
            if job is None:
                self._stop.wait(self.poll_seconds)
                continue
            try:
                result = self.processor.process_job(job)
                max_attempts = max(1, int(self.processor.cfg.processing.max_attempts))
                attempts = int(job.get("attempts") or 1)
                if (
                    not result.get("ok")
                    and result.get("stage") != "privacy"
                    and attempts < max_attempts
                ):
                    error = str(result.get("error") or result.get("stage") or "处理失败")
                    self.processor.db.requeue_processing_job(int(job["id"]), error)
                    self.processor.db.update_capture_processing(
                        int(job["capture_id"]),
                        processing_status="queued",
                        processing_error=error,
                    )
            except Exception as exc:
                log.exception("处理任务异常")
                max_attempts = max(1, int(self.processor.cfg.processing.max_attempts))
                attempts = int(job.get("attempts") or 1)
                if attempts < max_attempts:
                    self.processor.db.requeue_processing_job(
                        int(job["id"]), f"{type(exc).__name__}: {exc}"
                    )
                else:
                    self.processor.db.finish_processing_job(
                        int(job["id"]), status="failed", stage="exception",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    try:
                        self.processor.db.update_capture_processing(
                            int(job["capture_id"]), processing_status="failed",
                            processing_finished_at_utc=utc_now_iso(),
                            processing_error=f"{type(exc).__name__}: {exc}",
                        )
                    except Exception:
                        log.exception("更新 capture 处理错误失败")


class ContinuousObservationService:
    """持续采集线程 + 处理 worker；任务状态持久化。"""

    def __init__(
        self,
        pipeline: FindyPipeline,
        cfg: Config,
        catalog: ObjectCatalog,
        *,
        processor: ObservationProcessor | None = None,
        interval_seconds: float | None = None,
    ):
        self.pipeline = pipeline
        self.cfg = cfg
        self.store = ObservationStore(pipeline, cfg)
        self.processor = processor or ObservationProcessor(pipeline, cfg, catalog)
        self.worker = ProcessingWorker(self.processor)
        self.interval = max(0.1, float(interval_seconds or cfg.capture.interval_seconds))
        self.state = TaskState(interval_seconds=self.interval)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._source = None
        self._source_error: str | None = None
        self.on_capture = None

    def source(self):
        if self._source is not None:
            return self._source
        try:
            self._source = create_source(self.cfg.capture, self.cfg.app, REPO_ROOT)
            self._source_error = None
        except SourceError as exc:
            self._source_error = str(exc)
            raise
        return self._source

    def reset_source(self) -> None:
        self._source = None
        self._source_error = None

    def capture_once(self) -> dict:
        with self._lock:
            try:
                frame = self.source().capture()
            except SourceError as exc:
                return {"ok": False, "error": str(exc), "capture_id": 0}
            except Exception as exc:
                log.exception("连续观察采集源异常")
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "capture_id": 0}
            try:
                return self.store.capture(frame.jpeg, frame.meta, task_id=self.state.task_id)
            except Exception as exc:
                log.exception("连续观察入库异常")
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "capture_id": 0}

    def start(self) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return {"started": False, "service": self.status()}
            self._stop.clear()
            task = self.pipeline.db.create_capture_task(
                f"task-{to_iso(utc_now())}-{uuid.uuid4().hex[:6]}", self.interval
            )
            task_id = str(task.get("id"))
            self.state = TaskState(
                task_id=task_id, state="STARTING", interval_seconds=self.interval,
                started_at_utc=utc_now_iso(),
            )
            self.pipeline.db.update_capture_task(task_id, state="STARTING", started_at_utc=self.state.started_at_utc)
            self._thread = threading.Thread(target=self._loop, name="findy-continuous-capture", daemon=True)
            self._thread.start()
            self.worker.start()
            self.state.state = "RUNNING"
            self.pipeline.db.update_capture_task(task_id, state="RUNNING")
            self._persist()
            return {"started": True, "service": self.status()}

    def pause(self) -> dict:
        self.stop()
        self.pipeline.db.meta_set("observe.paused", "1")
        self.state.state = "PAUSED"
        self.state.degraded_reason = "用户已暂停观察；不会继续采集"
        return {"paused": True, "service": self.status()}

    def resume(self, *, clear_pause: bool = True) -> dict:
        if clear_pause:
            self.pipeline.db.meta_set("observe.paused", "0")
        self.state.degraded_reason = None
        return self.start()

    def stop(self) -> dict:
        with self._lock:
            if self._thread is None:
                return {"stopped": False, "service": self.status()}
            if not self._thread.is_alive():
                self.state.state = "STOPPED"
                self.state.stopped_at_utc = self.state.stopped_at_utc or utc_now_iso()
                if self.state.task_id:
                    self.pipeline.db.update_capture_task(
                        self.state.task_id, state="STOPPED", stopped_at_utc=self.state.stopped_at_utc
                    )
                self._thread = None
                return {"stopped": False, "service": self.status()}
            self.state.state = "STOPPING"
            self._stop.set()
            thread = self._thread
        thread.join(timeout=max(5.0, self.interval + 5))
        self.state.state = "STOPPED"
        self.state.stopped_at_utc = utc_now_iso()
        if self.state.task_id:
            self.pipeline.db.update_capture_task(
                self.state.task_id, state="STOPPED", stopped_at_utc=self.state.stopped_at_utc,
                last_error=self.state.last_error, last_error_at_utc=self.state.last_error_at_utc,
            )
        self._persist()
        self._thread = None
        return {"stopped": True, "service": self.status()}

    def _persist(self) -> None:
        if not self.state.task_id:
            return
        self.pipeline.db.update_capture_task(
            self.state.task_id,
            state=self.state.state,
            cycles=self.state.cycles,
            successes=self.state.successes,
            failures=self.state.failures,
            last_success_at_utc=self.state.last_success_at_utc,
            last_error=self.state.last_error,
            last_error_at_utc=self.state.last_error_at_utc,
            last_capture_id=self.state.last_capture_id,
            queue_depth=self.pipeline.db.queue_depth(),
            interval_seconds=self.interval,
        )

    def _loop(self) -> None:
        log.info("持续观察启动：间隔 %.1fs，task=%s", self.interval, self.state.task_id)
        consecutive = 0
        while not self._stop.is_set():
            tick = time.perf_counter()
            result = self.capture_once()
            self.state.cycles += 1
            if result.get("ok") and not result.get("duplicate"):
                consecutive = 0
                self.state.successes += 1
                self.state.last_success_at_utc = utc_now_iso()
                self.state.last_capture_id = int(result.get("capture_id") or 0) or None
                self.state.last_error = None
                if self.state.state == "DEGRADED":
                    self.state.state = "RUNNING"
            else:
                consecutive += 1
                self.state.failures += 1
                self.state.last_error = str(result.get("error") or "采集或隐私处理失败")
                self.state.last_error_at_utc = utc_now_iso()
                self.state.state = "DEGRADED" if consecutive < 3 else "ERROR"
                self._source = None
            self.state.queue_depth = self.pipeline.db.queue_depth()
            self._persist()
            if self.on_capture:
                try:
                    self.on_capture(result)
                except Exception:
                    log.exception("采集回调失败")
            elapsed = time.perf_counter() - tick
            self._stop.wait(max(0.05, self.interval - elapsed))
        self.state.state = "STOPPED"
        self._persist()
        log.info("持续观察停止")

    def status(self) -> dict:
        jobs = self.pipeline.db.processing_stats()
        paused = self.pipeline.db.meta_get("observe.paused", "0") == "1"
        if self.state.state in {"RUNNING", "DEGRADED", "STARTING", "STOPPING"}:
            if self._thread is None or not self._thread.is_alive():
                self.state.state = "ERROR"
                self.state.last_error = self.state.last_error or "观察线程意外退出"
        return {
            **self.state.to_dict(),
            "paused": paused,
            "auto_observe": bool(getattr(self.cfg.capture, "auto_observe", True)),
            "queue": jobs,
            "source": self.cfg.capture.source,
            "last_error": self.state.last_error or (jobs.get("last_job") or {}).get("error"),
        }

    def restore_latest_task(self) -> None:
        """服务重启后只恢复展示的历史任务状态，不自动重启采集。"""
        task = self.pipeline.db.latest_capture_task()
        if not task:
            return
        self.state.task_id = task.get("id")
        self.state.state = "STOPPED"
        self.state.interval_seconds = float(task.get("interval_seconds") or self.interval)
        self.state.cycles = int(task.get("cycles") or 0)
        self.state.successes = int(task.get("successes") or 0)
        self.state.failures = int(task.get("failures") or 0)
        self.state.last_success_at_utc = task.get("last_success_at_utc")
        self.state.last_error = task.get("last_error")
        self.state.last_error_at_utc = task.get("last_error_at_utc")
        self.state.last_capture_id = task.get("last_capture_id")
        self.state.started_at_utc = task.get("started_at_utc")
        self.state.stopped_at_utc = task.get("stopped_at_utc")
        self.state.degraded_reason = (
            "服务重启前的任务已停止，不会自动重启" if task.get("state") != "STOPPED" else None
        )
