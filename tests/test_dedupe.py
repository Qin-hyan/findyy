"""物品级去重（同一件被起了不同名字）单测。"""
from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw

from findy.config import Config
from findy.db import Database
from findy.refactor.runtime import V8Runtime
from findy.sources import CaptureMeta


def _jpeg() -> bytes:
    img = Image.new("RGB", (320, 240), (150, 170, 120))
    ImageDraw.Draw(img).rectangle((80, 60, 240, 200), fill=(120, 200, 90))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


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
    # 去重测试要自己控制归属，关掉自动关联/自动建物品
    cfg.vision.v2_auto_link_existing = False
    cfg.vision.v2_auto_create_enabled = False
    cfg.retention.enabled = False
    cfg.backup.enabled = False
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    return V8Runtime(cfg, db)


def _make_object(v8, *, name: str, category: str, iso: str, embedding: list[float]):
    def vision(*_a, **_k):
        return {
            "ok": True, "schema_valid": True, "provider": "fake", "model_id": "m",
            "prompt_version": "v2", "latency_ms": 1,
            "background": {"description": "灰", "color": "灰", "material": "木"},
            "detections": [{
                "category": category, "description": category,
                "bbox": [0.2, 0.2, 0.6, 0.6], "confidence": 0.9,
                "identification_status": "identified", "uncertainty_reason": "",
            }],
            "uncertainty": "low", "evidence_level": "direct_visual", "error": None,
        }

    v8.vision.vision_callable = vision
    meta = CaptureMeta(
        source="upload", source_ref="t.jpg", camera_name="t", time_synced=True,
        time_source="host", captured_at_utc=iso, captured_at_local=iso, epoch_s=1.0,
    )
    result = v8.capture.capture(_jpeg(), meta, enqueue=False, cloud_authorized=True)
    processed = v8.vision.process_capture(result["capture_id"])
    assert processed.get("ok") is True, processed
    observation_uid = processed["observations"][0]["observation_uid"]
    claimed = v8.identity.create_object_from_observation(
        observation_uid, name=name, backfill=False
    )
    # 手动写入外观指纹（模拟真实嵌入）
    v8.store.save_embedding(observation_uid, embedding, model_id="test")
    return claimed["object_uid"]


def test_duplicate_objects_detected(v8):
    vec = [1.0, 0.0, 0.0] + [0.0] * 997
    a = _make_object(v8, name="林里小鸭", category="林里小鸭", iso="2026-12-07T01:00:00Z", embedding=vec)
    b = _make_object(v8, name="绿色毛绒玩具", category="绿色毛绒玩具", iso="2026-12-07T01:10:00Z", embedding=vec)

    pairs = v8.identity.find_duplicate_objects(min_score=0.5)
    assert pairs, "同款不同名应被识别为重复候选"
    uids = {pairs[0]["source"]["object_uid"], pairs[0]["target"]["object_uid"]}
    assert uids == {a, b}


def test_dedupe_dry_run_then_merge(v8):
    vec = [1.0, 0.0, 0.0] + [0.0] * 997
    _make_object(v8, name="林里小鸭", category="林里小鸭", iso="2026-12-07T02:00:00Z", embedding=vec)
    _make_object(v8, name="绿色毛绒玩具", category="绿色毛绒玩具", iso="2026-12-07T02:10:00Z", embedding=vec)

    preview = v8.identity.dedupe_objects(min_score=0.5, dry_run=True)
    assert preview["candidates"] >= 1
    assert preview["merged"] == 0
    assert len(v8.store.list_objects(status="ACTIVE", limit=10)) == 2

    result = v8.identity.dedupe_objects(min_score=0.5, dry_run=False)
    assert result["merged"] >= 1
    assert len(v8.store.list_objects(status="ACTIVE", limit=10)) == 1


def test_dedupe_keeps_unrelated_objects(v8):
    a_vec = [1.0, 0.0, 0.0] + [0.0] * 997
    b_vec = [0.0, 1.0, 0.0] + [0.0] * 997
    _make_object(v8, name="键盘", category="键盘", iso="2026-12-07T03:00:00Z", embedding=a_vec)
    _make_object(v8, name="水杯", category="水杯", iso="2026-12-07T03:10:00Z", embedding=b_vec)

    pairs = v8.identity.find_duplicate_objects(min_score=0.5)
    assert pairs == [], "外观与名字都不同，不应误判"
    result = v8.identity.dedupe_objects(min_score=0.5, dry_run=False)
    assert result["merged"] == 0
    assert len(v8.store.list_objects(status="ACTIVE", limit=10)) == 2