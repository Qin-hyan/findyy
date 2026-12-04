"""EdgeRunner 编排单元测试（Mock 相机 + 假隐私，不触碰真实相机）。"""
from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from findy.db import Database  # noqa: E402
from findy.edge import MockCameraSource  # noqa: E402
from findy.edge.change_detection import ChangeDetectionConfig, ChangePipeline  # noqa: E402
from findy.edge.events import EdgeEventManager, EventStore, KeyframeSelector, UploadScheduler  # noqa: E402
from findy.edge.runner import EdgeRunner  # noqa: E402


class FakePrivacy:
    def __init__(self, passed=True):
        self.passed = passed

    def process(self, image, *, source_kind="webcam"):
        from PIL import Image

        return _R(self.passed, Image.new("RGB", image.size, (0, 0, 0)))


class _R:
    def __init__(self, passed, image):
        self.passed = passed
        self.image = image
        self.status = "passed" if passed else "failed"

    def metadata(self):
        return {"status": self.status, "passed": self.passed, "methods": ["fake"], "regions": []}


class SeqSource:
    """按顺序返回固定 BGR 帧的假采集源（编码成 JPEG）。"""

    kind = "mock"

    def __init__(self, frames):
        self.frames = list(frames)
        self.i = 0
        self.closed = False

    def probe(self):
        raise NotImplementedError

    def capture(self):
        from findy.sources import CaptureMeta, Frame

        img = self.frames[min(self.i, len(self.frames) - 1)]
        self.i += 1
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        assert ok
        meta = CaptureMeta(
            source="webcam", source_ref="seq", camera_name="seq", time_synced=True,
            time_source="host", captured_at_utc="2026-11-28T00:00:00Z",
            captured_at_local="2026-11-28 08:00:00", epoch_s=1.0, device_seq=self.i,
            device_id="seq",
        )
        return Frame(jpeg=buf.tobytes(), meta=meta)

    def motion(self):
        return {}

    def close(self):
        self.closed = True


def _cfg():
    cfg = ChangeDetectionConfig()
    cfg.analysis_width = 320
    cfg.analysis_height = 180
    cfg.persist_hits = 2
    cfg.persist_span_s = 0.0
    cfg.auto_rebaseline_s = 60.0
    cfg.min_brightness = 1.0
    return cfg


def _db(tmp_path):
    db = Database(str(tmp_path / "runner.sqlite"))
    db.init_schema()
    return db


def _manager(db, tmp_path, *, authorized=True, privacy_passed=True):
    store = EventStore(db)
    store.ensure_schema()
    cam = db.ensure_camera("r", "edge", "mock", 320, 180, "Asia/Shanghai")
    sel = KeyframeSelector(FakePrivacy(privacy_passed), base_dir=tmp_path / "events", rel_root=tmp_path)
    mgr = EdgeEventManager(store, sel, UploadScheduler(min_interval_s=0),
                           camera_id=cam, upload_authorized=authorized)
    return mgr, store


def _frame(value=120, rect=False):
    img = np.full((180, 320, 3), value, dtype=np.uint8)
    if rect:
        img[60:74, 40:54] = 250
    return img


def test_runner_no_change_no_event(tmp_path):
    db = _db(tmp_path)
    mgr, store = _manager(db, tmp_path)
    src = SeqSource([_frame()] * 5)
    runner = EdgeRunner(src, ChangePipeline(_cfg()), mgr, clock=lambda: 1000.0)
    for _ in range(5):
        out = runner.step()
        assert out["ok"] is True
    assert store.stats()["total"] == 0
    assert runner.status.events == 0


def test_runner_change_creates_event_and_keyframes(tmp_path):
    db = _db(tmp_path)
    mgr, store = _manager(db, tmp_path)
    frames = [_frame()] * 4 + [_frame(rect=True)] * 4
    src = SeqSource(frames)
    t = {"v": 1000.0}
    runner = EdgeRunner(src, ChangePipeline(_cfg()), mgr, clock=lambda: t["v"])
    events = []
    for _ in range(len(frames)):
        t["v"] += 1.0
        out = runner.step()
        if out.get("stage") == "event":
            events.append(out)
    assert runner.status.changes >= 1
    assert store.stats()["total"] >= 1, "应至少落一个事件"
    ev = events[0]
    assert ev["keyframes"]["ok"] is True
    assert (tmp_path / ev["keyframes"]["after_path"]).exists()


def test_runner_handles_capture_failure_without_raising(tmp_path):
    db = _db(tmp_path)
    mgr, _ = _manager(db, tmp_path)

    class Boom(SeqSource):
        def capture(self):
            from findy.sources import SourceError

            raise SourceError("camera gone")

    runner = EdgeRunner(Boom([_frame()]), ChangePipeline(_cfg()), mgr, clock=lambda: 1000.0)
    out = runner.step()
    assert out["ok"] is False and out["stage"] == "capture"
    assert runner.status.capture_failures == 1


def test_runner_keyframe_failure_is_counted(tmp_path):
    db = _db(tmp_path)
    mgr, store = _manager(db, tmp_path, privacy_passed=False)
    frames = [_frame()] * 4 + [_frame(rect=True)] * 4
    runner = EdgeRunner(SeqSource(frames), ChangePipeline(_cfg()), mgr, clock=lambda: 1000.0)
    for _ in range(len(frames)):
        runner.step()
    if runner.status.events:
        assert runner.status.keyframe_failures >= 1
        assert store.stats()["total"] == 0, "隐私失败不应落事件行"


def test_runner_run_n_frames(tmp_path):
    db = _db(tmp_path)
    mgr, _ = _manager(db, tmp_path)
    runner = EdgeRunner(SeqSource([_frame()] * 10), ChangePipeline(_cfg()), mgr, clock=lambda: 1000.0)
    result = runner.run(max_frames=3, interval_s=0, sleep=lambda s: None)
    assert result["frames"] == 3

def test_runner_skips_overexposed_frame_as_reference(tmp_path):
    """Pi 实测：相机刚打开首帧接近全白，不能当 before 帧。

    需要推进时钟：settle-compare 要等画面稳定才结算，时钟不动永远等不到。
    """
    db = _db(tmp_path)
    mgr, _store = _manager(db, tmp_path)
    white = np.full((180, 320, 3), 252, dtype=np.uint8)   # 过曝帧
    normal = _frame()
    frames = [white] * 2 + [normal] * 10 + [_frame(rect=True)] * 8
    t = {"v": 1000.0}
    runner = EdgeRunner(SeqSource(frames), ChangePipeline(_cfg()), mgr,
                        clock=lambda: t["v"])
    for _ in range(len(frames)):
        t["v"] += 0.25
        runner.step()
    # 关键断言：稳定参考帧不是那张过曝帧
    assert runner._last_stable_frame is not None
    assert float(runner._last_stable_frame.mean()) < 200.0
