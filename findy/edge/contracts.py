"""Edge Core 与业务内核之间的最小契约（R1）.

设计约束
--------
1. Edge 侧只负责“拿到一帧并交给下游”，不直接写业务表；
2. 下游（隐私 / 落盘 / 入队 / 识别 / 身份）继续复用 v8 的
   ``V8CaptureEngine`` + ``V8VisionPipeline``，不在这里重写；
3. 摄像头厂商差异只允许出现在 ``sources`` 层；
4. 所有契约都是 ``typing.Protocol``，便于测试注入 Mock。

时间语义
--------
``CaptureMeta.time_source`` 在 Pi 上应为 ``host``（主机时钟）或
``sntp``（已同步）；``time_synced=False`` 表示主机时钟未同步，业务侧
仍应落库但需要在质量/机会统计中区分（与现有规则一致）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..sources import CaptureMeta, Frame, SourceError  # noqa: F401  (re-export for callers)

__all__ = [
    "CaptureMeta",
    "Frame",
    "SourceError",
    "CameraInfo",
    "CameraSource",
    "CaptureSink",
    "EdgeCaptureResult",
]


@dataclass(frozen=True)
class CameraInfo:
    """摄像头静态描述，用于 ``/api/v2/status`` 与桌面端展示。"""

    camera_id: str
    kind: str                     # picamera2 | v4l2 | mock
    device: str                   # 例如 "imx219" / "/dev/video0" / "mock0"
    width: int
    height: int
    fps: float
    model: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "kind": self.kind,
            "device": self.device,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "model": self.model,
            **({"extra": self.extra} if self.extra else {}),
        }


@runtime_checkable
class CameraSource(Protocol):
    """采集源契约：与现有 ``findy.sources`` 的 Frame/CaptureMeta 完全兼容。"""

    def probe(self) -> CameraInfo:
        """探测设备是否可用；不可用时抛 ``SourceError``。"""

    def capture(self) -> Frame:
        """取一帧 JPEG + 时间元数据；失败抛 ``SourceError``。"""

    def motion(self) -> dict[str, Any]:
        """本地运动快照（R1 只返回空 dict，R2 由变化检测引擎填充）。"""

    def close(self) -> None:
        """释放设备。"""


@runtime_checkable
class CaptureSink(Protocol):
    """下游落库契约：生产实现 = V8CaptureEngine 适配器；测试实现 = 内存收集器。"""

    def capture(self, jpeg: bytes, meta: CaptureMeta) -> dict[str, Any]:
        """接收一帧并返回结果 dict（至少包含 ``ok`` 与 ``capture_id``）。"""


@dataclass
class EdgeCaptureResult:
    """一次采集循环的结果，供状态接口与测试断言使用。"""

    ok: bool
    capture_id: int | None = None
    error: str | None = None
    elapsed_ms: int = 0
    duplicate: bool = False
    queued: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "capture_id": self.capture_id,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
            "duplicate": self.duplicate,
            "queued": self.queued,
        }