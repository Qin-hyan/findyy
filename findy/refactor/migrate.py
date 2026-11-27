"""Idempotent shadow migration from legacy tracks/detections to v8 tables.

Rules:
- never delete or update legacy tables;
- old user-confirmed tracks become ACTIVE Objects;
- old unconfirmed tracks become UNCONFIRMED_LEGACY Objects, never "confirmed";
- every old detection becomes an Observation with a stable legacy UID;
- every old Track becomes an object_track, preserving the legacy ID mapping;
- all mappings and counts are written to migration_runs/legacy_id_map.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ..db import Database
from ..util import utc_now_iso

MIGRATION_VERSION = "v8.0"


def _backup(db: Database, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = backup_dir / f"findy_pre_v8_{stamp}.sqlite"
    src = sqlite3.connect(str(db.path))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def migration_status(db: Database) -> dict:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM migration_runs WHERE version=? ORDER BY id DESC LIMIT 1",
            (MIGRATION_VERSION,),
        ).fetchone()
    return dict(row) if row else {"version": MIGRATION_VERSION, "status": "not_started"}


def run_shadow_migration(db: Database, *, make_backup: bool = True) -> dict:
    existing = migration_status(db)
    if existing.get("status") == "done":
        return {"ok": True, "skipped": True, **existing}

    backup_path = None
    if make_backup:
        backup_path = _backup(db, db.path.parent / "backups")

    started = utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO migration_runs(version, status, started_at_utc) VALUES (?,?,?)",
            (MIGRATION_VERSION, "running", started),
        )
        run_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        try:
            stats = _migrate(conn)
            conn.execute(
                "UPDATE migration_runs SET status='done', stats_json=?, finished_at_utc=? WHERE id=?",
                (json.dumps(stats, ensure_ascii=False), utc_now_iso(), run_id),
            )
            return {"ok": True, "skipped": False, "run_id": run_id, "backup": str(backup_path), **stats}
        except Exception as exc:
            conn.execute(
                "UPDATE migration_runs SET status='failed', error=?, finished_at_utc=? WHERE id=?",
                (f"{type(exc).__name__}: {exc}", utc_now_iso(), run_id),
            )
            raise


def _migrate(conn: sqlite3.Connection) -> dict:
    now = utc_now_iso()
    counts = {
        "legacy_tracks": 0,
        "objects_active": 0,
        "objects_unconfirmed_legacy": 0,
        "legacy_detections": 0,
        "observations": 0,
        "object_tracks": 0,
        "observation_tracks": 0,
        "legacy_pending": 0,
        "legacy_memory_events": 0,
        "claims_created": 0,
    }
    classes = {
        int(r["id"]): r["name_zh"]
        for r in conn.execute("SELECT id, name_zh FROM object_classes").fetchall()
    }
    tracks = [dict(r) for r in conn.execute("SELECT * FROM tracks ORDER BY id ASC").fetchall()]
    counts["legacy_tracks"] = len(tracks)
    track_map: dict[int, str] = {}
    for track in tracks:
        tid = int(track["id"])
        object_uid = f"obj-legacy-{tid:06d}"
        track_map[tid] = object_uid
        confirmed = bool(track.get("user_confirmed")) or bool(track.get("user_created"))
        legacy_status = str(track.get("status") or "active")
        if legacy_status == "merged":
            status = "MERGED"
        elif legacy_status == "archived":
            status = "ARCHIVED"
        elif confirmed:
            status = "ACTIVE"
        else:
            status = "UNCONFIRMED_LEGACY"
        label = (track.get("label") or classes.get(int(track["class_id"])) or f"旧物品 {tid}").strip()
        conn.execute(
            "INSERT OR IGNORE INTO objects(object_uid, display_name, category, description,"
            " status, user_confirmed, cover_path, legacy_track_id, created_at_utc, updated_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                object_uid, label, classes.get(int(track["class_id"])),
                track.get("description") or track.get("visual_description"),
                status, int(confirmed), track.get("cover_image_path"), tid,
                track.get("created_at_utc") or now, now,
            ),
        )
        if status == "ACTIVE":
            counts["objects_active"] += 1
        elif status == "UNCONFIRMED_LEGACY":
            counts["objects_unconfirmed_legacy"] += 1
        conn.execute(
            "INSERT OR IGNORE INTO legacy_id_map(legacy_table, legacy_id, new_uid, migration_version, created_at_utc)"
            " VALUES ('tracks', ?, ?, ?, ?)",
            (tid, object_uid, MIGRATION_VERSION, now),
        )
        track_uid = f"trk-legacy-{tid:06d}"
        conn.execute(
            "INSERT OR IGNORE INTO object_tracks(track_uid, object_uid, camera_id, started_at_utc,"
            " ended_at_utc, status, legacy_track_id, created_at_utc)"
            " VALUES (?,?,?,?,?, 'closed', ?, ?)",
            (
                track_uid, object_uid, track.get("last_camera_id") or 1,
                track.get("first_seen_utc"), track.get("last_seen_utc"), tid, now,
            ),
        )
        conn.execute(
            "INSERT OR IGNORE INTO legacy_id_map(legacy_table, legacy_id, new_uid, migration_version, created_at_utc)"
            " VALUES ('tracks_as_tracks', ?, ?, ?, ?)",
            (tid, track_uid, MIGRATION_VERSION, now),
        )
        counts["object_tracks"] += 1

    detections = [dict(r) for r in conn.execute("SELECT * FROM detections ORDER BY id ASC").fetchall()]
    counts["legacy_detections"] = len(detections)
    for det in detections:
        did = int(det["id"])
        observation_uid = f"obs-legacy-{did:06d}"
        track_id = int(det["track_id"]) if det.get("track_id") is not None else None
        object_uid = track_map.get(track_id) if track_id is not None else None
        legacy_object = conn.execute(
            "SELECT status FROM objects WHERE object_uid=?", (object_uid,)
        ).fetchone() if object_uid else None
        confirmed_object = bool(legacy_object and legacy_object["status"] == "ACTIVE")
        capture = conn.execute(
            "SELECT captured_at_utc, source_kind, file_path FROM captures WHERE id=?",
            (int(det["capture_id"]),),
        ).fetchone()
        observed_at = det.get("captured_at_utc") or (capture["captured_at_utc"] if capture else None)
        image_path = det.get("crop_path") or (capture["file_path"] if capture else None)
        identity_status = "confirmed" if confirmed_object else ("legacy_unverified" if object_uid else "unresolved")
        identification = "legacy_confirmed" if confirmed_object else ("legacy_unverified" if object_uid else "new")
        conn.execute(
            "INSERT OR IGNORE INTO observations(observation_uid, capture_id, camera_id, device_id,"
            " observed_at_utc, image_path, bbox_norm, region_id, region_name, category, description,"
            " appearance_json, confidence, recognition_status, identity_status, object_uid,"
            " identification_status, uncertainty_reason, raw_vision_json, prompt_version, model_version,"
            " legacy_detection_id, created_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                observation_uid, int(det["capture_id"]), 1, None,
                observed_at, image_path, det.get("bbox_norm"),
                det.get("region_id"), det.get("region_name"),
                classes.get(int(det["class_id"])) or f"类别{det['class_id']}",
                "",
                json.dumps(
                    {
                        "legacy_color_hex": det.get("color_hex"),
                        "legacy_region": det.get("region_name"),
                        "legacy_link_status": det.get("link_status"),
                    },
                    ensure_ascii=False,
                ),
                float(det.get("conf") or 0.0), "recognized",
                identity_status, object_uid, identification,
                "historical legacy record; no v8 VLM result",
                None, "legacy-v7", "legacy",
                did, det.get("created_at_utc") or now,
            ),
        )
        counts["observations"] += 1
        conn.execute(
            "INSERT OR IGNORE INTO legacy_id_map(legacy_table, legacy_id, new_uid, migration_version, created_at_utc)"
            " VALUES ('detections', ?, ?, ?, ?)",
            (did, observation_uid, MIGRATION_VERSION, now),
        )
        if track_id is not None:
            conn.execute(
                "INSERT OR IGNORE INTO observation_tracks(observation_uid, track_uid, linked_at_utc)"
                " VALUES (?,?,?)",
                (observation_uid, f"trk-legacy-{track_id:06d}", now),
            )
            counts["observation_tracks"] += 1

    pending = [dict(r) for r in conn.execute("SELECT * FROM pending_links ORDER BY id ASC").fetchall()]
    counts["legacy_pending"] = len(pending)
    for row in pending:
        obs = conn.execute(
            "SELECT observation_uid, object_uid FROM observations WHERE legacy_detection_id=?",
            (int(row["detection_id"]),),
        ).fetchone()
        if not obs:
            continue
        target = track_map.get(int(row["best_track_id"])) if row.get("best_track_id") else None
        candidate_uid = f"cand-legacy-{int(row['id']):06d}"
        conn.execute(
            "INSERT OR IGNORE INTO identity_candidates(candidate_uid, observation_uid, object_uid,"
            " candidate_type, score, margin, reason, evidence_json, status, created_at_utc, resolved_at_utc)"
            " VALUES (?,?,?, 'legacy_object', ?,?,?,?, ?, ?, ?)",
            (
                candidate_uid, obs["observation_uid"], target,
                float(row.get("best_score") or 0.0), row.get("margin"),
                f"legacy pending link #{row['id']} (历史未验证)",
                json.dumps({"legacy_pending_id": int(row["id"]), "legacy_status": row.get("status")}, ensure_ascii=False),
                "pending" if row.get("status") == "pending" else ("accepted" if row.get("status") == "confirmed" else "rejected"),
                row.get("created_at_utc") or now,
                row.get("resolved_at_utc"),
            ),
        )

    for event_row in conn.execute("SELECT * FROM memory_events ORDER BY id ASC").fetchall():
        event = dict(event_row)
        object_uid = track_map.get(int(event["object_id"]))
        if not object_uid:
            continue
        from_obs = conn.execute(
            "SELECT observation_uid FROM observations WHERE legacy_detection_id=?",
            (event["evidence_detection_id"],),
        ).fetchone() if event.get("evidence_detection_id") else None
        conn.execute(
            "INSERT INTO object_moves(object_uid, from_observation_uid, to_observation_uid,"
            " from_region_name, to_region_name, moved_at_utc, confidence, evidence_json, created_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                object_uid, None, from_obs["observation_uid"] if from_obs else None,
                event.get("from_region_name"), event.get("to_region_name"),
                event.get("moved_at_utc"), event.get("confidence"),
                json.dumps({"legacy_memory_event_id": int(event["id"])}, ensure_ascii=False), now,
            ),
        )
        counts["legacy_memory_events"] += 1

    # Keep user-confirmed legacy claims auditable.  Do not infer identity from
    # similarity; only user_confirmed legacy tracks get a claim record.
    for track_id, object_uid in track_map.items():
        row = conn.execute("SELECT user_confirmed, status FROM objects WHERE object_uid=?", (object_uid,)).fetchone()
        if not row or not row["user_confirmed"] or row["status"] != "ACTIVE":
            continue
        obs = conn.execute(
            "SELECT observation_uid FROM observations WHERE object_uid=? ORDER BY id ASC LIMIT 1",
            (object_uid,),
        ).fetchone()
        if not obs:
            continue
        claim_uid = f"claim-legacy-{track_id:06d}"
        conn.execute(
            "INSERT OR IGNORE INTO claims(claim_uid, observation_uid, object_uid, user_name, status,"
            " created_at_utc, updated_at_utc) VALUES (?,?,?,?, 'active', ?, ?)",
            (claim_uid, obs["observation_uid"], object_uid,
             f"legacy confirmed {track_id}", now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO identity_events(event_uid, event_type, object_uid, observation_uid,"
            " actor, payload_json, created_at_utc)"
            " VALUES (?, 'legacy_claim_imported', ?, ?, 'migration', ?, ?)",
            (
                f"evt-legacy-claim-{track_id:06d}", object_uid, obs["observation_uid"],
                json.dumps({"claim_uid": claim_uid, "legacy_track_id": track_id}, ensure_ascii=False),
                now,
            ),
        )
        counts["claims_created"] += 1

    # Refresh summary pointers without running identity logic.
    conn.execute(
        "UPDATE objects SET first_observation_uid=("
        " SELECT observation_uid FROM observations o WHERE o.object_uid=objects.object_uid"
        " ORDER BY COALESCE(observed_at_utc, created_at_utc) ASC, id ASC LIMIT 1),"
        " last_observation_uid=("
        " SELECT observation_uid FROM observations o WHERE o.object_uid=objects.object_uid"
        " ORDER BY COALESCE(observed_at_utc, created_at_utc) DESC, id DESC LIMIT 1),"
        " updated_at_utc=?"
    , (now,))
    counts["objects_total"] = conn.execute("SELECT COUNT(*) AS n FROM objects").fetchone()["n"]
    counts["observations_total"] = conn.execute("SELECT COUNT(*) AS n FROM observations").fetchone()["n"]
    counts["migration_version"] = MIGRATION_VERSION
    return counts
