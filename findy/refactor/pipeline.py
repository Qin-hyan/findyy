"""v8 orchestration: Capture -> Vision -> Observation -> Identity -> Memory."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from ..config import REPO_ROOT, Config
from ..db import Database
from ..sources import Frame, SourceError, create_source
from ..util import utc_now_iso
from .capture import V8CaptureEngine
from .identity import ObjectIdentityEngine
from .memory import V8MemoryEngine
from .observations import V8ObservationEngine
from .store import V8Store
from .vision import analyze_vision

log = logging.getLogger(__name__)


class V8VisionPipeline:
    def __init__(
        self,
        cfg: Config,
        db: Database,
        *,
        capture_engine: V8CaptureEngine | None = None,
        observation_engine: V8ObservationEngine | None = None,
        identity_engine: ObjectIdentityEngine | None = None,
        memory_engine: V8MemoryEngine | None = None,
        vision_callable=None,
    ):
        self.cfg = cfg
        self.db = db
        self.store = V8Store(db)
        self.capture_engine = capture_engine or V8CaptureEngine(cfg, db)
        self.observation_engine = observation_engine or V8ObservationEngine(cfg, db)
        self.identity_engine = identity_engine or ObjectIdentityEngine(cfg, db)
        self.memory_engine = memory_engine or V8MemoryEngine(cfg, db)
        self.vision_callable = vision_callable or analyze_vision

    def _vision_too_soon(self, capture: dict, interval_s: float) -> bool:
        """同相机两次云端识别的最小间隔（秒）；返回 True 表示这次应跳过。"""
        from datetime import datetime, timezone

        camera_id = capture.get("camera_id")
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT v.created_at_utc FROM vision_results v"
                " JOIN captures c ON c.id = v.capture_id"
                " WHERE c.camera_id = ? AND v.status = 'ok'"
                " ORDER BY v.id DESC LIMIT 1",
                (camera_id,),
            ).fetchone()
        if row is None or not row["created_at_utc"]:
            return False
        try:
            last = datetime.strptime(row["created_at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return False
        now = datetime.now(timezone.utc)
        return (now - last).total_seconds() < interval_s
    def _run_detail_pass(self, capture: dict, image, capture_id: int,
                         *, existing: list[dict] | None = None) -> list[dict]:
        """对变化区域裁剪后单独识别，返回整图坐标的 detections。"""
        from .detail_pass import DetailPass
        from .vision import analyze_detail

        if not hasattr(self, "_detail_pass") or self._detail_pass is None:
            self._detail_pass = DetailPass(self.cfg)
        dp: DetailPass = self._detail_pass
        camera_id = int(capture.get("camera_id") or 0)
        regions = dp.changed_regions(camera_id, image)
        if not regions:
            return []
        crops = dp.build_crops(image, regions)
        detections: list[dict] = []
        for crop in crops:
            result = analyze_detail(crop.jpeg, self.cfg, capture_id=capture_id)
            if not result.get("ok"):
                continue
            objects = dp.parse_detail_payload(result.get("raw_text") or "")
            if not objects:
                continue
            detections.extend(self._dedupe_detail(dp.map_to_full(crop, objects), existing))
        return detections

    @staticmethod
    def _iou(a: list[float], b: list[float]) -> float:
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
        inter = iw * ih
        if inter <= 0:
            return 0.0
        area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
        area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0.0

    def _dedupe_detail(self, mapped: list[dict], existing: list[dict] | None) -> list[dict]:
        """去掉与整图识别重复的框（同类别且 IoU>0.5）。"""
        kept: list[dict] = []
        for det in mapped:
            bbox = det.get("bbox") or []
            duplicate = False
            for prev in existing or []:
                prev_bbox = prev.get("bbox") or []
                if len(prev_bbox) != 4 or len(bbox) != 4:
                    continue
                same_cat = str(prev.get("category") or "") == str(det.get("category") or "")
                try:
                    if same_cat and self._iou([float(v) for v in bbox],
                                              [float(v) for v in prev_bbox]) > 0.5:
                        duplicate = True
                        break
                except (TypeError, ValueError):
                    continue
            if not duplicate:
                kept.append(det)
        return kept
    def process_capture(self, capture_id: int, *, job_id: int | None = None, bypass_gate: bool = False) -> dict:
        started = time.perf_counter()
        capture = self.db.get_capture(int(capture_id))
        if capture is None:
            return {"ok": False, "stage": "capture", "error": "capture 不存在"}
        if str(capture.get("pipeline_version") or "") != "v8":
            return {"ok": False, "stage": "capture", "error": "不是 v8 capture，拒绝旧链路混用"}
        # idempotency: re-processing an already analysed capture must not create
        # a second batch of observations (manual re-run used to duplicate them).
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT COUNT(*) AS n FROM observations WHERE capture_id=?", (int(capture_id),)
            ).fetchone()["n"]
        if int(existing or 0) > 0:
            return {"ok": True, "already_processed": True, "observations": int(existing),
                    "capture_id": int(capture_id)}

        if not bool(capture.get("vlm_upload_authorized")):
            self.db.update_capture_processing(
                int(capture_id),
                processing_status="skipped",
                skip_reason="cloud_upload_not_authorized",
                processing_finished_at_utc=utc_now_iso(),
            )
            if job_id is not None:
                self.store.finish_vision_job(job_id, status="skipped", skip_reason="cloud_upload_not_authorized")
            return {"ok": True, "skipped": "cloud_upload_not_authorized", "capture_id": int(capture_id)}
        # 云端识别限流：v8 链路此前**没有**任何间隔门槛，只有抓拍节奏限制，
        # 实测 Pi 上变成每 47 秒一次真实调用（一天上千次，烧钱）。
        # 这里按"同相机上次成功识别时间"做闸门；被跳过的抓拍仍入库，只是不做识别。
        interval = float(getattr(self.cfg.vision, "vlm_min_interval_seconds", 60.0) or 0.0)
        if not bypass_gate and interval > 0 and self._vision_too_soon(capture, interval):
            self.db.update_capture_processing(
                int(capture_id),
                processing_status="skipped",
                skip_reason="vlm_interval_gate",
                processing_finished_at_utc=utc_now_iso(),
            )
            if job_id is not None:
                self.store.finish_vision_job(
                    job_id, status="skipped", skip_reason="vlm_interval_gate"
                )
            return {"ok": True, "skipped": "vlm_interval_gate", "capture_id": int(capture_id)}
        prepared = self.capture_engine.prepare_for_vision(capture)
        if not prepared.get("ok"):
            self.db.update_capture_processing(
                int(capture_id),
                processing_status="failed",
                processing_error=prepared.get("error") or "图像准备失败",
                processing_finished_at_utc=utc_now_iso(),
                skip_reason="privacy_failed" if prepared.get("stage") == "privacy" else None,
            )
            if job_id is not None:
                self.store.finish_vision_job(
                    job_id, status="failed", error=prepared.get("error") or "图像准备失败",
                    metrics=prepared.get("metrics") or {},
                )
            return {"ok": False, "stage": prepared.get("stage") or "prepare", "error": prepared.get("error")}
        vision = self.vision_callable(
            prepared["bytes"],
            self.cfg,
            capture_id=int(capture_id),
        )
        # 云端失败时，可选地退到 Pi 本地粗分类（默认关闭：桌面场景置信度低）
        if (
            not vision.get("ok")
            and bool(getattr(self.cfg.vision, "local_fallback_enabled", False))
        ):
            try:
                from .local_vision import LocalVision

                local = LocalVision(self.cfg)
                if hasattr(self, "_detail_pass") is False or self._detail_pass is None:
                    from .detail_pass import DetailPass

                    self._detail_pass = DetailPass(self.cfg)
                regions = self._detail_pass.changed_regions(
                    int(capture.get("camera_id") or 0), prepared["image"]
                )
                local_out = local.analyze(
                    prepared["image"], regions=regions,
                    min_confidence=float(getattr(self.cfg.vision, "local_min_confidence", 0.35)),
                )
                if local_out.get("detections"):
                    log.info("云端不可用，已用本地识别兜底（%s 个）", len(local_out["detections"]))
                    vision = {**local_out, "ok": True, "schema_valid": True,
                              "fallback_from": vision.get("error")}
            except Exception:  # noqa: BLE001 - 兜底失败仍按原失败处理
                log.warning("本地兜底识别失败", exc_info=True)
        vision_uid = self.store.add_vision_result(
            capture_id=int(capture_id),
            provider=vision.get("provider"),
            model_id=vision.get("model_id"),
            model_version=vision.get("model_version"),
            prompt_version=vision.get("prompt_version") or "",
            background=vision.get("background") if isinstance(vision.get("background"), dict) else None,
            detections=vision.get("detections") or [],
            raw_text=vision.get("raw_text"),
            status="ok" if vision.get("ok") else ("schema_invalid" if vision.get("stage") == "schema" else "error"),
            latency_ms=vision.get("latency_ms"),
            cost_cny=vision.get("cost_cny"),
            error=vision.get("error"),
        )
        if not vision.get("ok"):
            self.db.update_capture_processing(
                int(capture_id),
                processing_status="failed",
                processing_error=vision.get("error") or "Vision 失败",
                processing_finished_at_utc=utc_now_iso(),
                vlm_provider=vision.get("provider"),
                vlm_model=vision.get("model_id"),
            )
            if job_id is not None:
                self.store.finish_vision_job(
                    job_id, status="failed", error=vision.get("error") or "Vision 失败",
                    metrics={"vlm_latency_ms": int(float(vision.get("latency_ms") or 0))},
                )
            return {"ok": False, "stage": vision.get("stage") or "vision", "error": vision.get("error"),
                    "vision_result_uid": vision_uid}

        observations = self.observation_engine.create_many(
            capture=capture,
            vision=vision,
            image=prepared["image"],
        )
        identity_results = []
        for observation in observations:
            result = self.identity_engine.evaluate_observation(observation["observation_uid"])
            identity_results.append(result)
            if result.get("status") == "linked" and result.get("object_uid"):
                self.memory_engine.refresh_object(result["object_uid"])
        # ---- 变化区域裁剪识别（detail pass）：小物体在整图里会被稀释 ----
        if getattr(self.cfg.vision, "vlm_detail_enabled", False):
            try:
                detail_detections = self._run_detail_pass(
                    capture, prepared["image"], int(capture_id),
                    existing=vision.get("detections") or [],
                )
            except Exception:  # noqa: BLE001 - detail 失败不影响主链路
                log.warning("detail pass 失败（已跳过）", exc_info=True)
                detail_detections = []
            if detail_detections:
                extra = self.observation_engine.create_many(
                    capture=capture,
                    vision={"detections": detail_detections,
                            "prompt_version": "detail-v1",
                            "model_version": "detail-pass"},
                    image=prepared["image"],
                )
                for observation in extra:
                    try:
                        self.identity_engine.evaluate_observation(observation["observation_uid"])
                    except Exception:  # noqa: BLE001
                        log.warning("detail 观察归类失败", exc_info=True)
        total_ms = int((time.perf_counter() - started) * 1000)
        self.db.update_capture_processing(
            int(capture_id),
            processing_status="done",
            status="ok",
            processing_finished_at_utc=utc_now_iso(),
            vlm_provider=vision.get("provider"),
            vlm_model=vision.get("model_id"),
            detections_count=len(observations),
        )
        if job_id is not None:
            self.store.finish_vision_job(
                job_id, status="done",
                metrics={
                    "vlm_latency_ms": int(float(vision.get("latency_ms") or 0)),
                    "superres_ms": int((prepared.get("metrics") or {}).get("superres_ms") or 0),
                    "privacy_ms": int((prepared.get("metrics") or {}).get("privacy_ms") or 0),
                    "total_ms": total_ms,
                },
            )
        return {
            "ok": True,
            "capture_id": int(capture_id),
            "vision_result_uid": vision_uid,
            "background": vision.get("background"),
            "observations": observations,
            "identity": identity_results,
            "count": len(observations),
            "total_ms": total_ms,
        }


class V8VisionWorker:
    def __init__(self, processor: V8VisionPipeline, *, poll_seconds: float = 0.3):
        self.processor = processor
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="findy-v8-vision", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> bool:
        if not (self._thread and self._thread.is_alive()):
            return False
        self._stop.set()
        self._thread.join(timeout=15)
        return True

    def recover(self) -> None:
        with self.processor.db.connect() as conn:
            conn.execute(
                "UPDATE vision_jobs SET status='queued', error=COALESCE(error, '服务重启后重新排队')"
                " WHERE status='running'"
            )

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = self.processor.store.next_vision_job()
            if job is None:
                self._stop.wait(self.poll_seconds)
                continue
            try:
                result = self.processor.process_capture(int(job["capture_id"]), job_id=int(job["id"]))
                if not result.get("ok") and job.get("attempts", 0) < 2:
                    with self.processor.db.connect() as conn:
                        conn.execute(
                            "UPDATE vision_jobs SET status='queued', error=? WHERE id=?",
                            (result.get("error") or "处理失败", int(job["id"])),
                        )
            except Exception as exc:
                log.exception("v8 vision job failed")
                self.processor.store.finish_vision_job(
                    int(job["id"]), status="failed", error=f"{type(exc).__name__}: {exc}"
                )


class V8CaptureService:
    """Auto/manual capture service for the v8 chain; independent of old pipeline."""

    def __init__(self, cfg: Config, db: Database, *, capture_engine: V8CaptureEngine | None = None):
        self.cfg = cfg
        self.db = db
        self.capture_engine = capture_engine or V8CaptureEngine(cfg, db)
        self._source = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.cycles = 0
        self.successes = 0
        self.failures = 0
        self.last_error: str | None = None
        self.last_capture_id: int | None = None
        self.last_success_at_utc: str | None = None
        self.state = "STOPPED"
        self.paused = False
        # adaptive cadence state
        self._tier = "day"
        self._current_interval = float(cfg.capture.interval_seconds)
        self._motion: dict = {}
        self._motion_error: str | None = None
        self._motion_until = 0.0
        self._next_capture_at = 0.0
        self._last_commit_at = 0.0
        self._last_commit_reason: str | None = None
        self._last_burst_frame_at = 0.0
        self._burst_last_frame = None
        self._burst_captures = 0
        self._burst_started_at: float | None = None

    def source(self):
        if self._source is None:
            self._source = create_source(self.cfg.capture, self.cfg.app, REPO_ROOT)
        return self._source

    def reset_source(self) -> None:
        self._source = None

    def capture_once(self) -> dict:
        with self._lock:
            try:
                frame = self.source().capture()
            except SourceError as exc:
                self.failures += 1
                self.last_error = str(exc)
                return {"ok": False, "error": str(exc), "capture_id": 0}
            result = self.capture_engine.capture(frame.jpeg, frame.meta)
            self.cycles += 1
            if result.get("ok"):
                self.successes += 1
                self.last_capture_id = int(result["capture_id"])
                self.last_success_at_utc = utc_now_iso()
                self.last_error = None
            else:
                self.failures += 1
                self.last_error = result.get("privacy", {}).get("error") or "采集/隐私失败"
            return result

    # ------------------------------------------------------------------
    # adaptive cadence: night / day / motion-triggered high rate
    # ------------------------------------------------------------------
    def _cadence(self):
        return getattr(self.cfg.capture, "cadence", None)

    def _tier_interval(self, now_ts: float) -> float:
        cadence = self._cadence()
        base = float(self.cfg.capture.interval_seconds)
        if cadence is None or not getattr(cadence, "enabled", False):
            self._tier = "day"
            self._current_interval = base
            return base
        hour = int(time.localtime(now_ts).tm_hour)
        start = int(getattr(cadence, "night_start_hour", 0))
        end = int(getattr(cadence, "night_end_hour", 7))
        night = (start <= hour < end) if start <= end else (hour >= start or hour < end)
        if night:
            self._tier = "night"
            interval = float(getattr(cadence, "night_interval_seconds", 120.0))
        else:
            self._tier = "day"
            interval = float(getattr(cadence, "day_interval_seconds", 0.0) or 0.0) or base
        interval = max(1.0, interval)
        self._current_interval = interval
        return interval

    def _probe_motion(self) -> dict:
        cadence = self._cadence()
        if cadence is None or not getattr(cadence, "enabled", False):
            return {}
        try:
            probe = getattr(self.source(), "motion", None)
            if not callable(probe):
                return {}
            data = probe() or {}
            if not isinstance(data, dict):
                return {}
            threshold = float(getattr(cadence, "motion_threshold", 0.01))
            score = float(data.get("score") or 0.0)
            data["moving"] = bool(data.get("moving")) and score >= threshold
            self._motion = data
            self._motion_error = None
            return data
        except Exception as exc:  # noqa: BLE001 - a motion probe failure must not stop observation
            self._motion_error = f"{type(exc).__name__}: {exc}"
            return {}

    def _commit_frame(self, frame, reason: str) -> dict:
        motion = self._motion or {}
        if motion.get("score") is not None:
            frame.meta.motion = {
                "reason": reason,
                "score": motion.get("score"),
                "regions": motion.get("regions") or [],
                "tracks": motion.get("tracks") or [],
                "at": motion.get("at"),
            }
        result = self.capture_engine.capture(frame.jpeg, frame.meta, enqueue=True)
        self._last_commit_at = time.time()
        self._last_commit_reason = reason
        self.cycles += 1
        if result.get("ok"):
            self.successes += 1
            self.last_capture_id = int(result["capture_id"])
            self.last_success_at_utc = utc_now_iso()
            self.last_error = None
        else:
            self.failures += 1
            self.last_error = result.get("privacy", {}).get("error") or "采集/隐私失败"
        return result

    def pause(self) -> dict:
        self.stop()
        self.paused = True
        self.state = "PAUSED"
        return {"paused": True, "service": self.status()}

    def resume(self) -> dict:
        self.paused = False
        return {"paused": False, "service": self.start()["service"]}

    def start(self) -> dict:
        if self.paused and self.cfg.capture.source in {"esp32", "webcam", "esp32_serial"}:
            self.paused = False
        if self._thread and self._thread.is_alive():
            return {"started": False, "service": self.status()}
        if self.cfg.capture.source not in {"esp32", "webcam", "esp32_serial"}:
            return {"started": False, "service": self.status(), "reason": "非真实采集源不自动观察"}
        self._stop.clear()
        self.state = "RUNNING"
        self._thread = threading.Thread(target=self._loop, name="findy-v8-capture", daemon=True)
        self._thread.start()
        return {"started": True, "service": self.status()}

    def stop(self) -> dict:
        if not (self._thread and self._thread.is_alive()):
            self.state = "STOPPED"
            return {"stopped": False, "service": self.status()}
        self.state = "STOPPING"
        self._stop.set()
        self._thread.join(timeout=max(5.0, float(self.cfg.capture.interval_seconds) + 5))
        self._thread = None
        self.state = "STOPPED"
        return {"stopped": True, "service": self.status()}

    def _loop(self) -> None:
        cadence = self._cadence()
        adaptive = bool(cadence is not None and getattr(cadence, "enabled", False))
        poll = float(getattr(cadence, "poll_seconds", 1.0)) if adaptive else 1.0
        motion_interval = float(getattr(cadence, "motion_interval_seconds", 5.0)) if adaptive else 0.0
        hold = float(getattr(cadence, "motion_hold_seconds", 15.0)) if adaptive else 0.0
        commit_gap = float(getattr(cadence, "motion_commit_seconds", 15.0)) if adaptive else 0.0
        self._next_capture_at = time.time()
        while not self._stop.is_set():
            now_ts = time.time()
            motion = self._probe_motion()
            moving = bool(motion.get("moving"))
            if moving:
                if self._motion_until <= now_ts:
                    # new movement event starts
                    self._burst_started_at = now_ts
                    self._burst_captures = 0
                    self._burst_last_frame = None
                self._motion_until = now_ts + hold
            in_burst = adaptive and now_ts < self._motion_until

            if in_burst:
                # Keep local tracking at high rate: capture masked frames into RAM
                # only (no DB row, no VLM). This is what makes "high frame rate"
                # possible without flooding the cloud/queue.
                if (self._burst_last_frame is None
                        or now_ts - self._last_burst_frame_at >= motion_interval):
                    try:
                        self._burst_last_frame = self.source().capture()
                        self._last_burst_frame_at = time.time()
                        self._burst_captures += 1
                    except SourceError as exc:
                        self.failures += 1
                        self.last_error = str(exc)
                # Commit at most one frame per motion_commit_seconds so a moving
                # object yields timeline points without duplicate items.
                if (self._burst_last_frame is not None
                        and now_ts - self._last_commit_at >= commit_gap):
                    self._commit_frame(self._burst_last_frame, "motion")
                    self._burst_last_frame = None
                self.state = "RUNNING"
            else:
                # Movement stopped: commit the last frame so the movement is
                # recorded once as the representative observation of this event.
                if self._burst_last_frame is not None:
                    self._commit_frame(self._burst_last_frame, "settle")
                    self._burst_last_frame = None
                if self._burst_started_at is not None:
                    self._burst_started_at = None
                if now_ts >= self._next_capture_at:
                    result = self.capture_once()
                    self._next_capture_at = time.time() + self._tier_interval(time.time())
                    self.state = "RUNNING" if result.get("ok") else "DEGRADED"
                else:
                    self.state = "RUNNING"

            # responsive sleep: poll motion at `poll` seconds while idle, and use
            # the high-rate cadence inside a movement burst.
            if in_burst:
                remain = min(poll, max(0.3, motion_interval - (time.time() - self._last_burst_frame_at)))
            else:
                remain = min(poll, max(0.3, (self._next_capture_at or time.time()) - time.time()))
            self._stop.wait(max(0.2, remain))

    def status(self) -> dict:
        return {
            "state": self.state,
            "running": bool(self._thread and self._thread.is_alive()),
            "cycles": self.cycles,
            "successes": self.successes,
            "failures": self.failures,
            "last_error": self.last_error,
            "last_capture_id": self.last_capture_id,
            "last_success_at_utc": self.last_success_at_utc,
            "paused": self.paused,
            "source": self.cfg.capture.source,
            "interval_seconds": float(self.cfg.capture.interval_seconds),
            "cadence": self._cadence_status(),
        }

    def _cadence_status(self) -> dict:
        cadence = self._cadence()
        now_ts = time.time()
        motion = self._motion or {}
        last_motion_at = motion.get("at")
        return {
            "enabled": bool(cadence is not None and getattr(cadence, "enabled", False)),
            "tier": self._tier,
            "interval_seconds": self._current_interval,
            "in_motion": now_ts < self._motion_until,
            "motion_score": motion.get("score"),
            "motion_regions": len(motion.get("regions") or []),
            "motion_tracks": motion.get("tracks") or [],
            "motion_last_ms_ago": (
                int((now_ts - float(last_motion_at)) * 1000) if last_motion_at else None
            ),
            "motion_error": self._motion_error,
            "night_start_hour": getattr(cadence, "night_start_hour", None) if cadence else None,
            "night_end_hour": getattr(cadence, "night_end_hour", None) if cadence else None,
            "night_interval_seconds": getattr(cadence, "night_interval_seconds", None) if cadence else None,
            "motion_interval_seconds": getattr(cadence, "motion_interval_seconds", None) if cadence else None,
            "motion_hold_seconds": getattr(cadence, "motion_hold_seconds", None) if cadence else None,
            "motion_commit_seconds": getattr(cadence, "motion_commit_seconds", None) if cadence else None,
            "burst_started_at": self._burst_started_at,
            "burst_seconds": (
                round(now_ts - self._burst_started_at, 1) if self._burst_started_at else None
            ),
            "burst_captures": self._burst_captures,
            "last_commit_reason": self._last_commit_reason,
            "last_commit_age_s": (
                round(now_ts - self._last_commit_at, 1) if self._last_commit_at else None
            ),
        }

