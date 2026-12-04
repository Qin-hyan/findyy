"""Raspberry Pi 5 采集源实现（R1 代码侧准备）.

三种实现共用 ``findy.sources.Frame`` / ``CaptureMeta`` 契约：

- ``PiCamera2Source`` —— CSI 摄像头（IMX219 / NoIR V2）：**必须走 Picamera2**，
  因为 Raspberry Pi OS Bookworm 起 libcamera 不再向 V4L2 暴露 CSI 节点，
  ``cv2.VideoCapture(0)`` 读不到 CSI 摄像头；
- ``V4L2Source`` —— USB UVC 摄像头：OpenCV ``CAP_V4L2`` 直接读；
- ``MockCameraSource`` —— 单元测试与离线调试用，**不得用于任何真实验收**。

本轮不安装 Pi 依赖、不连接真实硬件：``PiCamera2Source`` / ``V4L2Source``
在缺少设备或依赖时抛 ``SourceError``，并给出可执行的诊断提示。
"""

from __future__ import annotations

import io
import time
from datetime import datetime, timezone
from typing import Any

from ..sources import CaptureMeta, Frame, SourceError
from ..util import utc_now_iso
from .contracts import CameraInfo

DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
DEFAULT_FPS = 10.0
DEFAULT_JPEG_QUALITY = 90


def _meta(
    *,
    source: str,
    source_ref: str,
    camera_name: str,
    width: int,
    height: int,
    device_seq: int,
    tz_name: str = "Asia/Shanghai",
) -> CaptureMeta:
    now = time.time()
    utc = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        from zoneinfo import ZoneInfo

        local = datetime.fromtimestamp(now, tz=ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:  # pragma: no cover - tz data missing is rare
        local = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    return CaptureMeta(
        source=source,
        source_ref=source_ref,
        camera_name=camera_name,
        time_synced=True,
        time_source="host",
        captured_at_utc=utc,
        captured_at_local=local,
        epoch_s=now,
        device_seq=device_seq,
        device_id=f"{camera_name}:{width}x{height}",
    )


class _SeqCounter:
    """设备序号：毫秒时间戳 + 单调递增保护，满足 captures 唯一约束。"""

    def __init__(self) -> None:
        self._last = 0

    def next(self) -> int:
        value = int(time.time() * 1000)
        if value <= self._last:
            value = self._last + 1
        self._last = value
        return value


class V4L2Source:
    """USB UVC 摄像头（/dev/videoN）。"""

    kind = "v4l2"

    def __init__(
        self,
        device_index: int = 0,
        *,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        fps: float = DEFAULT_FPS,
        jpeg_quality: int = DEFAULT_JPEG_QUALITY,
        tz_name: str = "Asia/Shanghai",
        camera_name: str | None = None,
        fourcc: str = "MJPG",
        warmup_frames: int = 5,
        capture: Any = None,
    ) -> None:
        self.device_index = int(device_index)
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self.jpeg_quality = int(jpeg_quality)
        self.tz_name = tz_name
        self.camera_name = camera_name or f"usb-{self.device_index}"
        # R1 实测（Pi 5 + 1080P USB Camera）：MJPG 支持 1920x1080@30；
        # YUYV 在 1080p 只有 5fps。必须显式指定 FOURCC，否则 OpenCV 默认
        # 走 YUYV，帧率掉到 5fps 而不报错。
        self.fourcc = (fourcc or "MJPG").upper()
        # 打开后前几帧自动曝光/白平衡尚未收敛（Pi 实测首帧 mean≈250 接近全白）。
        # 这些帧不能被当成"稳定参考帧"，否则会产生假事件，因此先丢弃若干帧。
        self.warmup_frames = max(0, int(warmup_frames))
        self._discarded = 0
        self._seq = _SeqCounter()
        self._cap = capture  # 测试注入点
        self._opened = False

    # -- lifecycle -----------------------------------------------------
    def _configure(self, cap) -> None:
        """把分辨率/像素格式/帧率写进驱动。

        MJPG 必须显式设置：Pi5 + 1080P USB Camera 在 YUYV 下 1080p 只有 5fps，
        而 OpenCV 默认格式是 YUYV，不报错但帧率会悄悄掉到 5fps。
        """
        import cv2

        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        if self.fourcc and len(self.fourcc) == 4:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*self.fourcc))
        cap.set(cv2.CAP_PROP_FPS, self.fps)

    def open(self) -> None:
        if self._opened:
            return
        if self._cap is None:
            try:
                import cv2  # noqa: F401
            except Exception as exc:  # pragma: no cover - env dependent
                raise SourceError(f"OpenCV 不可用：{exc}") from exc
            import cv2

            cap = cv2.VideoCapture(self.device_index, cv2.CAP_V4L2)
            if not cap.isOpened():
                try:
                    cap.release()
                except Exception:
                    pass
                raise SourceError(
                    f"无法打开 /dev/video{self.device_index}："
                    "请检查 v4l2-ctl --list-devices、用户是否在 video 组、设备是否被占用"
                )
            self._cap = cap
        self._configure(self._cap)
        self._opened = True

    def close(self) -> None:
        if self._cap is not None and hasattr(self._cap, "release"):
            try:
                self._cap.release()
            except Exception:
                pass
        self._cap = None
        self._opened = False

    def probe(self) -> CameraInfo:
        self.open()
        cap = self._cap
        width = int(getattr(cap, "get", lambda *_: self.width)(3) or self.width) if cap is not None else self.width
        height = int(getattr(cap, "get", lambda *_: self.height)(4) or self.height) if cap is not None else self.height
        return CameraInfo(
            camera_id=f"usb{self.device_index}",
            kind=self.kind,
            device=f"/dev/video{self.device_index}",
            width=width or self.width,
            height=height or self.height,
            fps=self.fps,
            model=None,
        )

    # -- capture -------------------------------------------------------
    def capture(self) -> Frame:
        import cv2

        self.open()
        assert self._cap is not None
        # 预热：丢弃前 N 帧（自动曝光/白平衡收敛），避免首帧全白/全黑被当参考帧
        while self._discarded < self.warmup_frames:
            self._cap.read()
            self._discarded += 1
        ok, frame = self._cap.read()
        if not ok or frame is None:
            raise SourceError("USB 摄像头取帧失败（read() 返回 False）；疑似断连或设备被占用")
        ok_enc, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality])
        if not ok_enc:
            raise SourceError("USB 摄像头 JPEG 编码失败")
        jpeg = buf.tobytes()
        meta = _meta(
            source="webcam",
            source_ref=f"v4l2:/dev/video{self.device_index}",
            camera_name=self.camera_name,
            width=self.width,
            height=self.height,
            device_seq=self._seq.next(),
            tz_name=self.tz_name,
        )
        return Frame(jpeg=jpeg, meta=meta)

    def motion(self) -> dict[str, Any]:
        return {}

    def status(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "device": f"/dev/video{self.device_index}",
            "opened": self._opened,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "fourcc": self.fourcc,
            "warmup_frames": self.warmup_frames,
            "discarded": self._discarded,
        }


