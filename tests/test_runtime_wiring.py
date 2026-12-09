"""运行时装配测试：后台服务必须真的被启动（防止"写了 start 但没调用"）。"""
from __future__ import annotations

import pytest

from findy.config import Config
from findy.db import Database
from findy.refactor.runtime import V8Runtime


@pytest.fixture()
def runtime(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "r.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    return V8Runtime(cfg, db)


def test_start_worker_starts_background_services(runtime, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(
        "findy.refactor.runtime.LanAnnouncer.start", lambda self: started.append("announcer")
    )
    monkeypatch.setattr(
        "findy.refactor.storage_policy.StoragePolicy.start",
        lambda self, interval_s=0.0: started.append("retention"),
    )
    monkeypatch.setattr(
        "findy.refactor.backup.BackupService.start",
        lambda self, interval_s=0.0: started.append("backup"),
    )
    try:
        runtime.start_worker()
    finally:
        runtime.stop()

    assert "announcer" in started, "局域网广播必须启动，否则桌面端找不到树莓派"
    assert "retention" in started, "保留策略必须启动，否则磁盘会被写满"
    assert "backup" in started, "备份必须启动，否则掉电会丢记忆"


def test_stop_stops_background_services(runtime, monkeypatch):
    stopped: list[str] = []
    monkeypatch.setattr("findy.refactor.runtime.LanAnnouncer.start", lambda self: None)
    monkeypatch.setattr(
        "findy.refactor.runtime.LanAnnouncer.stop", lambda self: stopped.append("announcer")
    )
    monkeypatch.setattr(
        "findy.refactor.storage_policy.StoragePolicy.start", lambda self, interval_s=0.0: None
    )
    monkeypatch.setattr(
        "findy.refactor.storage_policy.StoragePolicy.stop", lambda self: stopped.append("retention")
    )
    monkeypatch.setattr(
        "findy.refactor.backup.BackupService.start", lambda self, interval_s=0.0: None
    )
    monkeypatch.setattr(
        "findy.refactor.backup.BackupService.stop", lambda self: stopped.append("backup")
    )
    runtime.start_worker()
    runtime.stop()
    assert {"announcer", "retention", "backup"} <= set(stopped)
