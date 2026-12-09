"""按"用户自起名"查询物品（v8 objects 路径）。

背景：词表（config/objects.yaml）不可能覆盖用户给物品起的每个名字。
本组用例保证：即使名字不在词表里，只要物品已登记，就能用中文问出来并带回证据图。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from findy.classes import load_catalog
from findy.config import Config
from findy.db import Database
from findy.query import answer, parse_query
from findy.refactor.store import V8Store
from findy.zones import load_regions

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture()
def env(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "findy.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    db = Database(str(cfg.db_path))
    db.init_schema()
    camera_id = db.ensure_camera("c", "edge", "replay", 1920, 1080, cfg.app.tz)
    catalog = load_catalog(REPO / "config" / "objects.yaml")
    regions = load_regions(REPO / "config" / "zones.yaml")
    return db, cfg, catalog, regions, camera_id, tmp_path


def _seed_object(db, cfg, camera_id, tmp_path, *, name="耳机盒", category="耳机盒"):
    img = tmp_path / "data" / "after.jpg"
    Image.new("RGB", (320, 180), (120, 120, 120)).save(img)
    capture_id, _ = db.add_capture({
        "camera_id": camera_id, "device_seq": 101,
        "captured_at_utc": "2026-12-05T00:00:00Z", "time_synced": 0,
        "time_source": "edge", "received_at_utc": "2026-12-05T00:00:00Z",
        "file_path": str(img), "image_width": 320, "image_height": 180,
        "image_bytes": img.stat().st_size, "status": "ok", "processing_status": "captured",
    })
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO observations(observation_uid,capture_id,camera_id,observed_at_utc,"
            "image_path,bbox_norm,category,confidence,recognition_status,identity_status,"
            "created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("obs-t1", capture_id, camera_id, "2026-12-05T00:00:00Z", str(img),
             "0.2,0.2,0.6,0.6", category, 0.82, "recognized", "unresolved",
             "2026-12-05T00:00:00Z"),
        )
    store = V8Store(db)
    obj = store.create_object(display_name=name, category=category)
    store.assign_observation("obs-t1", obj["object_uid"])
    return obj, capture_id


def test_unknown_name_falls_back_to_registered_object(env):
    """词表里没有的名字（电饭煲）也要能查到——靠 answer() 的自由名兜底。"""
    db, cfg, catalog, regions, camera_id, tmp_path = env
    _seed_object(db, cfg, camera_id, tmp_path, name="电饭煲", category="电饭煲")
    plan = parse_query("我的电饭煲在哪", catalog, regions)
    assert plan.class_zh is None, "词表确实没有这个类别（前置条件）"
    payload = answer(db, cfg, catalog, regions, "我的电饭煲在哪")
    assert payload["results"], "即使词表未收录，也应能按已登记名称查到"
    assert payload["results"][0]["label"] == "电饭煲"


def test_parse_matches_catalog_when_possible(env):
    _, _, catalog, regions, _, _ = env
    plan = parse_query("我的耳机盒在哪", catalog, regions)
    assert plan.intent == "last_seen"
    assert plan.class_zh, "词表命中时应解析出类别"


def test_query_finds_object_by_custom_name(env):
    db, cfg, catalog, regions, camera_id, tmp_path = env
    _seed_object(db, cfg, camera_id, tmp_path)
    payload = answer(db, cfg, catalog, regions, "我的耳机盒在哪")
    assert payload["intent"] == "last_seen"
    assert payload["status"] in ("found", "ambiguous")
    assert payload["results"], "应能按物品名称查到"
    top = payload["results"][0]
    assert top["label"] == "耳机盒"
    assert top["evidence_image_url"], "必须带证据图"
    assert "耳机盒" in payload["answer"]


def test_query_returns_not_found_for_unknown_object(env):
    db, cfg, catalog, regions, _, _ = env
    payload = answer(db, cfg, catalog, regions, "我的电饭煲在哪")
    assert payload["results"] == []
    assert payload["status"] in ("not_found", "help")


def test_query_prefers_latest_observation(env):
    db, cfg, catalog, regions, camera_id, tmp_path = env
    obj, first_capture = _seed_object(db, cfg, camera_id, tmp_path)
    # 再插一条更新的观测（同物体）
    img2 = tmp_path / "data" / "after2.jpg"
    Image.new("RGB", (320, 180), (130, 130, 130)).save(img2)
    cap2, _ = db.add_capture({
        "camera_id": camera_id, "device_seq": 102,
        "captured_at_utc": "2026-12-05T01:00:00Z", "time_synced": 0,
        "time_source": "edge", "received_at_utc": "2026-12-05T01:00:00Z",
        "file_path": str(img2), "image_width": 320, "image_height": 180,
        "image_bytes": img2.stat().st_size, "status": "ok", "processing_status": "captured",
    })
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO observations(observation_uid,capture_id,camera_id,observed_at_utc,"
            "image_path,bbox_norm,category,confidence,recognition_status,identity_status,"
            "created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("obs-t2", cap2, camera_id, "2026-12-05T01:00:00Z", str(img2),
             "0.3,0.3,0.7,0.7", "耳机盒", 0.9, "recognized", "unresolved",
             "2026-12-05T01:00:00Z"),
        )
        conn.execute("UPDATE observations SET object_uid=? WHERE observation_uid='obs-t2'",
                     (obj["object_uid"],))
    payload = answer(db, cfg, catalog, regions, "我的耳机盒在哪")
    top = payload["results"][0]
    assert top["capture_id"] == cap2, "应返回最新一次观测的证据"
    assert top["sightings"] >= 2