class PiCamera2Source:
    """CSI 摄像头（IMX219 / NoIR Camera V2）：Picamera2 + libcamera。

    关键事实（R0 已核实）：Bookworm 下 ``cv2.VideoCapture`` 读不到 CSI 摄像头，
    必须用 Picamera2 取 numpy 数组后再 OpenCV 编码。
    """

    kind = "picamera2"

    def __init__(
        self,
        *,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        fps: float = DEFAULT_FPS,
        jpeg_quality: int = DEFAULT_JPEG_QUALITY,
        tz_name: str = "Asia/Shanghai",
        camera_name: str = "csi-imx219",
        camera_num: int = 0,
        picamera2_factory: Any = None,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self.jpeg_quality = int(jpeg_quality)
        self.tz_name = tz_name
        self.camera_name = camera_name
        self.camera_num = int(camera_num)
        self._seq = _SeqCounter()
        self._picam = None
        self._factory = picamera2_factory  # 测试注入点

    def _load_factory(self):
        if self._factory is not None:
            return self._factory
        try:
            from picamera2 import Picamera2  # type: ignore
        except Exception as exc:  # pragma: no cover - Pi only
            raise SourceError(
                "未安装 Picamera2（或不在 Raspberry Pi 上）："
                "请先 `sudo apt install -y python3-picamera2`，并确认 "
                "`rpicam-hello --list-cameras` 能看到 IMX219"
            ) from exc
        return Picamera2

    def open(self) -> None:
        if self._picam is not None:
            return
        factory = self._load_factory()
        try:
            cam = factory(self.camera_num) if self.camera_num else factory()
            config = cam.create_video_configuration(
                main={"size": (self.width, self.height), "format": "RGB888"}
            )
            cam.configure(config)
            cam.start()
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError(f"Picamera2 启动失败：{type(exc).__name__}: {exc}") from exc
        self._picam = cam

    def close(self) -> None:
        if self._picam is not None:
            try:
                self._picam.stop()
            except Exception:
                pass
            try:
                self._picam.close()
            except Exception:
                pass
        self._picam = None

    def probe(self) -> CameraInfo:
        self.open()
        return CameraInfo(
            camera_id=f"csi{self.camera_num}",
            kind=self.kind,
            device=f"csi:{self.camera_num}",
            width=self.width,
            height=self.height,
            fps=self.fps,
            model="imx219",
        )

    def capture(self) -> Frame:
        import cv2

        self.open()
        assert self._picam is not None
        try:
            array = self._picam.capture_array()
        except Exception as exc:
            raise SourceError(f"CSI 取帧失败：{type(exc).__name__}: {exc}") from exc
        if array is None or getattr(array, "size", 0) == 0:
            raise SourceError("CSI 取帧返回空帧")
        # Picamera2 RGB888 -> OpenCV BGR
        try:
            bgr = cv2.cvtColor(array, cv2.COLOR_RGB2BGR)
        except Exception:
            bgr = array
        ok_enc, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality])
        if not ok_enc:
            raise SourceError("CSI 帧 JPEG 编码失败")
        meta = _meta(
            source="webcam",
            source_ref=f"csi:{self.camera_num}",
            camera_name=self.camera_name,
            width=self.width,
            height=self.height,
            device_seq=self._seq.next(),
            tz_name=self.tz_name,
        )
        return Frame(jpeg=buf.tobytes(), meta=meta)

    def motion(self) -> dict[str, Any]:
        return {}

    def status(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "device": f"csi:{self.camera_num}",
            "opened": self._picam is not None,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
        }


