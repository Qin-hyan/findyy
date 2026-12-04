"""秩序卡：快照 → 对照 → 差异判定。"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from findy.config import Config
from findy.db import Database
from findy.refactor.order_card import OrderCardService
from findy.refactor.store import V8Store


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
    return db, camera_id, tmp_path


def add_observation(db, camera_id, tmp_path, *, uid, name, bbox, region, seq, when):
    img = tmp_path / "data" / f"{uid}.jpg"
    Image.new("RGB", (320, 180), (120, 120, 120)).save(img)
    capture_id, _ = db.add_capture({
        "camera_id": camera_id, "device_seq": seq, "captured_at_utc": when,
        "time_synced": 0, "time_source": "edge", "received_at_utc": when,
        "file_path": str(img), "image_width": 320, "image_height": 180,
        "image_bytes": img.stat().st_size, "status": "ok", "processing_status": "captured",
    })
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO observations(observation_uid,capture_id,camera_id,observed_at_utc,"
            "image_path,bbox_norm,region_name,category,confidence,recognition_status,"
            "identity_status,created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, capture_id, camera_id, when, str(img), bbox, region, name,
             0.85, "recognized", "unresolved", when),
        )
    return capture_id


def attach(db, store, object_uid, observation_uid):
    store.assign_observation(observation_uid, object_uid)


def test_snapshot_records_all_objects(env):
    db, camera_id, tmp_path = env
    store = V8Store(db)
    add_observation(db, camera_id, tmp_path, uid="o1", name="耳机盒", bbox="0.1,0.1,0.2,0.2",
                    region="左侧", seq=1, when="2026-12-05T00:00:00Z")
    add_observation(db, camera_id, tmp_path, uid="o2", name="水杯", bbox="0.6,0.6,0.7,0.7",
                    region="右侧", seq=2, when="2026-12-05T00:00:01Z")
    obj1 = store.create_object(display_name="耳机盒", category="耳机盒")
    obj2 = store.create_object(display_name="水杯", category="杯子")
    attach(db, store, obj1["object_uid"], "o1")
    attach(db, store, obj2["object_uid"], "o2")

    service = OrderCardService(db)
    card = service.snapshot(name="整理后")
    assert card["name"] == "整理后"
    assert card["item_count"] == 2
    assert {i["display_name"] for i in card["items"]} == {"耳机盒", "水杯"}


def test_diff_detects_moved_object(env):
    db, camera_id, tmp_path = env
    store = V8Store(db)
    add_observation(db, camera_id, tmp_path, uid="o1", name="耳机盒", bbox="0.1,0.1,0.2,0.2",
                    region="左侧", seq=1, when="2026-12-05T00:00:00Z")
    obj1 = store.create_object(display_name="耳机盒", category="耳机盒")
    attach(db, store, obj1["object_uid"], "o1")
    service = OrderCardService(db)
    card = service.snapshot(name="基线")

    # 物品挪到右侧（新观测，同一 object）
    add_observation(db, camera_id, tmp_path, uid="o1b", name="耳机盒", bbox="0.7,0.1,0.8,0.2",
                    region="右侧", seq=2, when="2026-12-05T00:05:00Z")
    attach(db, store, obj1["object_uid"], "o1b")

    diff = service.diff(card["card_uid"])
    assert diff.is_orderly is False
    assert len(diff.moved) == 1
    assert diff.moved[0]["actual_region"] == "右侧"
    assert diff.moved[0]["center_shift"] > 0.08


def test_diff_detects_missing_object(env):
    db, camera_id, tmp_path = env
    store = V8Store(db)
    add_observation(db, camera_id, tmp_path, uid="o1", name="耳机盒", bbox="0.1,0.1,0.2,0.2",
                    region="左侧", seq=1, when="2026-12-05T00:00:00Z")
    obj1 = store.create_object(display_name="耳机盒", category="耳机盒")
    attach(db, store, obj1["object_uid"], "o1")
    service = OrderCardService(db)
    card = service.snapshot(name="基线")

    # 把对象状态改为非 ACTIVE（模拟"已离开"）
    with db.connect() as conn:
        conn.execute("UPDATE objects SET status='GONE' WHERE object_uid=?", (obj1["object_uid"],))

    diff = service.diff(card["card_uid"])
    assert len(diff.missing) == 1
    assert diff.missing[0]["name"] == "耳机盒"


def test_diff_detects_extra_object(env):
    db, camera_id, tmp_path = env
    store = V8Store(db)
    add_observation(db, camera_id, tmp_path, uid="o1", name="耳机盒", bbox="0.1,0.1,0.2,0.2",
                    region="左侧", seq=1, when="2026-12-05T00:00:00Z")
    obj1 = store.create_object(display_name="耳机盒", category="耳机盒")
    attach(db, store, obj1["object_uid"], "o1")
    service = OrderCardService(db)
    card = service.snapshot(name="基线")

    # 卡建好之后又登记了一件新物品
    add_observation(db, camera_id, tmp_path, uid="o2", name="充电器", bbox="0.5,0.5,0.6,0.6",
                    region="中间", seq=2, when="2026-12-05T00:03:00Z")
    obj2 = store.create_object(display_name="充电器", category="充电器")
    attach(db, store, obj2["object_uid"], "o2")

    diff = service.diff(card["card_uid"])
    assert len(diff.extra) == 1
    assert diff.extra[0]["name"] == "充电器"
    assert diff.is_orderly is False


def test_diff_is_orderly_when_nothing_moved(env):
    db, camera_id, tmp_path = env
    store = V8Store(db)
    add_observation(db, camera_id, tmp_path, uid="o1", name="耳机盒", bbox="0.1,0.1,0.2,0.2",
                    region="左侧", seq=1, when="2026-12-05T00:00:00Z")
    obj1 = store.create_object(display_name="耳机盒", category="耳机盒")
    attach(db, store, obj1["object_uid"], "o1")
    service = OrderCardService(db)
    card = service.snapshot(name="基线")
    diff = service.diff(card["card_uid"])
    assert diff.is_orderly is True
    assert diff.ok_count == 1
    assert "一切都在原位" in diff.to_dict()["summary"]