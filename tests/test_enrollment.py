"""手动录入（enrollment）单测：不依赖真实相机（用假 source + 假 capture engine）。"""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from findy.config import Config
from findy.db import Database
from findy.refactor.capture import V8CaptureEngine
from findy.refactor.enrollment import EnrollmentService
from findy.refactor.observations import V8ObservationEngine
from findy.refactor.store import V8Store
from findy.sources import CaptureMeta, Frame


def _jpeg(color=(200, 200, 200)) -> bytes:
    img = Image.new("RGB", (320, 240), color)
    ImageDraw.Draw(img).rectangle((80, 60, 200, 180), fill=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


class FakeSource:
    """每次 capture 给一个不同亮度，模拟"转动物品"的多视角。"""

    def __init__(self):
        self.n = 0

    def capture(self) -> Frame:
        self.n += 1
        shade = 180 + (self.n % 5) * 12
        meta = CaptureMeta(
            source="upload", source_ref=f"fake-{self.n}", camera_name="fake",
            time_synced=True, time_source="host",
            captured_at_utc=f"2026-12-06T01:{self.n:02d}:00Z",
            captured_at_local=f"2026-12-06 09:{self.n:02d}:00", epoch_s=float(self.n),
        )
        return Frame(jpeg=_jpeg((shade, shade, shade)), meta=meta)


@pytest.fixture()
def env(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "enroll.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    store = V8Store(db)
    capture = V8CaptureEngine(cfg, db)
    observations = V8ObservationEngine(cfg, db, regions=[])
    source = FakeSource()
    service = EnrollmentService(
        cfg, db, store, capture, observations, lambda: source
    )
    return service, store, source


def test_start_requires_name(env):
    service, _store, _src = env
    with pytest.raises(ValueError):
        service.start(name="   ")


def test_capture_and_finish_creates_enrolled_object(env):
    service, store, _src = env
    session = service.start(name="耳机盒")
    assert session["frame_count"] == 0

    for _ in range(6):
        result = service.capture_frame(session["session_id"])
        assert result["ok"] is True
    assert result["frame_count"] == 6

    finished = service.finish(session["session_id"])
    assert finished["ok"] is True
    assert finished["observation_count"] == 6

    objects = store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1
    assert objects[0]["display_name"] == "耳机盒"
    assert objects[0]["user_confirmed"] in (True, 1), "手动录入应标记为人工确认"
    assert objects[0]["observation_count"] == 6, "所有角度都应挂到这个物品下"


def test_frames_are_independent_observations(env):
    service, _store, _src = env
    session = service.start(name="钥匙")
    first = service.capture_frame(session["session_id"])
    second = service.capture_frame(session["session_id"])
    assert first["observation_uid"] != second["observation_uid"]
    assert first["capture_id"] != second["capture_id"]


def test_finish_without_frames_fails(env):
    service, _store, _src = env
    session = service.start(name="笔")
    with pytest.raises(ValueError):
        service.finish(session["session_id"])


def test_session_expires(env, monkeypatch):
    service, _store, _src = env
    session = service.start(name="杯子")
    # 把创建时间拨到 11 分钟前
    service._sessions[session["session_id"]].created_at -= 700
    with pytest.raises(KeyError):
        service.get(session["session_id"])


def test_max_frames_guard(env):
    service, _store, _src = env
    session = service.start(name="书")
    for _ in range(24):
        service.capture_frame(session["session_id"])
    with pytest.raises(ValueError):
        service.capture_frame(session["session_id"])

def test_sequence_capture_picks_frames(env):
    """视频模式：连续录 2 秒，应保存若干净帧且都是独立观察。"""
    service, store, _src = env
    session = service.start(name="耳机盒")
    result = service.capture_sequence(session["session_id"], seconds=2.0, max_frames=3, interval_s=0.2)
    assert result["frames_saved"] >= 1
    assert result["frame_count"] == result["frames_saved"]

    finished = service.finish(session["session_id"])
    objects = store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1
    assert objects[0]["observation_count"] == finished["observation_count"]
