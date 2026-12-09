"""本地备份：SQLite 在线备份 + 用户内容；恢复前安全备份；不包含原始抓拍大图。"""

from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from findy.backup import BackupError, BackupManager
from findy.sources import CaptureMeta
from findy.user_logs import UserLogStore


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (90, 120, 160)).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _frame() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (120, 120, 124)).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _meta() -> CaptureMeta:
    return CaptureMeta(
        source="upload",
        source_ref="backup-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc="2026-10-28T02:00:00Z",
        captured_at_local="2026-10-28 10:00:00",
        epoch_s=1793152800.0,
    )


def test_create_verify_and_list_backup(config, db, pipeline):
    pipeline.cfg.quality.enabled = False
    pipeline.cfg.memory.record_observations = False
    result = pipeline.observe(_frame(), _meta())
    object_id = int(result.detections[0]["track_id"])
    logs = UserLogStore(db, config.data_dir, config)
    log = logs.create(object_id=object_id, body="备份里的日志", image=_jpeg())
    image_path = logs.image_file(int(log["id"]))
    assert image_path is not None

    manager = BackupManager(config.db_path, config.data_dir, Path(config.data_dir) / "backups")
    created = manager.create(label="test")
    backup_path = Path(created["path"])
    assert backup_path.exists()
    assert (backup_path / "findy.sqlite").exists()
    assert (backup_path / "user_logs").exists()
    assert created["manifest"]["included_dirs"]["user_logs"] >= 1  # 日志图片文件

    verified = manager.verify(backup_path)
    assert verified["ok"] is True
    assert verified["counts"]["tracks"] >= 1
    assert verified["counts"]["user_logs"] == 1

    listed = manager.list()
    assert [x["path"] for x in listed] == [str(backup_path)]


def test_verify_rejects_tampered_or_foreign_backup(config, db, tmp_path):
    db.init_schema()
    manager = BackupManager(config.db_path, config.data_dir, tmp_path / "backups")
    created = manager.create()
    backup_path = Path(created["path"])
    # 篡改数据库
    with sqlite3.connect(str(backup_path / "findy.sqlite")) as conn:
        conn.execute("CREATE TABLE tampered(x)")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    with pytest.raises(BackupError):
        manager.verify(backup_path)
    # 非本模块目录
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    with pytest.raises(BackupError):
        manager.verify(foreign)


def test_restore_creates_safety_backup_and_restores_logs(config, db, pipeline, tmp_path):
    pipeline.cfg.quality.enabled = False
    pipeline.cfg.memory.record_observations = False
    result = pipeline.observe(_frame(), _meta())
    object_id = int(result.detections[0]["track_id"])
    logs = UserLogStore(db, config.data_dir, config)
    log = logs.create(object_id=object_id, body="恢复测试日志", image=_jpeg())
    image_path = logs.image_file(int(log["id"]))
    assert image_path is not None

    # 在临时“运行中”目录创建独立 live DB + data，避免覆盖测试 fixture
    live = tmp_path / "live"
    live.mkdir()
    live_db = live / "findy.sqlite"
    live_data = live / "data"
    live_data.mkdir()
    import shutil

    shutil.copy2(config.db_path, live_db)
    shutil.copytree(Path(config.data_dir) / "user_logs", live_data / "user_logs")

    manager = BackupManager(live_db, live_data, live / "backups")
    backup = manager.create(label="before_delete")
    # 模拟误删：删日志行和图片
    with sqlite3.connect(str(live_db)) as conn:
        conn.execute("DELETE FROM user_logs")
    for p in (live_data / "user_logs").rglob("*"):
        if p.is_file():
            p.unlink()
    restored = manager.restore(backup["path"], confirm=True)
    assert restored["ok"] is True
    assert Path(restored["safety_backup"]).exists()
    with sqlite3.connect(str(live_db)) as conn:
        count = conn.execute("SELECT COUNT(*) FROM user_logs").fetchone()[0]
    assert count == 1
    restored_files = [p for p in (live_data / "user_logs").rglob("*") if p.is_file()]
    assert restored_files
    with pytest.raises(BackupError):
        manager.restore(backup["path"], confirm=False)


def test_prune_keeps_latest_n(config, db, tmp_path):
    db.init_schema()
    manager = BackupManager(config.db_path, config.data_dir, tmp_path / "backups", keep=2)
    paths = [manager.create(label=f"b{i}")["path"] for i in range(3)]
    remaining = {x["path"] for x in manager.list()}
    assert len(remaining) == 2
    assert paths[0] not in remaining
    assert paths[-1] in remaining


def test_backup_api_create_and_list(api_client):
    created = api_client.post("/api/backup")
    assert created.status_code == 200, created.text
    body = created.json()["backup"]
    backup_path = Path(body["path"])
    assert backup_path.exists()
    assert (backup_path / "manifest.json").exists()

    listed = api_client.get("/api/backup/list")
    assert listed.status_code == 200
    items = listed.json()["backups"]
    assert any(x["path"] == str(backup_path) for x in items)
    assert listed.json()["keep"] == 5

    manager = BackupManager(
        api_client.app.state.cfg.db_path,
        api_client.app.state.cfg.data_dir,
        backup_path.parent,
    )
    assert manager.verify(backup_path)["ok"] is True
