"""体检（diagnostics）单测：用合成数据验证判定逻辑。"""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from findy.config import Config
from findy.db import Database
from findy.refactor.capture import V8CaptureEngine
from findy.refactor.diagnostics import build_diagnostics
from findy.sources import CaptureMeta


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), (170, 170, 170)).save(buf, format="JPEG", quality=80)
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "diag.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    return cfg, db


def _capture(cfg, db, when: datetime) -> int:
    engine = V8CaptureEngine(cfg, db)
    meta = CaptureMeta(
        source="upload", source_ref="d.jpg", camera_name="t", time_synced=True,
        time_source="host",
        captured_at_utc=when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        captured_at_local=when.strftime("%Y-%m-%d %H:%M:%S"), epoch_s=when.timestamp(),
    )
    res = engine.capture(_jpeg(), meta, enqueue=False, cloud_authorized=False)
    return int(res["capture"]["id"])


def test_empty_database_is_fail(env):
    cfg, db = env
    report = build_diagnostics(cfg, db)
    assert report["verdict"] == "fail"
    assert any("没有任何抓拍" in p for p in report["problems"])


def test_healthy_continuous_capture_is_ok(env):
    cfg, db = env
    now = datetime.now(timezone.utc)
    for minutes_ago in range(120, 0, -2):  # 最近两小时每 2 分钟一帧
        _capture(cfg, db, now - timedelta(minutes=minutes_ago))
    report = build_diagnostics(cfg, db, now=now)
    assert report["captures"]["last_24h"] >= 50
    assert report["captures"]["max_gap_minutes_24h"] is not None
    assert report["verdict"] in ("ok", "warn")
    assert report["problems"] == []


def test_long_gap_is_warned(env):
    cfg, db = env
    now = datetime.now(timezone.utc)
    _capture(cfg, db, now - timedelta(hours=5))
    _capture(cfg, db, now - timedelta(minutes=2))  # 中间空了近 5 小时
    report = build_diagnostics(cfg, db, now=now)
    assert report["captures"]["max_gap_minutes_24h"] > 60
    assert any("空档" in w for w in report["warnings"])


def test_report_shape_contains_key_sections(env):
    cfg, db = env
    now = datetime.now(timezone.utc)
    _capture(cfg, db, now - timedelta(minutes=1))
    report = build_diagnostics(cfg, db, now=now)
    for key in ("verdict", "problems", "warnings", "captures", "memory", "pipeline", "machine"):
        assert key in report
    for key in ("total", "last_1h", "last_24h", "hourly_last_24h"):
        assert key in report["captures"]
    for key in ("disk", "temperature_c", "backup_latest"):
        assert key in report["machine"]