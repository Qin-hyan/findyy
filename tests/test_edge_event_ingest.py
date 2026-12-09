"""事件落库接线测试：事件 → captures + observations（临时库，无网络）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from findy.db import Database
from findy.edge.event_ingest import EventIngestor
from findy.edge.events import EventStore


class _VisionCfg:
    v2_unknown_confidence = 0.55


class _Cfg:
    """够 V8ObservationEngine 用的最小配置。"""

    def __init__(self, tmp_path: Path) -> None:
        self.vision = _VisionCfg()
        self.crops_dir = str(tmp_path / "crops")

    @property
    def app(self):  # pragma: no cover - 仅部分路径用到
        class _App:
            tz = "Asia/Shanghai"
        return _App()


@pytest.fixture()
def env(tmp_path):
    db = Database(str(tmp_path / "ingest.sqlite"))
    db.init_schema()
    camera_id = db.ensure_camera("edge-cam", "edge", "mock", 320, 180, "Asia/Shanghai")
    cfg = _Cfg(tmp_path)
    store = EventStore(db)
    store.ensure_schema()
    # 两张关键帧
    folder = tmp_path / "data" / "events" / "evt-1"
    folder.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 180), (120, 120, 120)).save(folder / "before.jpg", format="JPEG")
    after = Image.new("RGB", (320, 180), (120, 120, 120))
    for x in range(60, 120):
        for y in range(40, 100):
            after.putpixel((x, y), (240, 240, 240))
    after.save(folder / "after.jpg", format="JPEG")
    event = {
        "event_uid": "evt-1",
        "camera_id": camera_id,
        "started_at_utc": "2026-12-05T00:00:00Z",
        "confirmed_at_utc": "2026-12-05T00:00:02Z",
        "state": "confirmed",
        "privacy_status": "passed",
        "upload_authorized": 1,
        "before_path": "data/events/evt-1/before.jpg",
        "after_path": "data/events/evt-1/after.jpg",
        "event_type": "object_change",
        "dedupe_key": "d1",
        "created_at_utc": "2026-12-05T00:00:00Z",
        "updated_at_utc": "2026-12-05T00:00:02Z",
    }
    return db, cfg, store, event, tmp_path


VISION_OK = {
    "ok": True,
    "schema_valid": True,
    "provider": "fake",
    "model_id": "fake-vl",
    "detections": [
        {
            "category": "耳机盒",
            "description": "白色方形耳机盒",
            "bbox": [0.18, 0.22, 0.4, 0.58],
            "confidence": 0.82,
            "identification_status": "recognized",
            "appearance_features": {"shape": "方形", "color": "白色"},
        }
    ],
    "same_object": True,
    "position_changed": True,
}


def test_ingest_creates_capture_and_observation(env, tmp_path):
    db, cfg, store, event, _ = env
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path)
    report = ingestor.ingest(event, VISION_OK)
    assert report.ok, report.error
    assert report.after_capture_id
    assert report.observation_count == 1
    with db.connect() as conn:
        obs = conn.execute("SELECT * FROM observations").fetchall()
        cap = conn.execute("SELECT * FROM captures WHERE id=?", (report.after_capture_id,)).fetchone()
    assert len(obs) == 1
    assert obs[0]["category"] == "耳机盒"
    assert obs[0]["identity_status"] == "unresolved"
    assert cap["source_kind"] == "edge"


def test_ingest_is_idempotent(env, tmp_path):
    db, cfg, store, event, _ = env
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path)
    r1 = ingestor.ingest(event, VISION_OK)
    r2 = ingestor.ingest(event, VISION_OK)
    assert r1.after_capture_id == r2.after_capture_id
    assert r2.capture_created is False, "第二次不应新建 capture"
    with db.connect() as conn:
        # 每次 ingest 会写 before + after 两条 capture；重复 ingest 不应新增
        total = conn.execute("SELECT COUNT(*) c FROM captures").fetchone()["c"]
        afters = conn.execute(
            "SELECT COUNT(*) c FROM captures WHERE source_ref LIKE '%:after'"
        ).fetchone()["c"]
    assert total == 2, f"重复 ingest 不应新增 capture，实际 {total}"
    assert afters == 1


def test_ingest_links_event_and_marks_uploaded(env, tmp_path):
    db, cfg, store, event, _ = env
    store.create(
        __import__("findy.edge.change_detection", fromlist=["ChangeEvent"]).ChangeEvent(
            event_uid="evt-1", event_type="object_change", started_at=1.0, confirmed_at=2.0,
            regions=[], confidence=0.5, trigger_reason="settle_compare", dedupe_key="d1",
        ),
        camera_id=event["camera_id"],
        before_path=event["before_path"], after_path=event["after_path"],
        privacy_status="passed", upload_authorized=True,
    )
    store.set_state("evt-1", "queued", processing_status="queued")
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path)
    report = ingestor.ingest(event, VISION_OK)
    assert report.ok
    row = store.get("evt-1")
    assert row["state"] == "uploaded"
    assert row["processing_status"] == "done"
    assert row["after_capture_id"] == report.after_capture_id
    assert row["before_capture_id"] == report.before_capture_id


def test_ingest_rejects_failed_vision(env, tmp_path):
    db, cfg, store, event, _ = env
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path)
    report = ingestor.ingest(event, {"ok": False, "stage": "schema", "error": "bad"})
    assert report.ok is False
    assert "schema" in (report.error or "") or "识别" in (report.error or "")
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM captures").fetchone()["c"] == 0


def test_ingest_missing_keyframe(env, tmp_path):
    db, cfg, store, event, _ = env
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path)
    bad = dict(event, after_path="data/events/evt-1/nope.jpg")
    report = ingestor.ingest(bad, VISION_OK)
    assert report.ok is False
    assert "关键帧" in (report.error or "")


def test_ingest_keeps_before_capture_separate(env, tmp_path):
    db, cfg, store, event, _ = env
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path)
    report = ingestor.ingest(event, VISION_OK)
    assert report.ok
    assert report.before_capture_id and report.before_capture_id != report.after_capture_id
    with db.connect() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM captures").fetchone()["c"]
        # 两张关键帧各一条 capture，但只有 after 生成 observation
        assert total == 2
        assert conn.execute("SELECT COUNT(*) c FROM observations").fetchone()["c"] == 1
def test_ingest_assigns_zone_when_zones_given(env, tmp_path):
    """给了分区配置时，observation 应带 region_name，而不是"未分区"。"""
    db, cfg, store, event, _ = env
    from pathlib import Path as _P
    zones = _P(__file__).resolve().parents[1] / "config" / "zones.yaml"
    ingestor = EventIngestor(db, cfg, store, data_dir=tmp_path, zones_file=zones)
    report = ingestor.ingest(event, VISION_OK)
    assert report.ok, report.error
    with db.connect() as conn:
        row = conn.execute("SELECT region_name FROM observations").fetchone()
    assert row["region_name"], "应被分配到某个分区"
    assert row["region_name"] != "未分区"
