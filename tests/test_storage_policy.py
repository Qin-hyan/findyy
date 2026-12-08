"""存储策略单测：完整画面只留最新、首张永不删、超容量才删老截图。"""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from findy.config import Config
from findy.db import Database
from findy.refactor.capture import V8CaptureEngine
from findy.refactor.storage_policy import StoragePolicy
from findy.sources import CaptureMeta


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (150, 170, 120)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "sp.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.retention.enabled = True
    cfg.retention.keep_latest_full_frames = 1
    cfg.retention.max_total_gb = 20.0
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    return cfg, db, V8CaptureEngine(cfg, db)


def _capture(cfg, db, engine, iso: str):
    meta = CaptureMeta(
        source="upload", source_ref="t.jpg", camera_name="t", time_synced=True,
        time_source="host", captured_at_utc=iso, captured_at_local=iso, epoch_s=1.0,
    )
    result = engine.capture(_jpeg(), meta, enqueue=False, cloud_authorized=False)
    assert result["ok"] is True
    return result["capture"]


def test_keeps_only_latest_full_frame(env):
    cfg, db, engine = env
    for i in range(4):
        _capture(cfg, db, engine, f"2026-12-09T0{i}:00:00Z")
    policy = StoragePolicy(cfg, db)
    result = policy.run()
    assert result["deleted_full_frames"] == 3
    with db.connect() as conn:
        rows = conn.execute("SELECT id, file_path FROM captures ORDER BY id").fetchall()
    # 只有最新一条保留文件路径，其余记录仍在但图片被清
    assert rows[-1]["file_path"]
    assert all(not r["file_path"] for r in rows[:-1])
    assert len(rows) == 4, "数据库记录不能删"


def test_first_observation_crop_is_protected(env):
    """容量不足时：每件物品的"第一张"必须保留，中间老截图可以删。"""
    cfg, db, engine = env
    cap = _capture(cfg, db, engine, "2026-12-09T01:00:00Z")

    from pathlib import Path as _Path

    from findy.refactor.store import V8Store

    store = V8Store(db)
    created = store.create_object(display_name="耳机盒", category="耳机盒", user_confirmed=True)
    crop_dir = _Path(cfg.crops_dir)
    paths: list[_Path] = []
    with db.connect() as conn:
        for i in range(6):
            p = crop_dir / f"obs{i}.jpg"
            p.write_bytes(b"x" * (400 * 1024))
            paths.append(p)
            conn.execute(
                "INSERT INTO observations(observation_uid, capture_id, observed_at_utc, image_path,"
                " bbox_norm, category, confidence, recognition_status, identity_status,"
                " object_uid, created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"obs-{i}",
                    int(cap["id"]),
                    f"2026-12-09T0{i}:00:00Z",
                    str(p),
                    "0.2,0.2,0.6,0.6",
                    "耳机盒",
                    0.9,
                    "recognized",
                    "linked",
                    created["object_uid"],
                    f"2026-12-09T0{i}:00:00Z",
                ),
            )

    # 容量上限压到极小，逼迫策略删截图
    cfg.retention.max_total_gb = 0.001  # 约 1MB
    policy = StoragePolicy(cfg, db)
    policy.run()

    assert paths[0].is_file(), "每件物品的第一张截图必须保留"
    assert not paths[1].is_file(), "容量不足时应删掉中间的老截图"

def test_no_deletion_when_under_cap(env):
    cfg, db, engine = env
    _capture(cfg, db, engine, "2026-12-09T03:00:00Z")
    policy = StoragePolicy(cfg, db)
    result = policy.run()
    # 只有一张完整画面 → 不删
    assert result["deleted_full_frames"] == 0


def test_status_shape(env):
    cfg, db, _engine = env
    status = StoragePolicy(cfg, db).status()
    for key in ("enabled", "keep_latest_full_frames", "max_total_gb", "last_result"):
        assert key in status


def test_dry_run_does_not_delete(env):
    cfg, db, engine = env
    for i in range(3):
        _capture(cfg, db, engine, f"2026-12-09T0{i}:00:00Z")
    policy = StoragePolicy(cfg, db)
    policy.run(dry_run=True)
    with db.connect() as conn:
        paths = [r["file_path"] for r in conn.execute("SELECT file_path FROM captures").fetchall()]
    assert sum(1 for p in paths if p) == 3, "预演不能真的删"