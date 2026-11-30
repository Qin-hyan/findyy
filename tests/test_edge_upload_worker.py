"""上传 worker 单元测试（临时库 + 假 provider + 假 sink，不联网）。"""
from __future__ import annotations

import json

import pytest

from findy.db import Database
from findy.edge.change_detection import ChangeEvent, ChangeRegion
from findy.edge.events import EventStore, UploadScheduler
from findy.edge.upload_worker import JsonFileSink, UploadWorker


@pytest.fixture()
def db(tmp_path):
    database = Database(str(tmp_path / "worker.sqlite"))
    database.init_schema()
    return database


@pytest.fixture()
def camera_id(db):
    return db.ensure_camera("w", "edge", "mock", 320, 180, "Asia/Shanghai")


def make_event(uid="evt-1", dedupe="d1"):
    return ChangeEvent(
        event_uid=uid, event_type="object_change", started_at=1.0, confirmed_at=2.0,
        regions=[ChangeRegion(0.1, 0.1, 0.2, 0.2, 0.004, z=9.0)],
        confidence=0.8, trigger_reason="settle_compare", dedupe_key=dedupe,
        scores={"score": 0.8},
    )


def seed(store, camera_id, tmp_path, uid="evt-1", dedupe="d1", authorized=True,
         privacy="passed"):
    """写一条事件 + 两张关键帧文件，返回 event_uid。"""
    folder = tmp_path / "events" / uid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "before.jpg").write_bytes(b"\xff\xd8before\xff\xd9")
    (folder / "after.jpg").write_bytes(b"\xff\xd8after\xff\xd9")
    rec = store.create(
        make_event(uid=uid, dedupe=dedupe), camera_id=camera_id,
        before_path=f"events/{uid}/before.jpg", after_path=f"events/{uid}/after.jpg",
        privacy_status=privacy, upload_authorized=authorized,
    )
    store.set_state(rec.event_uid, "queued", processing_status="queued")
    return rec.event_uid


class _Cfg:
    class vision:
        vlm_timeout_seconds = 60


def ok_pair(before, after, cfg, **kw):
    return {"ok": True, "schema_valid": True, "latency_ms": 1200,
            "detections": [{"category": "鼠标"}], "same_object": True,
            "position_changed": True, "cost_cny": 0.0003, "raw_text": "{}"}


def test_tick_uploads_due_event_and_writes_sink(db, camera_id, tmp_path):
    store = EventStore(db); store.ensure_schema()
    uid = seed(store, camera_id, tmp_path)
    sink = JsonFileSink(tmp_path)
    worker = UploadWorker(store, UploadScheduler(min_interval_s=0), cfg=_Cfg(),
                          sink=sink, data_dir=tmp_path, pair_callable=ok_pair)
    rep = worker.tick()
    assert rep.scanned == 1 and rep.uploaded == 1 and rep.failed == 0
    row = store.get(uid)
    assert row["state"] == "uploaded" and row["processing_status"] == "done"
    written = json.loads((tmp_path / "events" / uid / "vision_result.json").read_text(encoding="utf-8"))
    assert written["event_uid"] == uid
    assert written["result"]["same_object"] is True


def test_tick_skips_unauthorized(db, camera_id, tmp_path):
    store = EventStore(db); store.ensure_schema()
    seed(store, camera_id, tmp_path, authorized=False)
    worker = UploadWorker(store, UploadScheduler(min_interval_s=0), cfg=_Cfg(),
                          sink=JsonFileSink(tmp_path), data_dir=tmp_path,
                          pair_callable=ok_pair)
    rep = worker.tick()
    # 未授权事件在 SQL 层就被过滤（due_for_upload 只取 upload_authorized=1），
    # 因此 worker 根本不会看到它——这比"取出来再跳过"更省事。
    assert rep.scanned == 0
    assert rep.uploaded == 0


def test_tick_retries_then_fails(db, camera_id, tmp_path):
    store = EventStore(db); store.ensure_schema()
    uid = seed(store, camera_id, tmp_path)

    def bad_pair(before, after, cfg, **kw):
        return {"ok": False, "stage": "provider", "error": "timeout"}

    worker = UploadWorker(store, UploadScheduler(min_interval_s=0), cfg=_Cfg(),
                          sink=JsonFileSink(tmp_path), data_dir=tmp_path,
                          pair_callable=bad_pair, max_attempts=2)
    first = worker.tick()
    assert first.failed == 1
    row = store.get(uid)
    assert row["state"] == "queued" and row["upload_attempts"] == 1
    # 把重试时间拨到过去，再跑一次 → 达到 max_attempts 变 failed
    with db.connect() as conn:
        conn.execute("UPDATE change_events SET next_retry_at_utc=NULL WHERE event_uid=?", (uid,))
    second = worker.tick()
    assert second.failed == 1
    row = store.get(uid)
    assert row["state"] == "failed" and row["upload_attempts"] == 2


def test_tick_marks_failed_when_keyframes_missing(db, camera_id, tmp_path):
    store = EventStore(db); store.ensure_schema()
    rec = store.create(make_event(), camera_id=camera_id,
                       before_path="events/missing/before.jpg",
                       after_path="events/missing/after.jpg",
                       privacy_status="passed", upload_authorized=True)
    store.set_state(rec.event_uid, "queued", processing_status="queued")
    worker = UploadWorker(store, UploadScheduler(min_interval_s=0), cfg=_Cfg(),
                          sink=JsonFileSink(tmp_path), data_dir=tmp_path,
                          pair_callable=ok_pair, max_attempts=1)
    rep = worker.tick()
    assert rep.failed == 1
    assert "关键帧缺失" in rep.errors[0]


def test_tick_respects_hourly_cap(db, camera_id, tmp_path):
    store = EventStore(db); store.ensure_schema()
    seed(store, camera_id, tmp_path, uid="e1", dedupe="d1")
    seed(store, camera_id, tmp_path, uid="e2", dedupe="d2")
    sched = UploadScheduler(min_interval_s=0, max_per_hour=1)
    worker = UploadWorker(store, sched, cfg=_Cfg(), sink=JsonFileSink(tmp_path),
                          data_dir=tmp_path, pair_callable=ok_pair)
    rep = worker.tick(batch=5)
    assert rep.uploaded == 1
    assert any(d.get("skip") == "hourly_cap" for d in rep.details)


def test_run_for_returns_aggregate(db, camera_id, tmp_path):
    store = EventStore(db); store.ensure_schema()
    seed(store, camera_id, tmp_path)
    worker = UploadWorker(store, UploadScheduler(min_interval_s=0), cfg=_Cfg(),
                          sink=JsonFileSink(tmp_path), data_dir=tmp_path,
                          pair_callable=ok_pair)
    out = worker.run_for(seconds=0.2, interval_s=0.05, sleep=lambda s: None)
    assert out["uploaded"] >= 1