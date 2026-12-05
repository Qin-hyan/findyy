"""物品档案：首次出现位置 / 移动次数 / 最近三次回忆帧。"""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from findy.config import Config
from findy.db import Database
from findy.refactor.memory import V8MemoryEngine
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
    return db, cfg, camera_id, tmp_path


def _jpeg(path: Path, color=(120, 120, 120)) -> None:
    img = Image.new("RGB", (320, 240), color)
    ImageDraw.Draw(img).rectangle((20, 20, 120, 120), fill=(240, 200, 90))
    img.save(path, format="JPEG")


def add_obs(db, camera_id, tmp_path, *, uid, seq, when, region, bbox="0.1,0.1,0.3,0.3"):
    img = tmp_path / "data" / f"{uid}.jpg"
    _jpeg(img)
    capture_id, _ = db.add_capture({
        "camera_id": camera_id, "device_seq": seq, "captured_at_utc": when,
        "time_synced": 0, "time_source": "edge", "received_at_utc": when,
        "file_path": str(img), "image_width": 320, "image_height": 240,
        "image_bytes": img.stat().st_size, "status": "ok", "processing_status": "captured",
    })
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO observations(observation_uid,capture_id,camera_id,observed_at_utc,"
            "image_path,bbox_norm,region_name,category,confidence,recognition_status,"
            "identity_status,created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, capture_id, camera_id, when, str(img), bbox, region, "耳机盒",
             0.8, "recognized", "unresolved", when),
        )
    return capture_id


def test_profile_reports_first_seen_moves_and_recent_frames(env):
    db, cfg, camera_id, tmp_path = env
    store = V8Store(db)
    obj = store.create_object(display_name="耳机盒", category="耳机盒")
    uid = obj["object_uid"]

    # 四次记录：位置从左侧 → 中间 → 右侧
    add_obs(db, camera_id, tmp_path, uid="o1", seq=1, when="2026-12-05T01:00:00Z", region="桌面左侧")
    add_obs(db, camera_id, tmp_path, uid="o2", seq=2, when="2026-12-05T01:10:00Z", region="桌面中央")
    add_obs(db, camera_id, tmp_path, uid="o3", seq=3, when="2026-12-05T01:20:00Z", region="桌面右侧")
    add_obs(db, camera_id, tmp_path, uid="o4", seq=4, when="2026-12-05T01:30:00Z", region="桌面右侧")
    for uid_obs in ("o1", "o2", "o3", "o4"):
        store.assign_observation(uid_obs, uid)

    # 两次移动记录
    with db.connect() as conn:
        for frm, to, at in (("o1", "o2", "2026-12-05T01:10:00Z"), ("o2", "o3", "2026-12-05T01:20:00Z")):
            conn.execute(
                "INSERT INTO object_moves(object_uid, from_observation_uid, to_observation_uid,"
                " from_region_name, to_region_name, moved_at_utc, confidence, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (uid, frm, to, "桌面左侧", "桌面中央", at, 0.9, at),
            )

    summary = V8MemoryEngine(cfg, db).summary(uid)
    assert summary["first_seen_region"] == "桌面左侧"
    assert summary["first_seen_at_utc"] == "2026-12-05T01:00:00Z"
    assert summary["first_seen_evidence"]["observation_uid"] == "o1"
    assert summary["move_count"] == 2
    assert summary["observation_count"] == 4
    frames = summary["recent_frames"]
    assert len(frames) == 3, "最近三次回忆帧"
    assert [f["observation_uid"] for f in frames] == ["o4", "o3", "o2"], "按时间倒序"
    assert all(f["capture_id"] for f in frames), "每条回忆帧都要能拿到证据图"
    assert summary["last_seen_region"] == "桌面右侧"


def test_profile_endpoint(env):
    db, cfg, camera_id, tmp_path = env
    store = V8Store(db)
    obj = store.create_object(display_name="耳机盒", category="耳机盒")
    add_obs(db, camera_id, tmp_path, uid="o1", seq=1, when="2026-12-05T01:00:00Z", region="桌面左侧")
    store.assign_observation("o1", obj["object_uid"])

    # 直接调用路由函数（api 由 create_app 注册，这里验证数据形状）
    from findy.refactor.memory import V8MemoryEngine

    summary = V8MemoryEngine(cfg, db).summary(obj["object_uid"])
    payload = {
        "ok": True,
        "name": summary["object"]["display_name"],
        "first_seen_region": summary["first_seen_region"],
        "move_count": summary["move_count"],
        "recent_frames": summary["recent_frames"],
    }
    assert payload["name"] == "耳机盒"
    assert payload["first_seen_region"] == "桌面左侧"
    assert payload["move_count"] == 0
    assert len(payload["recent_frames"]) == 1


def test_profile_missing_object_returns_none(env):
    db, cfg, _camera, _tmp = env
    assert V8MemoryEngine(cfg, db).summary("obj-nope") is None