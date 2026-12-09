"""Edge 采集服务单元测试（Mock 相机 + 内存 sink）。**不是硬件验收。**"""
from __future__ import annotations

import time

import pytest

from findy.edge import EdgeCaptureService, MockCameraSource
from findy.sources import SourceError


class MemorySink:
    def __init__(self, *, fail: bool = False):
        self.frames = []
        self.fail = fail

    def capture(self, jpeg, meta):
        if self.fail:
            raise RuntimeError("sink boom")
        self.frames.append((jpeg, meta))
        return {"ok": True, "capture_id": len(self.frames), "queued": True}


def test_capture_once_success_updates_counters():
    service = EdgeCaptureService(MockCameraSource(frames=5), MemorySink(), interval_seconds=0.01)
    result = service.capture_once()
    assert result.ok and result.capture_id == 1
    status = service.status()
    assert status["cycles"] == 1
    assert status["successes"] == 1
    assert status["failures"] == 0
    assert status["last_capture_id"] == 1


def test_source_error_counts_failure_and_marks_degraded():
    source = MockCameraSource(fail_times=1)
    service = EdgeCaptureService(source, MemorySink(), interval_seconds=0.01)
    result = service.capture_once()
    assert not result.ok and "模拟取帧失败" in (result.error or "")
    status = service.status()
    assert status["failures"] == 1
    assert status["consecutive_failures"] == 1
    assert status["state"] == "DEGRADED"

    # 下一帧成功后应恢复 RUNNING 并清零连续失败
    assert service.capture_once().ok
    status = service.status()
    assert status["state"] == "RUNNING"
    assert status["consecutive_failures"] == 0


def test_sink_failure_is_counted_not_raised():
    service = EdgeCaptureService(MockCameraSource(), MemorySink(fail=True), interval_seconds=0.01)
    result = service.capture_once()
    assert not result.ok
    assert "sink" in (result.error or "")
    assert service.status()["failures"] == 1


def test_backoff_grows_and_caps():
    service = EdgeCaptureService(MockCameraSource(), MemorySink(), base_backoff_seconds=1.0,
                                 max_backoff_seconds=5.0)
    service.consecutive_failures = 1
    assert service._backoff() == 1.0
    service.consecutive_failures = 3
    assert service._backoff() == 4.0
    service.consecutive_failures = 12
    assert service._backoff() == 5.0  # 上限


def test_service_start_stop_and_hook():
    source = MockCameraSource(frames=50)
    sink = MemorySink()
    hook_calls = {"n": 0}

    def hook(_source, _sink):
        hook_calls["n"] += 1

    service = EdgeCaptureService(source, sink, interval_seconds=0.02, pre_capture_hook=hook)
    started = service.start()
    assert started["started"] is True
    deadline = time.time() + 3.0
    while time.time() < deadline and len(sink.frames) < 3:
        time.sleep(0.02)
    stopped = service.stop()
    assert stopped["stopped"] is True
    assert len(sink.frames) >= 3
    assert hook_calls["n"] >= 3
    assert service.status()["state"] == "STOPPED"
    assert source.closed is True


def test_pause_stops_capturing_and_resume_restarts():
    sink = MemorySink()
    service = EdgeCaptureService(MockCameraSource(frames=100), sink, interval_seconds=0.02)
    service.start()
    deadline = time.time() + 3.0
    while time.time() < deadline and len(sink.frames) < 2:
        time.sleep(0.02)
    service.pause()
    time.sleep(0.1)
    frozen = len(sink.frames)
    time.sleep(0.15)
    assert len(sink.frames) <= frozen + 1  # 允许一次在途采集
    service.resume()
    deadline = time.time() + 3.0
    while time.time() < deadline and len(sink.frames) <= frozen:
        time.sleep(0.02)
    service.stop()
    assert len(sink.frames) > frozen


def test_unknown_source_kind_for_edge_service_is_rejected(tmp_path, monkeypatch):
    """Edge 服务不应接管 esp32 链路（保持旧链路不变）。"""
    from findy.edge.service import _edge_source_kind

    class _Cap:
        source = "esp32"

    class _Cfg:
        capture = _Cap()

    with pytest.raises(SourceError, match="不接管"):
        _edge_source_kind(_Cfg())

    class _Ok:
        source = "picamera2"

    class _Cfg2:
        capture = _Ok()

    assert _edge_source_kind(_Cfg2()) == "picamera2"