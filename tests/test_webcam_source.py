"""USB/UVC 摄像头适配器：用 fake cv2 验证，不依赖真实硬件。"""

from __future__ import annotations

import io
import sys
import types

import numpy as np
from PIL import Image

from findy.config import WebcamConfig
from findy.sources import WebcamSource, list_cameras


class _Encoded:
    def __init__(self, data: bytes):
        self._data = data

    def tobytes(self) -> bytes:
        return self._data


class _FakeCapture:
    def __init__(self, index: int = 0):
        self.index = index
        self.opened = index == 0

    def isOpened(self) -> bool:
        return self.opened

    def set(self, *args, **kwargs) -> bool:
        return True

    def read(self):
        return (True, np.zeros((48, 64, 3), dtype=np.uint8)) if self.opened else (False, None)

    def release(self) -> None:
        self.opened = False


def _imencode(fmt, frame, params):
    buf = io.BytesIO()
    Image.fromarray(frame).save(buf, format="JPEG")
    return True, _Encoded(buf.getvalue())


def _fake_cv2():
    return types.SimpleNamespace(
        VideoCapture=_FakeCapture,
        imencode=_imencode,
        CAP_PROP_FRAME_WIDTH=3,
        CAP_PROP_FRAME_HEIGHT=4,
        IMWRITE_JPEG_QUALITY=1,
        CAP_DSHOW=700,
    )


def test_webcam_capture_returns_jpeg_and_host_time(monkeypatch):
    monkeypatch.setitem(sys.modules, "cv2", _fake_cv2())
    frame = WebcamSource(WebcamConfig(device_index=0, warmup_frames=2), __import__("zoneinfo").ZoneInfo("Asia/Shanghai")).capture()
    assert frame.meta.source == "webcam"
    assert frame.meta.time_synced is True
    assert frame.meta.time_source == "host"
    assert frame.meta.camera_name.endswith("#0")
    assert frame.jpeg.startswith(b"\xff\xd8\xff")


def test_list_cameras_probes_indices(monkeypatch):
    monkeypatch.setitem(sys.modules, "cv2", _fake_cv2())
    found = list_cameras(2)
    assert found == [{"index": 0, "width": 64, "height": 48}]
