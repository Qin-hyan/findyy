"""Edge 采集源单元测试（Mock / 错误路径）。**不使用真实摄像头。**"""
from __future__ import annotations

import pytest

from findy.edge import MockCameraSource, create_edge_source
from findy.edge.sources import PiCamera2Source, V4L2Source
from findy.sources import CaptureMeta, Frame, SourceError


def test_mock_source_returns_valid_frame_and_meta():
    source = MockCameraSource(width=160, height=90, frames=2)
    info = source.probe()
    assert info.kind == "mock"
    assert info.extra.get("warning")  # 明确标注合成帧

    frame = source.capture()
    assert isinstance(frame, Frame)
    assert frame.jpeg[:2] == b"\xff\xd8"  # JPEG SOI
    meta = frame.meta
    assert isinstance(meta, CaptureMeta)
    assert meta.source == "webcam"
    assert meta.time_source == "host"
    assert meta.captured_at_utc and meta.captured_at_utc.endswith("Z")
    assert meta.device_seq is not None

    second = source.capture()
    assert second.meta.device_seq != frame.meta.device_seq  # 唯一序号
    assert source.captured == 2


def test_mock_source_exhaustion_and_failure_injection():
    source = MockCameraSource(frames=1)
    source.capture()
    with pytest.raises(SourceError, match="已用尽"):
        source.capture()

    failing = MockCameraSource(fail_times=1)
    with pytest.raises(SourceError, match="模拟取帧失败"):
        failing.capture()
    # 失败一次后应恢复
    assert failing.capture().jpeg[:2] == b"\xff\xd8"


def test_factory_supports_mock_and_rejects_unknown():
    assert isinstance(create_edge_source("mock"), MockCameraSource)
    assert isinstance(create_edge_source("v4l2", device_index=0), V4L2Source)
    with pytest.raises(SourceError, match="未知的 Edge 采集源类型"):
        create_edge_source("flir")


class _BrokenCap:
    def isOpened(self):
        return True

    def set(self, *_args):
        return True

    def read(self):
        return False, None

    def get(self, *_args):
        return 0

    def release(self):
        pass


def test_v4l2_read_failure_raises_source_error():
    source = V4L2Source(capture=_BrokenCap())
    with pytest.raises(SourceError, match="取帧失败"):
        source.capture()
    source.close()


class _RecordingCap:
    """记录 set() 调用，用于验证 FOURCC 是否被显式设置。"""

    def __init__(self):
        self.sets = []

    def isOpened(self):
        return True

    def set(self, prop, value):
        self.sets.append((prop, value))
        return True

    def read(self):
        import numpy as np

        return True, np.zeros((8, 8, 3), dtype=np.uint8)

    def get(self, *_args):
        return 0

    def release(self):
        pass


def test_v4l2_sets_mjpg_fourcc_by_default():
    """R1 实测：1080p 下 YUYV 只有 5fps，必须显式选 MJPG。"""
    cap = _RecordingCap()
    source = V4L2Source(capture=cap, width=1920, height=1080, fps=30)
    source.probe()
    props = [p for p, _ in cap.sets]
    # cv2.CAP_PROP_FOURCC == 6
    assert 6 in props, f"未设置 FOURCC，实际 set 调用: {cap.sets}"
    assert source.status()["fourcc"] == "MJPG"
    source.close()


def test_v4l2_fourcc_can_be_overridden():
    cap = _RecordingCap()
    source = V4L2Source(capture=cap, fourcc="YUYV")
    source.probe()
    assert source.status()["fourcc"] == "YUYV"
    source.close()


def test_picamera2_missing_dependency_is_reported_clearly():
    pytest.importorskip
    try:
        import picamera2  # noqa: F401
    except Exception:
        source = PiCamera2Source()
        with pytest.raises(SourceError, match="Picamera2"):
            source.open()
    else:  # 在装有 Picamera2 的机器上跳过“缺依赖”用例
        pytest.skip("picamera2 已安装，跳过缺依赖用例")
def test_v4l2_warmup_discards_frames():
    """预热：打开后丢弃前 N 帧，避免首帧曝光未收敛被当参考帧。"""
    cap = _RecordingCap()
    source = V4L2Source(capture=cap, warmup_frames=3)
    source.probe()
    assert source.status()["warmup_frames"] == 3
    source.capture()
    assert source.status()["discarded"] == 3
    source.close()
