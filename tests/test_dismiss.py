"""删除误检观察（dismiss）单测。"""
from __future__ import annotations

import pytest

from findy.config import Config
from findy.db import Database
from findy.refactor.runtime import V8Runtime


@pytest.fixture()
def v8(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "v8.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.vision.v2_cloud_upload_authorized = True
    cfg.vision.vlm_min_interval_seconds = 0
    cfg.retention.enabled = False
    cfg.backup.enabled = False
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    return V8Runtime(cfg, db)


def _observe(v8, *, category: str, iso: str):
    import io

    from PIL import Image, ImageDraw

    from findy.sources import CaptureMeta

    img = Image.new("RGB", (320, 240), (150, 150, 150))
    ImageDraw.Draw(img).rectangle((40, 40, 200, 200), fill=(220, 220, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    meta = CaptureMeta(
        source="upload", source_ref="t.jpg", camera_name="t", time_synced=True,
        time_source="host", captured_at_utc=iso, captured_at_local=iso, epoch_s=1.0,
    )
    result = v8.capture.capture(buf.getvalue(), meta, enqueue=False, cloud_authorized=True)
    assert result["ok"] is True

    def vision(*_a, **_k):
        return {
            "ok": True, "schema_valid": True, "provider": "fake", "model_id": "m",
            "prompt_version": "v2", "latency_ms": 1,
            "background": {"description": "灰", "color": "灰", "material": "木"},
            "detections": [{
                "category": category, "description": category,
                "bbox": [0.2, 0.2, 0.6, 0.6], "confidence": 0.8,
                "identification_status": "identified", "uncertainty_reason": "",
            }],
            "uncertainty": "low", "evidence_level": "direct_visual", "error": None,
        }

    v8.vision.vision_callable = vision
    out = v8.vision.process_capture(result["capture_id"])
    assert out["ok"] is True
    return v8.store.unassigned_observations(limit=50)


def test_dismiss_removes_from_pending(v8):
    pending = _observe(v8, category="桌面", iso="2026-12-07T01:00:00Z")
    assert len(pending) == 1
    uid = pending[0]["observation_uid"]

    result = v8.identity.dismiss_observation(uid)
    assert result["status"] == "dismissed"
    assert v8.store.unassigned_observations(limit=50) == []

    with v8.db.connect() as conn:
        status = conn.execute(
            "SELECT identity_status FROM observations WHERE observation_uid=?", (uid,)
        ).fetchone()["identity_status"]
        event = conn.execute(
            "SELECT COUNT(*) c FROM identity_events WHERE event_type='observation_dismissed'"
        ).fetchone()["c"]
    assert status == "dismissed"
    assert event >= 1


def test_dismiss_unknown_uid_raises(v8):
    with pytest.raises(KeyError):
        v8.identity.dismiss_observation("obs-not-exist")


def test_dismiss_assigned_observation_is_rejected(v8):
    pending = _observe(v8, category="耳机盒", iso="2026-12-07T02:00:00Z")
    uid = pending[0]["observation_uid"]
    v8.identity.create_object_from_observation(uid, name="耳机盒", backfill=False)
    with pytest.raises(ValueError):
        v8.identity.dismiss_observation(uid)


def test_bulk_dismiss_non_objects(v8):
    _observe(v8, category="桌面", iso="2026-12-07T03:00:00Z")
    _observe(v8, category="背景", iso="2026-12-07T03:05:00Z")
    _observe(v8, category="耳机盒", iso="2026-12-07T03:10:00Z")
    assert len(v8.store.unassigned_observations(limit=50)) == 3

    preview = v8.identity.dismiss_non_objects(dry_run=True)
    assert preview["matched"] == 2, "只应匹配桌面/背景两条"

    result = v8.identity.dismiss_non_objects()
    assert result["dismissed"] == 2
    left = v8.store.unassigned_observations(limit=50)
    assert len(left) == 1 and left[0]["category"] == "耳机盒"

@pytest.fixture()
def same_frame_env(tmp_path):
    from findy.config import Config
    from findy.db import Database
    from findy.refactor.capture import V8CaptureEngine

    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "sf.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.retention.enabled = False
    cfg.backup.enabled = False
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    return cfg, db, V8CaptureEngine(cfg, db)


def _new_capture(db, engine) -> int:
    import io as _io

    from PIL import Image as _Image

    from findy.sources import CaptureMeta

    buf = _io.BytesIO()
    _Image.new("RGB", (160, 120), (150, 150, 150)).save(buf, format="JPEG", quality=80)
    meta = CaptureMeta(
        source="upload", source_ref="sf.jpg", camera_name="t", time_synced=True,
        time_source="host", captured_at_utc="2026-12-09T01:00:00Z",
        captured_at_local="2026-12-09 09:00:00", epoch_s=1.0,
    )
    res = engine.capture(buf.getvalue(), meta, enqueue=False, cloud_authorized=False)
    return int(res["capture"]["id"])


def test_assign_rejects_same_frame_duplicate(same_frame_env):
    """同一帧两个框不能挂同一个物品（防止移动次数/证据失真）。"""
    cfg, db, engine = same_frame_env
    cap = _new_capture(db, engine)
    from findy.refactor.store import V8Store

    store = V8Store(db)
    obj = store.create_object(display_name="纸盒", category="纸盒", user_confirmed=True)
    with db.connect() as conn:
        for uid in ("obs-a", "obs-b"):
            conn.execute(
                "INSERT INTO observations(observation_uid, capture_id, observed_at_utc, image_path,"
                " bbox_norm, category, confidence, recognition_status, identity_status, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (uid, cap, "2026-12-09T01:00:00Z", "", "0.1,0.1,0.2,0.2", "纸盒", 0.9,
                 "recognized", "unresolved", "2026-12-09T01:00:00Z"),
            )
    store.assign_observation("obs-a", obj["object_uid"])
    with pytest.raises(ValueError):
        store.assign_observation("obs-b", obj["object_uid"])


def test_cleanup_same_frame_keeps_best(same_frame_env):
    cfg, db, engine = same_frame_env
    cap = _new_capture(db, engine)
    from findy.refactor.store import V8Store

    store = V8Store(db)
    obj = store.create_object(display_name="纸盒", category="纸盒", user_confirmed=True)
    with db.connect() as conn:
        for uid, conf in (("obs-a", 0.9), ("obs-b", 0.7), ("obs-c", 0.5)):
            conn.execute(
                "INSERT INTO observations(observation_uid, capture_id, observed_at_utc, image_path,"
                " bbox_norm, category, confidence, recognition_status, identity_status,"
                " object_uid, created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (uid, cap, "2026-12-09T01:00:00Z", "", "0.1,0.1,0.2,0.2", "纸盒", conf,
                 "recognized", "linked", obj["object_uid"], "2026-12-09T01:00:00Z"),
            )

    from findy.refactor.runtime import V8Runtime

    runtime = V8Runtime(cfg, db)
    dry = runtime.identity.cleanup_same_frame_duplicates(dry_run=True)
    assert dry["groups"] == 1 and dry["unassigned"] == 2

    result = runtime.identity.cleanup_same_frame_duplicates(dry_run=False)
    assert result["unassigned"] == 2
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT observation_uid FROM observations WHERE object_uid=?", (obj["object_uid"],)
        ).fetchall()
    assert [r["observation_uid"] for r in rows] == ["obs-a"], "应保留置信度最高的框"