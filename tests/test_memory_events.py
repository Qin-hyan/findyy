"""长期移动事件：baseline、同位置不建事件、300 天间隔、幂等、时间异常、日志关联、dismiss。"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from PIL import Image

from findy.memory_events import MemoryEventTracker
from findy.sources import CaptureMeta
from findy.user_logs import UserLogStore

TZ = ZoneInfo("Asia/Shanghai")


def _frame() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (120, 120, 124)).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _meta(iso: str = "2026-10-28T02:00:00Z") -> CaptureMeta:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return CaptureMeta(
        source="upload",
        source_ref="memory-event-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local=dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


def _observe(pipeline, iso="2026-10-28T02:00:00Z"):
    pipeline.cfg.quality.enabled = False
    pipeline.cfg.memory.record_observations = False  # 测试手动控制事件写入
    result = pipeline.observe(_frame(), _meta(iso))
    assert result.ok and result.detections
    return result.detections[0], result.capture_id


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _confirm(tracker, det, capture_id, region_id, region_name, iso, confidence=0.9):
    return tracker.on_confirmed_observation(
        object_id=int(det["track_id"]),
        detection_id=int(det["detection_id"]),
        capture_id=int(capture_id),
        region_id=region_id,
        region_name=region_name,
        observed_at_utc=iso,
        confidence=confidence,
    )


def _new_detection(db, *, track_id: int, capture_id: int, class_id: int, conf: float = 0.9) -> int:
    """为测试创建一条真实 detection 行（新观测不能复用旧 detection_id，否则幂等键会阻止建事件）。"""
    from findy.util import utc_now_iso

    return db.add_detection(
        {
            "capture_id": int(capture_id),
            "track_id": int(track_id),
            "class_id": int(class_id),
            "bbox_norm": "0.1,0.1,0.4,0.5",
            "bbox_px": "32,24,128,120",
            "conf": conf,
            "embedding": b"\x00" * 8,
            "color_hist": b"\x00" * 8,
            "link_score": conf,
            "link_method": "prototype",
            "link_status": "matched",
            "captured_at_utc": None,
            "created_at_utc": utc_now_iso(),
        }
    )


def test_baseline_and_same_region_do_not_create_move(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    assert _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-01T00:00:00Z") is None
    assert _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-02T00:00:00Z") is None
    track = db.get_track(int(det["track_id"]))
    assert track["last_confirmed_seen_at"] == "2025-01-02T00:00:00Z"
    assert track["last_seen_location"] == "桌面左侧"
    assert track["last_confirmed_move_at"] is None
    assert tracker.list_events() == []


def test_move_event_and_300_day_gap(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-01T00:00:00Z")
    event1 = _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-02T00:00:00Z")
    assert event1 is not None
    assert event1["gap_days"] is None
    assert event1["from_region_name"] == "桌面左侧"
    assert event1["to_region_name"] == "桌面右侧"

    # 300 天后再移动：同一物品“上一次确认移动 → 本次确认移动”的间隔
    moved2 = datetime(2025, 1, 2, tzinfo=timezone.utc) + timedelta(days=300)
    class_id = int(pipeline.db.get_track(int(det["track_id"]))["class_id"])
    new_det_id = _new_detection(
        pipeline.db, track_id=int(det["track_id"]), capture_id=cap, class_id=class_id
    )
    det2 = dict(det)
    det2["detection_id"] = new_det_id
    event2 = _confirm(tracker, det2, cap, 1, "桌面左侧", _iso(moved2))
    assert event2 is not None
    assert event2["gap_days"] == 300.0
    assert event2["is_long_term"] is True
    assert event2["previous_event_id"] == event1["id"]

    long_events = tracker.long_term_events(limit=5)
    assert len(long_events) == 1
    assert long_events[0]["id"] == event2["id"]
    assert long_events[0]["preview_logs"] == []

    track = db.get_track(int(det["track_id"]))
    assert track["last_confirmed_move_at"] == _iso(moved2)
    assert track["last_confirmed_move_event_id"] == event2["id"]
    assert track["last_confirmed_move_location"] == "桌面左侧"


def test_same_detection_is_idempotent_and_duplicate_region_not_repeated(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-01T00:00:00Z")
    event1 = _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-02T00:00:00Z")
    assert event1 is not None
    assert _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-02T00:00:00Z") is None
    assert _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-03T00:00:00Z") is None
    assert len(tracker.list_events()) == 1
    # 同一 detection_id 再次调用（不同区域）也不重复建卡
    assert _confirm(tracker, det, cap, 1, "桌面左侧", "2025-02-01T00:00:00Z") is None
    assert len(tracker.list_events()) == 1


def test_stale_timestamp_does_not_create_event(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    _confirm(tracker, det, cap, 1, "桌面左侧", "2025-05-01T00:00:00Z")
    assert _confirm(tracker, det, cap, 2, "桌面右侧", "2025-04-01T00:00:00Z") is None
    assert tracker.list_events() == []


def test_event_detail_links_explicit_and_nearby_logs(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    object_id = int(det["track_id"])
    _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-01T00:00:00Z")
    event1 = _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-02T00:00:00Z")
    moved2 = datetime(2025, 1, 2, tzinfo=timezone.utc) + timedelta(days=300)
    class_id = int(pipeline.db.get_track(object_id)["class_id"])
    det2 = dict(det)
    det2["detection_id"] = _new_detection(
        pipeline.db, track_id=object_id, capture_id=cap, class_id=class_id
    )
    event2 = _confirm(tracker, det2, cap, 1, "桌面左侧", _iso(moved2))

    logs = UserLogStore(db, config.data_dir, config)
    near = logs.create(object_id=object_id, body="300 天前留下的日志")
    explicit = logs.create(
        object_id=object_id, body="我明确关联到那次移动", related_event_id=event1["id"]
    )
    # 把“接近上次移动”的日志创建时间改到上次移动附近（真实写入时间由用户行为决定）
    with db.connect() as conn:
        conn.execute(
            "UPDATE user_logs SET created_at_utc=? WHERE id=?",
            ("2025-01-05T00:00:00Z", int(near["id"])),
        )
    detail = tracker.event_detail(int(event2["id"]))
    assert detail is not None
    kinds = {log["id"]: log["link_kind"] for log in detail["related_logs"]}
    assert kinds[int(explicit["id"])] == "related_event"
    assert kinds[int(near["id"])] == "time_window_near_previous_move"
    notes = {log["id"]: log["link_note"] for log in detail["related_logs"]}
    assert "未确认" in notes[int(near["id"])]


def test_event_detail_without_logs_still_returns_event(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-01T00:00:00Z")
    event1 = _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-02T00:00:00Z")
    detail = tracker.event_detail(int(event1["id"]))
    assert detail is not None
    assert detail["related_logs"] == []
    assert detail["object_label"]


def test_dismiss_event_removes_from_long_term(config, db, pipeline):
    tracker = MemoryEventTracker(db, config)
    det, cap = _observe(pipeline)
    object_id = int(det["track_id"])
    class_id = int(db.get_track(object_id)["class_id"])
    _confirm(tracker, det, cap, 1, "桌面左侧", "2025-01-01T00:00:00Z")
    _confirm(tracker, det, cap, 2, "桌面右侧", "2025-01-02T00:00:00Z")
    moved2 = datetime(2025, 1, 2, tzinfo=timezone.utc) + timedelta(days=250)
    det2 = dict(det)
    det2["detection_id"] = _new_detection(
        db, track_id=object_id, capture_id=cap, class_id=class_id
    )
    event = _confirm(tracker, det2, cap, 1, "桌面左侧", _iso(moved2))
    assert event is not None
    assert event["gap_days"] == 250.0
    assert len(tracker.long_term_events(limit=5)) == 1
    tracker.dismiss_event(int(event["id"]))
    assert tracker.long_term_events(limit=5) == []
    assert tracker.get_event(int(event["id"]))["status"] == "dismissed"
    # 已 dismiss 的事件不会因再次观测而被重复创建（同一 detection 幂等键）
    assert _confirm(tracker, det, cap, 1, "桌面左侧", _iso(moved2 + timedelta(days=1))) is None
