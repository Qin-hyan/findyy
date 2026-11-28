"""生命周期、观察机会、移动状态与首见证据的自动化验收（模拟数据，明确标注）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from findy.lifecycle import LifecycleManager
from findy.memory_events import MemoryEventTracker
from findy.sources import CaptureMeta
from findy.util import to_iso

TZ = timezone.utc


def _iso(dt: datetime) -> str:
    return to_iso(dt)


def _camera(db):
    return db.ensure_camera("test", "replay", "mock", 320, 240, "Asia/Shanghai")


def _capture(db, camera_id: int, at: datetime, *, status="ok", source="upload", seq=None) -> int:
    cid, _ = db.add_capture(
        {
            "camera_id": camera_id,
            "device_seq": seq if seq is not None else int(at.timestamp() * 1000),
            "captured_at_utc": _iso(at),
            "captured_at_local": _iso(at),
            "time_synced": 1,
            "time_source": "client",
            "received_at_utc": _iso(at),
            "file_path": f"tests/{at.timestamp()}.jpg",
            "image_width": 320,
            "image_height": 240,
            "image_bytes": 1,
            "source_kind": source,
            "status": status,
        }
    )
    return cid


def _track(db, class_id: int, at: datetime, capture_id: int) -> int:
    return db.create_track(
        class_id=class_id,
        label="杯子",
        color="白色",
        color_hex="#ffffff",
        prototype=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
        color_hist=np.zeros(8, dtype=np.float32),
        seen_iso=_iso(at),
        capture_id=capture_id,
        region_id=None,
        bbox_norm="0.1,0.1,0.3,0.3",
        first_region_name="书桌",
    )


def _make_observed_track(db, camera_id: int, class_id: int, at: datetime):
    cap = _capture(db, camera_id, at, seq=1)
    tid = _track(db, class_id, at, cap)
    did = db.add_detection(
        {
            "capture_id": cap,
            "track_id": tid,
            "class_id": class_id,
            "bbox_norm": "0.1,0.1,0.3,0.3",
            "bbox_px": "32,24,96,72",
            "conf": 0.9,
            "embedding": np.array([1, 0, 0, 0], dtype=np.float32).tobytes(),
            "color_hist": np.zeros(8, dtype=np.float32).tobytes(),
            "link_status": "new",
            "link_method": "new",
            "captured_at_utc": _iso(at),
            "created_at_utc": _iso(at),
        }
    )
    db.set_first_observation(
        tid,
        capture_id=cap,
        detection_id=did,
        region_id=None,
        region_name="书桌",
        bbox_norm="0.1,0.1,0.3,0.3",
    )
    return tid, cap, did


def _opportunities(db, camera_id: int, start: datetime, days: int, per_day: int = 4, *, valid=True):
    for day in range(days):
        for i in range(per_day):
            at = start + timedelta(days=day, hours=i + 1)
            cap = _capture(db, camera_id, at, status="ok" if valid else "low_quality")
            db.record_opportunity(
                camera_id=camera_id,
                capture_id=cap,
                observed_at_utc=_iso(at),
                source_kind="upload",
                valid=valid,
                invalid_reason=None if valid else "low_quality_or_occluded",
            )


def _set_last_seen(db, track_id: int, at: datetime):
    with db.connect() as conn:
        conn.execute(
            "UPDATE tracks SET last_confirmed_seen_at=?, last_seen_utc=?, last_seen_location='书桌',"
            " last_confirmed_region_id=NULL, movement_status='NEVER_MOVED' WHERE id=?",
            (_iso(at), _iso(at), track_id),
        )


def test_insufficient_opportunities_do_not_mark_inactive(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now - timedelta(days=10))
    _set_last_seen(db, tid, now - timedelta(days=10))
    _opportunities(db, camera_id, now - timedelta(days=2), 2, per_day=2)  # 只有 4 次
    result = LifecycleManager(db).refresh(now=now)
    assert result["changed"] == []
    assert db.get_track(tid)["lifecycle_status"] == "ACTIVE"


def test_enough_recent_opportunities_mark_inactive(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now - timedelta(days=8))
    _set_last_seen(db, tid, now - timedelta(days=8))
    _opportunities(db, camera_id, now - timedelta(days=6), 6, per_day=4)
    result = LifecycleManager(db).refresh(now=now)
    assert len(result["changed"]) == 1
    assert db.get_track(tid)["lifecycle_status"] == "INACTIVE"
    events = db.lifecycle_events(tid)
    assert events[0]["kind"] == "became_inactive"


def test_exactly_seven_days_is_not_yet_inactive(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now - timedelta(days=7))
    _set_last_seen(db, tid, now - timedelta(days=7))
    _opportunities(db, camera_id, now - timedelta(days=6), 6, per_day=4)
    LifecycleManager(db).refresh(now=now)
    assert db.get_track(tid)["lifecycle_status"] == "ACTIVE"


def test_replay_frames_do_not_count_as_real_opportunities(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now - timedelta(days=10))
    _set_last_seen(db, tid, now - timedelta(days=10))
    for day in range(6):
        for i in range(4):
            at = now - timedelta(days=6) + timedelta(days=day, hours=i + 1)
            cap = _capture(db, camera_id, at, seq=80000 + day * 10 + i, source="replay")
            db.record_opportunity(
                camera_id=camera_id,
                capture_id=cap,
                observed_at_utc=_iso(at),
                source_kind="replay",
                valid=False,
                invalid_reason="replay_not_real",
            )
    LifecycleManager(db).refresh(now=now)
    assert db.get_track(tid)["lifecycle_status"] == "ACTIVE"


def test_device_offline_does_not_mark_inactive(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now - timedelta(days=10))
    _set_last_seen(db, tid, now - timedelta(days=10))
    # 只在 4 天前有观察机会，最后 3 天设备离线，不应判定物品失效。
    _opportunities(db, camera_id, now - timedelta(days=5), 3, per_day=5)
    LifecycleManager(db).refresh(now=now)
    assert db.get_track(tid)["lifecycle_status"] == "ACTIVE"


def test_occlusion_and_detection_failure_do_not_count_as_opportunities(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now - timedelta(days=10))
    _set_last_seen(db, tid, now - timedelta(days=10))
    _opportunities(db, camera_id, now - timedelta(days=6), 6, per_day=6, valid=False)
    LifecycleManager(db).refresh(now=now)
    assert db.get_track(tid)["lifecycle_status"] == "ACTIVE"


def test_reappearance_restores_identity_and_keeps_first_evidence(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 20, tzinfo=TZ)
    tid, cap, did = _make_observed_track(db, camera_id, class_id, now - timedelta(days=10))
    first_before = db.get_track(tid)
    _set_last_seen(db, tid, now - timedelta(days=8))
    _opportunities(db, camera_id, now - timedelta(days=6), 6, per_day=4)
    LifecycleManager(db).refresh(now=now)
    assert db.get_track(tid)["lifecycle_status"] == "INACTIVE"
    inactive_view = LifecycleManager(db).object_history(tid, move_limit=3)
    assert inactive_view["case"] == "inactive"
    assert inactive_view["last_observation"]["image_url"].startswith("/api/captures/")
    assert len(inactive_view["last_observation"]["bbox_norm"]) == 4

    tracker = MemoryEventTracker(db)
    new_cap = _capture(db, camera_id, now, seq=9999)
    new_did = db.add_detection(
        {
            "capture_id": new_cap,
            "track_id": tid,
            "class_id": class_id,
            "bbox_norm": "0.1,0.1,0.3,0.3",
            "bbox_px": "32,24,96,72",
            "conf": 0.91,
            "embedding": np.array([1, 0, 0, 0], dtype=np.float32).tobytes(),
            "color_hist": np.zeros(8, dtype=np.float32).tobytes(),
            "link_status": "matched",
            "link_method": "prototype",
            "captured_at_utc": _iso(now),
            "created_at_utc": _iso(now),
        }
    )
    tracker.on_confirmed_observation(
        object_id=tid,
        detection_id=new_did,
        capture_id=new_cap,
        region_id=None,
        region_name="书桌",
        observed_at_utc=_iso(now),
        confidence=0.91,
    )
    restored = db.get_track(tid)
    assert restored["lifecycle_status"] == "ACTIVE"
    assert restored["first_detection_id"] == first_before["first_detection_id"] == did
    assert restored["first_capture_id"] == first_before["first_capture_id"] == cap
    assert db.lifecycle_events(tid)[0]["kind"] == "reappeared"


def test_first_observation_is_not_overwritten(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    start = datetime(2026, 1, 1, tzinfo=TZ)
    tid, cap, did = _make_observed_track(db, camera_id, class_id, start)
    later_cap = _capture(db, camera_id, start + timedelta(days=1), seq=2)
    later_did = db.add_detection(
        {
            "capture_id": later_cap,
            "track_id": tid,
            "class_id": class_id,
            "bbox_norm": "0.5,0.5,0.8,0.8",
            "bbox_px": "160,120,256,192",
            "conf": 0.9,
            "embedding": np.array([1, 0, 0, 0], dtype=np.float32).tobytes(),
            "color_hist": np.zeros(8, dtype=np.float32).tobytes(),
            "link_status": "matched",
            "link_method": "prototype",
            "captured_at_utc": _iso(start + timedelta(days=1)),
            "created_at_utc": _iso(start + timedelta(days=1)),
        }
    )
    db.set_first_observation(
        tid,
        capture_id=later_cap,
        detection_id=later_did,
        region_id=None,
        region_name="抽屉",
        bbox_norm="0.5,0.5,0.8,0.8",
    )
    row = db.get_track(tid)
    assert row["first_capture_id"] == cap
    assert row["first_detection_id"] == did
    assert row["first_bbox_norm"] == "0.1,0.1,0.3,0.3"
    assert row["first_region_name"] == "书桌"


def test_same_position_100_observations_create_no_move_events(db, catalog, config):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    config.memory.move_confirm_observations = 2
    config.memory.move_confirm_min_seconds = 10
    now = datetime(2026, 1, 1, tzinfo=TZ)
    tid, cap, did = _make_observed_track(db, camera_id, class_id, now)
    tracker = MemoryEventTracker(db, config)
    tracker.on_confirmed_observation(
        object_id=tid, detection_id=did, capture_id=cap,
        region_id=None, region_name="书桌", observed_at_utc=_iso(now), confidence=0.9,
    )
    for i in range(100):
        at = now + timedelta(seconds=20 * i)
        cid = _capture(db, camera_id, at, seq=1000 + i)
        det = db.add_detection(
            {
                "capture_id": cid, "track_id": tid, "class_id": class_id,
                "bbox_norm": "0.1,0.1,0.3,0.3", "bbox_px": "32,24,96,72", "conf": 0.9,
                "embedding": b"", "color_hist": b"", "link_status": "matched",
                "link_method": "prototype", "captured_at_utc": _iso(at), "created_at_utc": _iso(at),
            }
        )
        tracker.on_confirmed_observation(
            object_id=tid, detection_id=det, capture_id=cid,
            region_id=None, region_name="书桌", observed_at_utc=_iso(at), confidence=0.9,
        )
    assert db_moves(db, tid) == []
    assert db.get_track(tid)["movement_status"] == "NEVER_MOVED"


def test_position_change_needs_stable_hits_and_return_creates_new_event(db, catalog, config):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    config.memory.move_confirm_observations = 2
    config.memory.move_confirm_min_seconds = 10
    now = datetime(2026, 1, 1, tzinfo=TZ)
    tid, cap, did = _make_observed_track(db, camera_id, class_id, now)
    tracker = MemoryEventTracker(db, config)
    tracker.on_confirmed_observation(
        object_id=tid, detection_id=did, capture_id=cap,
        region_id=None, region_name="书桌", observed_at_utc=_iso(now), confidence=0.9,
    )

    def observe(region: str, at: datetime, seq: int) -> int:
        cid = _capture(db, camera_id, at, seq=seq)
        det = db.add_detection(
            {
                "capture_id": cid, "track_id": tid, "class_id": class_id,
                "bbox_norm": "0.1,0.1,0.3,0.3", "bbox_px": "32,24,96,72", "conf": 0.9,
                "embedding": b"", "color_hist": b"", "link_status": "matched",
                "link_method": "prototype", "captured_at_utc": _iso(at), "created_at_utc": _iso(at),
            }
        )
        tracker.on_confirmed_observation(
            object_id=tid, detection_id=det, capture_id=cid,
            region_id=None, region_name=region, observed_at_utc=_iso(at), confidence=0.9,
        )
        return det

    # 第一次看到抽屉：MOVING，不写移动事件
    observe("抽屉", now + timedelta(seconds=20), 2001)
    assert db_moves(db, tid) == []
    assert db.get_track(tid)["movement_status"] == "MOVING"
    # 第二次稳定命中：写入移动事件
    observe("抽屉", now + timedelta(seconds=40), 2002)
    moves = db_moves(db, tid)
    assert len(moves) == 1 and moves[-1]["to_region_name"] == "抽屉"
    assert db.get_track(tid)["movement_status"] == "MOVED_STABLE"
    # 返回书桌：同样需要稳定确认，且创建新的移动事件
    observe("书桌", now + timedelta(seconds=60), 2003)
    assert len(db_moves(db, tid)) == 1
    observe("书桌", now + timedelta(seconds=80), 2004)
    moves = db_moves(db, tid)
    assert len(moves) == 2 and moves[-1]["to_region_name"] == "书桌"


def db_moves(db, track_id: int):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM memory_events WHERE object_id=? ORDER BY id", (track_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def test_default_display_limits_three_moves_but_db_keeps_six(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 1, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now)
    for i in range(6):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO memory_events(object_id, kind, from_region_name, to_region_name,"
                " moved_at_utc, confirmed_at_utc, dedupe_key, created_at_utc, status)"
                " VALUES (?, 'move', ?, ?, ?, ?, ?, ?, 'active')",
                (
                    tid, f"位置{i}", f"位置{i+1}", _iso(now + timedelta(hours=i + 1)),
                    _iso(now + timedelta(hours=i + 1)), f"{tid}:test{i}", _iso(now),
                ),
            )
    view = LifecycleManager(db).object_history(tid, move_limit=3)
    assert view["move_count"] == 6
    assert len(view["moves"]) == 3
    assert view["moves_truncated"] is True
    assert len(db_moves(db, tid)) == 6


def test_never_moved_item_exposes_first_and_last_but_no_repeated_rows(db, catalog):
    camera_id = _camera(db)
    class_id = db.sync_catalog(catalog)["杯子"]
    now = datetime(2026, 1, 1, tzinfo=TZ)
    tid, _, _ = _make_observed_track(db, camera_id, class_id, now)
    view = LifecycleManager(db).object_history(tid, move_limit=3)
    assert view["case"] == "never_moved"
    assert view["first_observation"]["capture_id"]
    assert view["last_observation"]["capture_id"]
    assert view["moves"] == []


def test_inactive_item_reappears_through_pipeline(pipeline):
    """完整链路：身份候选池仍包含失效物品，重见后恢复 ACTIVE 且首见不变。"""
    from test_memory_events import _frame, _meta

    pipeline.cfg.quality.enabled = False
    first = pipeline.observe(_frame(), _meta("2026-01-01T02:00:00Z"))
    assert first.ok
    det = next(d for d in first.detections if d["class"] == "杯子")
    tid = int(det["track_id"])
    before = pipeline.db.get_track(tid)
    with pipeline.db.connect() as conn:
        conn.execute("UPDATE tracks SET lifecycle_status='INACTIVE' WHERE id=?", (tid,))
    again = pipeline.observe(_frame(), _meta("2026-01-09T02:00:00Z"))
    assert again.ok
    matched = next(d for d in again.detections if d["class"] == "杯子")
    assert matched["link_status"] == "matched"
    assert int(matched["track_id"]) == tid
    after = pipeline.db.get_track(tid)
    assert after["lifecycle_status"] == "ACTIVE"
    assert after["first_detection_id"] == before["first_detection_id"]
    events = pipeline.db.lifecycle_events(tid)
    assert events and events[0]["kind"] == "reappeared"

