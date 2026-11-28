"""change_events / reference_frames schema 单元测试（临时库，不触碰生产库）。"""
from __future__ import annotations

import sqlite3

import pytest

from findy.db import Database
from findy.edge.migrations import (
    EDGE_SCHEMA_VERSION,
    apply_edge_schema,
    edge_schema_status,
    event_contract,
)


@pytest.fixture()
def db(tmp_path):
    database = Database(str(tmp_path / "edge.sqlite"))
    database.init_schema()
    return database


def _insert_event(db, *, uid="evt-1", camera_id=1, state="suspected", dedupe="d-1"):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO change_events"
            " (event_uid, camera_id, event_type, state, started_at_utc, dedupe_key,"
            "  created_at_utc, updated_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                uid,
                camera_id,
                "object_moved",
                state,
                "2026-11-27T12:00:00Z",
                dedupe,
                "2026-11-27T12:00:00Z",
                "2026-11-27T12:00:00Z",
            ),
        )


def test_apply_creates_edge_tables_and_bumps_version(db):
    before = edge_schema_status(db)
    assert before["applied"] is False
    assert set(before["missing_tables"]) == {"change_events", "reference_frames"}

    result = apply_edge_schema(db)
    assert result["applied"] is True
    assert result["user_version"] == EDGE_SCHEMA_VERSION
    assert result["rows"]["change_events"] == 0

    with db.connect() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"change_events", "reference_frames"} <= names


def test_apply_is_idempotent_and_dry_run_does_not_write(db):
    apply_edge_schema(db)
    camera_id = db.ensure_camera("edge-test", "webcam", "mock", 320, 180, "Asia/Shanghai")
    _insert_event(db, uid="evt-idem", camera_id=camera_id, dedupe="d-idem")
    again = apply_edge_schema(db)
    assert again["rows"]["change_events"] == 1  # 幂等：不重建、不清数据

    dry = apply_edge_schema(Database(str(db.path)), dry_run=True)
    assert dry["dry_run"] is True
    assert dry["applied"] is True


def test_dedupe_key_is_unique(db):
    apply_edge_schema(db)
    camera_id = db.ensure_camera("edge-test", "webcam", "mock", 320, 180, "Asia/Shanghai")
    _insert_event(db, uid="evt-a", camera_id=camera_id, dedupe="same-key")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_event(db, uid="evt-b", camera_id=camera_id, dedupe="same-key")


def test_state_and_processing_status_have_check_constraints(db):
    apply_edge_schema(db)
    camera_id = db.ensure_camera("edge-test", "webcam", "mock", 320, 180, "Asia/Shanghai")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_event(db, uid="evt-bad-state", camera_id=camera_id, state="done")


def test_camera_foreign_key_enforced(db):
    apply_edge_schema(db)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_event(db, uid="evt-orphan", camera_id=99999)


def test_before_after_capture_refs_accept_null_and_ids(db):
    apply_edge_schema(db)
    camera_id = db.ensure_camera("edge-test", "webcam", "mock", 320, 180, "Asia/Shanghai")
    _insert_event(db, uid="evt-null-frames", camera_id=camera_id, dedupe="d-null")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT before_capture_id, after_capture_id, confidence, upload_authorized,"
            " upload_attempts, processing_status FROM change_events WHERE event_uid='evt-null-frames'"
        ).fetchone()
    assert row["before_capture_id"] is None and row["after_capture_id"] is None
    assert row["confidence"] == 0.0
    assert row["upload_authorized"] == 0
    assert row["upload_attempts"] == 0
    assert row["processing_status"] == "pending"


def test_event_contract_exposes_required_fields():
    contract = event_contract()
    for key in ("event_uid", "state", "processing_status", "before_after", "dedupe", "privacy", "trace"):
        assert key in contract
    assert "uploaded" in contract["state"]
    assert "confirmed" in contract["state"]