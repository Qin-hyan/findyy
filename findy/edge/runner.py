"""Edge 运行时编排（R3）：采集 → 变化检测 → 事件 → 关键帧 → 落库/排队。

把已有零件串起来，**不新增算法**：

    CameraSource.capture()                 # findy/edge/sources.py
        → ChangePipeline.process(frame)    # findy/edge/change_detection.py
        → EdgeEventManager.handle(...)     # findy/edge/events.py
        → change_events 行 + 关键帧落盘     # schema_change_events.sql

设计约束
--------
1. **只有事件才落库**：没有变化时不写 captures、不建事件（省存储、省成本）；
2. **before 帧** = 事件发生前的参考帧（Detection 内部持有）；
   为此 ``ChangePipeline`` 暴露 ``last_reference_frame()``；
3. **after 帧** = 当前帧；
4. 单线程同步；上传/识别不在这里做（由 UploadScheduler + 外部 worker 负责）。

本模块只经过 Mock 相机 + 假隐私的单元测试；真实相机链路已在 Pi 上冒烟，
但完整"变化→事件→双图识别"的准确率未验证（GT 仍 BLOCKED）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..sources import SourceError
from .change_detection import ChangePipeline
from .contracts import CameraSource
from .events import EdgeEventManager


@dataclass
class EdgeRunnerStatus:
    frames: int = 0
    capture_failures: int = 0
    changes: int = 0
    events: int = 0
    keyframe_failures: int = 0
    last_error: str | None = None
    last_event_uid: str | None = None
    started_at: float | None = None
    updated_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "frames": self.frames,
            "capture_failures": self.capture_failures,
            "changes": self.changes,
            "events": self.events,
            "keyframe_failures": self.keyframe_failures,
            "last_error": self.last_error,
            "last_event_uid": self.last_event_uid,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
        }


class EdgeRunner:
    """同步单步驱动；可由 systemd 的 serve 循环或测试逐帧调用。"""

    def __init__(
        self,
        source: CameraSource,
        pipeline: ChangePipeline,
        event_manager: EdgeEventManager,
        *,
        decode: Callable[[bytes], Any] | None = None,
        clock: Callable[[], float] = time.time,
        min_stable_mean: float = 8.0,
        max_stable_mean: float = 245.0,
    ) -> None:
        self.source = source
        self.pipeline = pipeline
        self.event_manager = event_manager
        self._decode = decode or self._default_decode
        self._clock = clock
        self.min_stable_mean = float(min_stable_mean)
        self.max_stable_mean = float(max_stable_mean)
        self.status = EdgeRunnerStatus(started_at=clock())
        self.last_result: dict[str, Any] | None = None
        # "before" 帧 = 最近一张**无变化**的原始帧（稳定参考帧），
        # 必须是原分辨率 BGR，不能拿分析用小灰度图代替。
        self._last_stable_frame = None

    # ------------------------------------------------------------------
    @staticmethod
    def _default_decode(jpeg: bytes):
        import cv2
        import numpy as np

        return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)

    # ------------------------------------------------------------------
    def step(self) -> dict[str, Any]:
        """采集一帧并处理。返回本次结果（永不抛异常，错误记在 status）。"""
        s = self.status
        s.frames += 1
        s.updated_at = self._clock()
        try:
            frame = self.source.capture()
        except SourceError as exc:
            s.capture_failures += 1
            s.last_error = str(exc)
            self.last_result = {"ok": False, "stage": "capture", "error": str(exc)}
            return self.last_result
        except Exception as exc:  # noqa: BLE001 - 采集异常不能杀死循环
            s.capture_failures += 1
            s.last_error = f"{type(exc).__name__}: {exc}"
            self.last_result = {"ok": False, "stage": "capture", "error": s.last_error}
            return self.last_result

        image = self._decode(frame.jpeg)
        if image is None:
            s.capture_failures += 1
            s.last_error = "JPEG 解码失败"
            self.last_result = {"ok": False, "stage": "decode", "error": s.last_error}
            return self.last_result

        before_frame = self._last_stable_frame
        assessment, event = self.pipeline.process(image, ts=self._clock())

        if not assessment.has_change:
            # 只把"可用"的画面记为稳定参考帧：接近全黑/全白（曝光未收敛、
            # 遮挡、强光过曝）的帧不能作为 before 帧，否则会产生假事件
            mean = float(image.mean())
            if self.min_stable_mean <= mean <= self.max_stable_mean:
                self._last_stable_frame = image
            else:
                s.last_error = f"skip unstable frame (mean={mean:.1f})"
            self.last_result = {
                "ok": True, "stage": "analyze", "has_change": False,
                "reason": assessment.trigger_reason,
            }
            return self.last_result

        s.changes += 1
        if event is None:
            self.last_result = {
                "ok": True, "stage": "analyze", "has_change": True,
                "reason": assessment.trigger_reason, "event": None,
            }
            return self.last_result

        s.events += 1
        s.last_event_uid = event.event_uid
        before = before_frame if before_frame is not None else image
        handled = self.event_manager.handle(event, before, image)
        if not handled.get("ok"):
            s.keyframe_failures += 1
            s.last_error = str(handled.get("error") or "关键帧/隐私失败")
        self.last_result = {
            "ok": bool(handled.get("ok")),
            "stage": "event",
            "has_change": True,
            "reason": assessment.trigger_reason,
            "event": handled.get("event"),
            "keyframes": handled.get("keyframes"),
            "upload": handled.get("upload"),
            "error": handled.get("error"),
        }
        return self.last_result

    def run(self, *, max_frames: int | None = None, interval_s: float = 1.0,
            sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
        """阻塞式跑 N 帧（或无限），每帧间隔 ``interval_s``。"""
        count = 0
        while max_frames is None or count < max_frames:
            self.step()
            count += 1
            if max_frames is None or count < max_frames:
                sleep(max(0.0, float(interval_s)))
        return self.status.to_dict()


def build_runner(
    config_path: str | None = None,
    *,
    upload_authorized: bool | None = None,
) -> EdgeRunner:
    """按 Pi 配置装配完整链路（采集源 + 变化检测 + 事件层）。

    只在真正运行时调用（需要相机、数据库与隐私模型）。
    """
    from ..config import load_config
    from ..db import Database
    from ..privacy import PrivacyProcessor
    from .change_detection import ChangeDetectionConfig
    from .events import EventStore, KeyframeSelector, UploadScheduler
    from .sources import create_edge_source
    from .service import _edge_source_kind, _source_size

    cfg = load_config(config_path)
    db = Database(cfg.db_path)
    db.init_schema()

    source = create_edge_source(_edge_source_kind(cfg), width=_source_size(cfg)[0],
                                height=_source_size(cfg)[1])
    camera_id = db.ensure_camera(
        name="edge-default", source="edge", model="edge-runner",
        width=_source_size(cfg)[0], height=_source_size(cfg)[1], tz_name=cfg.app.tz,
    )
    pipeline = ChangePipeline(ChangeDetectionConfig())
    store = EventStore(db)
    store.ensure_schema()
    privacy = PrivacyProcessor(cfg)
    from pathlib import Path

    data_dir = Path(cfg.data_dir)
    keyframes = KeyframeSelector(
        privacy,
        base_dir=data_dir / "events",
        rel_root=data_dir,
        source_kind="webcam",
    )
    scheduler = UploadScheduler(
        min_interval_s=20.0,
        max_per_hour=30,
        daily_budget_cny=None,
    )
    authorized = (
        bool(cfg.vision.v2_cloud_upload_authorized)
        if upload_authorized is None
        else bool(upload_authorized)
    )
    manager = EdgeEventManager(
        store, keyframes, scheduler,
        camera_id=camera_id,
        upload_authorized=authorized,
        prompt_version="findy_pair_v1",
    )
    return EdgeRunner(source, pipeline, manager)