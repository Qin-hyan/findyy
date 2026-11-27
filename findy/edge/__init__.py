"""Findy Edge Core —— Raspberry Pi 5 端运行时（R1 代码侧准备）.

本包只新增 Edge 侧能力，**不修改现有 v8 业务链**：

- ``contracts`` 定义 Camera Service 与业务内核之间的最小契约；
- ``sources`` 提供 Pi 相机实现（Picamera2 / V4L2）与测试用 Mock 源；
- ``service`` 提供可脱离 FastAPI/Windows 独立运行的采集服务；
- ``migrations`` + ``schema_change_events.sql`` 提供 change_events 等表的结构
  （**不自动执行**，必须显式调用）。

业务内核仍然复用 ``findy.refactor.capture.V8CaptureEngine`` 与
``findy.refactor.pipeline`` 的既有链路；本包不复制、不改写 Observation /
Identity / Object / Memory 逻辑。
"""

from .contracts import CameraInfo, CameraSource, CaptureSink, EdgeCaptureResult
from .sources import (
    MockCameraSource,
    PiCamera2Source,
    V4L2Source,
    create_edge_source,
)
from .service import EdgeCaptureService

__all__ = [
    "CameraInfo",
    "CameraSource",
    "CaptureSink",
    "EdgeCaptureResult",
    "PiCamera2Source",
    "V4L2Source",
    "MockCameraSource",
    "create_edge_source",
    "EdgeCaptureService",
]