"""离线补识别（retry）单测：不联网、不真调云端。"""
from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest
from PIL import Image

from findy.config import Config
from findy.db import Database
from findy.refactor.capture import V8CaptureEngine
from findy.refactor.retry import RetryService, network_available
from findy.sources import CaptureMeta


class FakeVision:
    def __init__(self, *, ok: bool = True):
        self.calls: list[tuple[int, bool]] = []
        self.ok = ok

    def process_capture(self, capture_id: int, *, job_id=None, bypass_gate: bool = False):
        self.calls.append((int(capture_id), bypass_gate))
        return {"ok": self.ok, "capture_id": int(capture_id)}


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), (170, 170, 170)).save(buf, format="JPEG", quality=80)
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "r.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.vision.retry_enabled = True
    cfg.vision.retry_max_per_run = 2
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    capture = V8CaptureEngine(cfg, db)
    return cfg, db, capture


def _make_capture(db, capture_engine, status: str) -> int:
    meta = CaptureMeta(
        source="upload", source_ref="r.jpg", camera_name="t", time_synced=True,
        time_source="host", captured_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        captured_at_local="2026-12-07 10:00:00", epoch_s=1.0,
    )
    res = capture_engine.capture(_jpeg(), meta, enqueue=False, cloud_authorized=False)
    cid = int(res["capture"]["id"])
    with db.connect() as conn:
        conn.execute("UPDATE captures SET processing_status=? WHERE id=?", (status, cid))
    return cid


def test_due_captures_picks_failed_and_queued(env):
    cfg, db, capture = env
    failed = _make_capture(db, capture, "failed")
    queued = _make_capture(db, capture, "v2_queued")
    done = _make_capture(db, capture, "done")

    service = RetryService(cfg, db, FakeVision())
    due = service.due_captures(10)
    assert failed in due and queued in due
    assert done not in due


def test_run_skips_when_offline(env, monkeypatch):
    cfg, db, capture = env
    _make_capture(db, capture, "failed")
    monkeypatch.setattr("findy.refactor.retry.network_available", lambda timeout_s=2.0: False)
    vision = FakeVision()
    service = RetryService(cfg, db, vision)
    result = service.run(force=False)
    assert result.get("skipped") == "network_unavailable"
    assert vision.calls == [], "断网时不应调用云端"


def test_run_processes_with_bypass_gate(env, monkeypatch):
    cfg, db, capture = env
    first = _make_capture(db, capture, "failed")
    second = _make_capture(db, capture, "v2_queued")
    monkeypatch.setattr("findy.refactor.retry.network_available", lambda timeout_s=2.0: True)
    vision = FakeVision()
    service = RetryService(cfg, db, vision)
    result = service.run()
    assert result["processed"] == 2
    assert {cid for cid, _ in vision.calls} == {first, second}
    assert all(bypass for _cid, bypass in vision.calls), "补历史必须绕过实时限流闸门"


def test_run_respects_max_per_run(env, monkeypatch):
    cfg, db, capture = env
    for _ in range(5):
        _make_capture(db, capture, "failed")
    monkeypatch.setattr("findy.refactor.retry.network_available", lambda timeout_s=2.0: True)
    vision = FakeVision()
    service = RetryService(cfg, db, vision)
    service.run(max_n=2)
    assert len(vision.calls) == 2


def test_status_shape(env):
    cfg, db, _capture = env
    status = RetryService(cfg, db, FakeVision()).status()
    for key in ("enabled", "running", "due", "max_per_run", "attempts", "successes"):
        assert key in status


def test_network_available_returns_bool():
    assert isinstance(network_available(timeout_s=1.0), bool)


def test_retry_skips_captures_without_image(env, monkeypatch):
    """图片被清理的帧不应进入补识别队列，并自动标记 skipped。"""
    cfg, db, capture = env
    cid = _make_capture(db, capture, "failed")
    with db.connect() as conn:
        conn.execute("UPDATE captures SET file_path='' WHERE id=?", (cid,))

    monkeypatch.setattr("findy.refactor.retry.network_available", lambda timeout_s=2.0: True)
    vision = FakeVision()
    service = RetryService(cfg, db, vision)
    result = service.run()
    assert vision.calls == [], "没有图片的帧不应触发识别"
    assert result["due"] in (0, 1)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT processing_status, skip_reason FROM captures WHERE id=?", (cid,)
        ).fetchone()
    assert row["processing_status"] == "skipped"
    assert row["skip_reason"] == "image_cleaned"
