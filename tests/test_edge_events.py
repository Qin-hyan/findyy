"""Edge 事件层单元测试（临时库 + 合成帧，不触碰生产库、不联网）。"""
from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from findy.db import Database  # noqa: E402
from findy.edge.change_detection import ChangeEvent, ChangeRegion  # noqa: E402
from findy.edge.events import (  # noqa: E402
    EdgeEventManager,
    EventStore,
    KeyframeSelector,
    UploadScheduler,
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------
@pytest.fixture()
def db(tmp_path):
    database = Database(str(tmp_path / "edge_events.sqlite"))
    database.init_schema()
    return database


@pytest.fixture()
def camera_id(db):
    return db.ensure_camera("edge-events", "webcam", "mock", 320, 180, "Asia/Shanghai")


class FakePrivacy:
    """假隐私处理器：可控制通过/失败，不加载任何模型。"""

    def __init__(self, passed=True):
        self.passed = passed
        self.calls = 0

    def process(self, image, *, source_kind="webcam"):
        from PIL import Image

        self.calls += 1
        out = Image.new("RGB", image.size, (0, 0, 0))
        return _FakeResult(passed=self.passed, image=out)


class _FakeResult:
    def __init__(self, passed, image):
        self.passed = passed
        self.image = image
        self.status = "passed" if passed else "failed"
        self.elapsed_ms = 1

    def metadata(self):
        return {"status": self.status, "passed": self.passed, "methods": ["fake"], "regions": []}


def make_event(uid="evt-1", dedupe="d1", confidence=0.8):
    return ChangeEvent(
        event_uid=uid,
        event_type="object_change",
        started_at=100.0,
        confirmed_at=102.0,
        regions=[ChangeRegion(0.1, 0.1, 0.2, 0.2, 0.004, z=9.0)],
        confidence=confidence,
        trigger_reason="tile_z",
        dedupe_key=dedupe,
        scores={"region_strength": 9.0, "score": confidence},
    )


def frame(value=120):
    return np.full((180, 320, 3), value, dtype=np.uint8)


# ---------------------------------------------------------------------------
# EventStore
# ---------------------------------------------------------------------------
def test_store_requires_explicit_schema(db):
    store = EventStore(db)
    status = store.schema_status()
    assert status["applied"] is False

    applied = store.ensure_schema()
    assert applied["applied"] is True
    assert applied["user_version"] >= 9


def test_store_create_and_dedupe(db, camera_id):
    store = EventStore(db)
    store.ensure_schema()
    rec1 = store.create(make_event(), camera_id=camera_id, privacy_status="passed",
                        upload_authorized=True)
    assert rec1.created is True
    # 同 dedupe_key 再来一次 → 幂等，不新增
    rec2 = store.create(make_event(uid="evt-2", dedupe="d1"), camera_id=camera_id,
                        privacy_status="passed")
    assert rec2.created is False
    assert rec2.event_uid == rec1.event_uid
    assert store.stats()["total"] == 1


def test_store_state_machine_and_attempts(db, camera_id):
    store = EventStore(db)
    store.ensure_schema()
    rec = store.create(make_event(), camera_id=camera_id, privacy_status="passed",
                       upload_authorized=True)
    uid = rec.event_uid

    assert store.set_state(uid, "queued", processing_status="queued") is True
    first = store.record_attempt(uid, ok=False, error="timeout", retry_after_s=30, max_attempts=2)
    assert first["attempts"] == 1 and first["state"] == "queued" and first["next_retry_at"]
    second = store.record_attempt(uid, ok=False, error="timeout", retry_after_s=30, max_attempts=2)
    assert second["attempts"] == 2 and second["state"] == "failed"

    with pytest.raises(ValueError):
        store.set_state(uid, "not_a_state")


def test_store_mark_uploaded(db, camera_id):
    store = EventStore(db)
    store.ensure_schema()
    rec = store.create(make_event(), camera_id=camera_id, privacy_status="passed",
                       upload_authorized=True)
    out = store.record_attempt(rec.event_uid, ok=True)
    assert out["state"] == "uploaded"
    row = store.get(rec.event_uid)
    assert row["state"] == "uploaded" and row["processing_status"] == "done"


def test_due_for_upload_filters_authorization_and_privacy(db, camera_id):
    store = EventStore(db)
    store.ensure_schema()
    store.create(make_event(uid="a", dedupe="da"), camera_id=camera_id,
                 privacy_status="passed", upload_authorized=True)
    store.create(make_event(uid="b", dedupe="db"), camera_id=camera_id,
                 privacy_status="passed", upload_authorized=False)
    store.create(make_event(uid="c", dedupe="dc"), camera_id=camera_id,
                 privacy_status="failed", upload_authorized=True)
    due = store.due_for_upload()
    assert [r["event_uid"] for r in due] == ["a"]


# ---------------------------------------------------------------------------
# KeyframeSelector
# ---------------------------------------------------------------------------
def test_keyframes_write_redacted_images(tmp_path):
    sel = KeyframeSelector(FakePrivacy(True), base_dir=tmp_path / "events",
                           rel_root=tmp_path)
    out = sel.select("evt-kf", frame(100), frame(140))
    assert out.ok is True
    assert out.before_path and out.after_path
    assert (tmp_path / out.before_path).exists()
    assert out.before_sha256 and out.after_sha256
    # 隐私处理结果应是纯黑（假处理器返回黑图）
    img = cv2.imread(str(tmp_path / out.after_path))
    assert float(img.mean()) < 1.0


def test_keyframes_fail_closed_when_privacy_fails(tmp_path):
    sel = KeyframeSelector(FakePrivacy(False), base_dir=tmp_path / "events",
                           rel_root=tmp_path)
    out = sel.select("evt-bad", frame(), frame())
    assert out.ok is False
    assert "隐私" in (out.error or "")
    assert not (tmp_path / "events" / "evt-bad").exists(), "隐私失败不得落盘"


# ---------------------------------------------------------------------------
# UploadScheduler
# ---------------------------------------------------------------------------
def _evt(**over):
    base = {"event_uid": "e1", "state": "confirmed", "upload_authorized": 1,
            "privacy_status": "passed"}
    base.update(over)
    return base


def test_scheduler_blocks_unauthorized_and_privacy_failed():
    s = UploadScheduler()
    assert s.check(_evt(upload_authorized=0)).reason == "not_authorized"
    assert s.check(_evt(privacy_status="failed")).reason == "privacy_not_passed"
    assert s.check(_evt(state="uploaded")).reason == "terminal_state"
    assert s.check(_evt()).allowed is True


def test_scheduler_min_interval_and_hourly_cap():
    now = {"t": 1000.0}
    s = UploadScheduler(min_interval_s=20, max_per_hour=2, clock=lambda: now["t"])
    assert s.check(_evt()).allowed
    s.note_success()
    # 间隔内被挡
    assert s.check(_evt()).reason == "min_interval"
    now["t"] += 21
    assert s.check(_evt()).allowed
    s.note_success()
    now["t"] += 21
    # 每小时上限 2 已用完
    assert s.check(_evt()).reason == "hourly_cap"


def test_scheduler_daily_budget():
    now = {"t": 1000.0}
    s = UploadScheduler(daily_budget_cny=1.0, min_interval_s=0, clock=lambda: now["t"])
    s.note_success(cost_cny=0.6)
    now["t"] += 3600
    s.note_success(cost_cny=0.5)
    assert s.check(_evt()).reason == "daily_budget"
    now["t"] += 86400
    assert s.check(_evt()).allowed


def test_scheduler_stats():
    s = UploadScheduler()
    s.check(_evt(upload_authorized=0))
    stats = s.stats()
    assert stats["skipped"].get("not_authorized") == 1


# ---------------------------------------------------------------------------
# 编排层：事件 → 关键帧 → 落库 → 排队
# ---------------------------------------------------------------------------
def test_event_manager_end_to_end(db, camera_id, tmp_path):
    store = EventStore(db)
    store.ensure_schema()
    sel = KeyframeSelector(FakePrivacy(True), base_dir=tmp_path / "events", rel_root=tmp_path)
    sched = UploadScheduler(min_interval_s=0)
    mgr = EdgeEventManager(store, sel, sched, camera_id=camera_id, upload_authorized=True)

    out = mgr.handle(make_event(), frame(100), frame(140))
    assert out["ok"] is True
    assert out["upload"]["allowed"] is True
    row = store.get(out["event"]["event_uid"])
    assert row["state"] == "queued"
    assert row["before_path"] and row["after_path"]
    assert row["privacy_status"] == "passed"
    assert row["upload_authorized"] == 1


def test_event_manager_not_queued_when_unauthorized(db, camera_id, tmp_path):
    store = EventStore(db)
    store.ensure_schema()
    sel = KeyframeSelector(FakePrivacy(True), base_dir=tmp_path / "events", rel_root=tmp_path)
    mgr = EdgeEventManager(store, sel, UploadScheduler(), camera_id=camera_id,
                           upload_authorized=False)
    out = mgr.handle(make_event(), frame(), frame())
    assert out["ok"] is True
    assert out["upload"]["allowed"] is False
    assert out["upload"]["reason"] == "not_authorized"
    assert store.get(out["event"]["event_uid"])["state"] == "confirmed"


def test_event_manager_fails_when_privacy_fails(db, camera_id, tmp_path):
    store = EventStore(db)
    store.ensure_schema()
    sel = KeyframeSelector(FakePrivacy(False), base_dir=tmp_path / "events", rel_root=tmp_path)
    mgr = EdgeEventManager(store, sel, UploadScheduler(), camera_id=camera_id,
                           upload_authorized=True)
    out = mgr.handle(make_event(), frame(), frame())
    assert out["ok"] is False and out["stage"] == "keyframe"
    assert store.stats()["total"] == 0, "隐私失败不得产生事件行"