class MockCameraSource:
    """测试/离线用假摄像头。**输出的图像是合成图案，不是真实场景。**"""

    kind = "mock"

    def __init__(
        self,
        *,
        width: int = 320,
        height: int = 180,
        frames: int | None = None,
        fail_times: int = 0,
        tz_name: str = "Asia/Shanghai",
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.frames = frames
        self.fail_times = int(fail_times)
        self.tz_name = tz_name
        self._seq = _SeqCounter()
        self.captured = 0
        self.closed = False

    def probe(self) -> CameraInfo:
        return CameraInfo(
            camera_id="mock0",
            kind=self.kind,
            device="mock0",
            width=self.width,
            height=self.height,
            fps=1.0,
            model="synthetic",
            extra={"warning": "synthetic frames; not real hardware"},
        )

    def _encode(self, index: int) -> bytes:
        try:
            import cv2
            import numpy as np
        except Exception as exc:  # pragma: no cover
            raise SourceError(f"缺少 numpy/opencv，无法生成测试帧：{exc}") from exc
        img = np.zeros((self.height, self.width, 3), dtype=np.uint8)
        img[:, :, 0] = (index * 17) % 256
        img[:, :, 1] = (index * 31) % 256
        img[:, :, 2] = (index * 47) % 256
        step = max(1, self.width // 8)
        for x in range(0, self.width, step):
            img[:, x : x + 2, :] = 255
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            raise SourceError("测试帧编码失败")
        return buf.tobytes()

    def capture(self) -> Frame:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise SourceError("模拟取帧失败（fail_times）")
        if self.frames is not None and self.captured >= self.frames:
            raise SourceError("Mock 源已用尽")
        index = self.captured
        self.captured += 1
        jpeg = self._encode(index)
        meta = _meta(
            source="webcam",
            source_ref="mock:0",
            camera_name="mock",
            width=self.width,
            height=self.height,
            device_seq=self._seq.next(),
            tz_name=self.tz_name,
        )
        meta.device_id = "mock-device"
        return Frame(jpeg=jpeg, meta=meta)

    def motion(self) -> dict[str, Any]:
        return {"synthetic": True, "score": 0.0}

    def close(self) -> None:
        self.closed = True

    def status(self) -> dict[str, Any]:
        return {"kind": self.kind, "frames": self.frames, "captured": self.captured, "closed": self.closed}


def create_edge_source(kind: str, **kwargs: Any):
    """工厂：``picamera2`` / ``v4l2`` / ``mock``。未知类型抛 SourceError。"""
    normalized = (kind or "").strip().lower()
    if normalized in {"picamera2", "csi", "imx219"}:
        return PiCamera2Source(**kwargs)
    if normalized in {"v4l2", "usb", "uvc", "webcam"}:
        return V4L2Source(**kwargs)
    if normalized in {"mock", "fake"}:
        return MockCameraSource(**{k: v for k, v in kwargs.items() if k in {
            "width", "height", "frames", "fail_times", "tz_name"}})
    raise SourceError(f"未知的 Edge 采集源类型：{kind!r}（支持 picamera2 / v4l2 / mock）")