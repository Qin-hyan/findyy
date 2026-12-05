"""数据保留与备份单测。"""
from __future__ import annotations

import io
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from findy.config import Config
from findy.db import Database
from findy.refactor.backup import BackupService
from findy.refactor.capture import V8CaptureEngine
from findy.refactor.retention import RetentionService
from findy.refactor.store import V8Store
from findy.sources import CaptureMeta


def _jpeg() -> bytes:
    img = Image.new("RGB", (160, 120), (180, 180, 180))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def _meta(iso: str) -> CaptureMeta:
    return CaptureMeta(
        source="upload", source_ref="retention.jpg", camera_name="t",
        time_synced=True, time_source="host",
        captured_at_utc=iso, captured_at_local=iso, epoch_s=1.0,
    )


@pytest.fixture()
def env(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "retention.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.retention.enabled = True
    cfg.retention.keep_days = 7
    cfg.backup.enabled = True
    cfg.backup.keep = 2
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    store = V8Store(db)
    capture = V8CaptureEngine(cfg, db)
    return cfg, db, store, capture


def _add_capture(db, capture_engine, iso: str) -> dict:
    result = capture_engine.capture(_jpeg(), _meta(iso), enqueue=False, cloud_authorized=False)
    assert result["ok"] is True
    return result["capture"]


def test_retention_keeps_recent_frames(env):
    cfg, db, store, capture = env
    old = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _add_capture(db, capture, old)

    service = RetentionService(cfg, db, store=store)
    plan = service.plan()
    assert plan["deletable"] == 1

    result = service.run(dry_run=True)
    assert result["deleted"] == 0, "dry_run 不应真的删"
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM captures").fetchone()["c"] == 1


def test_retention_deletes_expired_files_and_rows(env):
    cfg, db, store, capture = env
    old = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_cap = _add_capture(db, capture, old)
    _add_capture(db, capture, recent)

    old_path = Path(str(old_cap["file_path"]))
    assert old_path.is_file()

    service = RetentionService(cfg, db, store=store)
    result = service.run()
    assert result["deleted"] == 1
    assert result["freed_bytes"] > 0
    assert not old_path.exists()
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM captures").fetchone()["c"] == 1


def test_retention_protects_object_cover(env):
    cfg, db, store, capture = env
    old = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cap = _add_capture(db, capture, old)
    store.create_object(display_name="钥匙", category="钥匙", user_confirmed=True,
                        cover_path=str(cap["file_path"]))

    service = RetentionService(cfg, db, store=store)
    plan = service.plan()
    assert plan["deletable"] == 0, "物品封面必须保留"
    service.run()
    assert Path(str(cap["file_path"])).exists()


def test_backup_creates_file_and_prunes(env):
    cfg, db, _store, _capture = env
    service = BackupService(cfg, db)
    first = service.run()
    assert Path(first["path"]).is_file()
    assert first["size"] > 0

    # 造 3 个旧备份，验证只保留 keep=2
    for i in range(3):
        p = Path(service.backup_dir()) / f"findy-2020010{i + 1}-000000.sqlite"
        p.write_bytes(b"x")
    result = service.run()
    files = list(Path(service.backup_dir()).glob("findy-*.sqlite"))
    assert len(files) <= 2
    assert result["ok"] is True

    # 备份文件必须是可打开的 SQLite
    with sqlite3.connect(result["path"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 0


def test_backup_status_shape(env):
    cfg, db, _store, _capture = env
    status = BackupService(cfg, db).status()
    for key in ("enabled", "keep", "dir", "count", "latest"):
        assert key in status