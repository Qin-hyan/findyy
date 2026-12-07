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