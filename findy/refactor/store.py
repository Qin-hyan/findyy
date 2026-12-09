"""Persistence helpers for the v8 object/observation model.

All v8 writes go through this module (or through the engines below it), so the
canonical tables have one owner.  The old ``tracks``/``detections`` tables are
never written by the v8 chain.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from ..db import Database
from ..util import utc_now_iso


def new_uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:20]}"


class V8Store:
    def __init__(self, db: Database):
        self.db = db

    @contextmanager
    def tx(self, conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
        if conn is not None:
            yield conn
            return
        with self.db.connect() as own:
            yield own

    # ---------------- objects ----------------
    def get_object(self, object_uid: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM objects WHERE object_uid=?", (object_uid,)
            ).fetchone()
        return dict(row) if row else None

    def get_object_by_id(self, object_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM objects WHERE object_id=?", (int(object_id),)).fetchone()
        return dict(row) if row else None

    def get_object_by_legacy_track(self, legacy_track_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM objects WHERE legacy_track_id=?", (int(legacy_track_id),)
            ).fetchone()
        return dict(row) if row else None

    def list_objects(
        self,
        *,
        status: str = "ACTIVE",
        limit: int = 200,
        include_legacy: bool = False,
    ) -> list[dict]:
        where = ["status=?"] if status else []
        params: list[Any] = [status] if status else []
        if not include_legacy:
            where.append("status != 'UNCONFIRMED_LEGACY'")
        sql = "SELECT * FROM objects"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at_utc DESC, object_id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 2000)))
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._object_view(dict(r)) for r in rows]

    def _object_view(self, row: dict) -> dict:
        with self.db.connect() as conn:
            stats = conn.execute(
                "SELECT COUNT(*) AS n, MIN(observed_at_utc) AS first_at,"
                " MAX(observed_at_utc) AS last_at FROM observations WHERE object_uid=?",
                (row["object_uid"],),
            ).fetchone()
            last = conn.execute(
                "SELECT * FROM observations WHERE object_uid=?"
                " ORDER BY COALESCE(observed_at_utc, created_at_utc) DESC, id DESC LIMIT 1",
                (row["object_uid"],),
            ).fetchone()
        data = dict(row)
        data["observation_count"] = int(stats["n"] or 0) if stats else 0
        data["first_observed_at_utc"] = stats["first_at"] if stats else None
        data["last_observed_at_utc"] = stats["last_at"] if stats else None
        data["last_observation"] = self._observation_view(dict(last)) if last else None
        return data

    def create_object(
        self,
        *,
        display_name: str,
        category: str | None = None,
        description: str | None = None,
        status: str = "ACTIVE",
        user_confirmed: bool = True,
        cover_path: str | None = None,
        legacy_track_id: int | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        now = utc_now_iso()
        object_uid = new_uid("obj")
        with self.tx(conn) as c:
            cur = c.execute(
                "INSERT INTO objects(object_uid, display_name, category, description, status,"
                " user_confirmed, cover_path, legacy_track_id, created_at_utc, updated_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    object_uid, display_name.strip() or "未命名物品", category, description,
                    status, int(bool(user_confirmed)), cover_path, legacy_track_id, now, now,
                ),
            )
            object_id = int(cur.lastrowid)
            row = c.execute("SELECT * FROM objects WHERE object_id=?", (object_id,)).fetchone()
        return dict(row) if row else {"object_uid": object_uid, "object_id": object_id}

    def update_object(
        self,
        object_uid: str,
        *,
        display_name: str | None = None,
        description: str | None = None,
        category: str | None = None,
        status: str | None = None,
        cover_path: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        sets: list[str] = ["updated_at_utc=?"]
        params: list[Any] = [utc_now_iso()]
        for key, value in (
            ("display_name", display_name),
            ("description", description),
            ("category", category),
            ("status", status),
            ("cover_path", cover_path),
        ):
            if value is not None:
                sets.append(f"{key}=?")
                params.append(value)
        params.append(object_uid)
        with self.tx(conn) as c:
            c.execute(f"UPDATE objects SET {', '.join(sets)} WHERE object_uid=?", params)

    def refresh_object_summary(self, object_uid: str, conn: sqlite3.Connection | None = None) -> None:
        with self.tx(conn) as c:
            first = c.execute(
                "SELECT observation_uid FROM observations WHERE object_uid=?"
                " ORDER BY COALESCE(observed_at_utc, created_at_utc) ASC, id ASC LIMIT 1",
                (object_uid,),
            ).fetchone()
            last = c.execute(
                "SELECT observation_uid FROM observations WHERE object_uid=?"
                " ORDER BY COALESCE(observed_at_utc, created_at_utc) DESC, id DESC LIMIT 1",
                (object_uid,),
            ).fetchone()
            c.execute(
                "UPDATE objects SET first_observation_uid=?, last_observation_uid=?, updated_at_utc=?"
                " WHERE object_uid=?",
                (
                    first["observation_uid"] if first else None,
                    last["observation_uid"] if last else None,
                    utc_now_iso(), object_uid,
                ),
            )

    # ---------------- observations ----------------
    def get_observation(self, observation_uid: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT o.*, c.source_kind, c.captured_at_local, c.file_path AS capture_file_path,"
                " c.enhanced_path AS capture_enhanced_path, ob.display_name AS object_name,"
                " ob.status AS object_status"
                " FROM observations o"
                " JOIN captures c ON c.id=o.capture_id"
                " LEFT JOIN objects ob ON ob.object_uid=o.object_uid"
                " WHERE o.observation_uid=?",
                (observation_uid,),
            ).fetchone()
        return self._observation_view(dict(row)) if row else None

    # ---------------- 外观嵌入（视觉指纹） ----------------
    def save_embedding(
        self,
        observation_uid: str,
        vector: list[float],
        *,
        model_id: str = "",
        conn: Any | None = None,
    ) -> None:
        import json

        from ..util import utc_now_iso

        with self.tx(conn) as c:
            c.execute(
                "INSERT INTO observation_embeddings(observation_uid, model_id, dim, vector_json,"
                " created_at_utc) VALUES (?,?,?,?,?)"
                " ON CONFLICT(observation_uid) DO UPDATE SET"
                " model_id=excluded.model_id, dim=excluded.dim,"
                " vector_json=excluded.vector_json, created_at_utc=excluded.created_at_utc",
                (observation_uid, model_id or "unknown", len(vector),
                 json.dumps([round(float(v), 6) for v in vector]), utc_now_iso()),
            )

    def get_embedding(self, observation_uid: str) -> dict | None:
        import json

        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM observation_embeddings WHERE observation_uid=?",
                (observation_uid,),
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        try:
            data["vector"] = json.loads(data.get("vector_json") or "[]")
        except Exception:  # noqa: BLE001
            data["vector"] = []
        return data

    def embeddings_for_object(self, object_uid: str) -> list[dict]:
        import json

        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT e.* FROM observation_embeddings e"
                " JOIN observations o ON o.observation_uid = e.observation_uid"
                " WHERE o.object_uid = ?",
                (object_uid,),
            ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            try:
                data["vector"] = json.loads(data.get("vector_json") or "[]")
            except Exception:  # noqa: BLE001
                data["vector"] = []
            out.append(data)
        return out

    def _observation_view(self, row: dict) -> dict:
        item = dict(row)
        for key in ("appearance_json", "raw_vision_json"):
            raw = item.get(key)
            if isinstance(raw, str):
                try:
                    item[key.replace("_json", "")] = json.loads(raw)
                except ValueError:
                    item[key.replace("_json", "")] = None
            elif raw is None:
                item[key.replace("_json", "")] = None
        return item

    def list_observations(
        self,
        *,
        object_uid: str | None = None,
        identity_status: str | None = None,
        recognition_status: str | None = None,
        limit: int = 100,
        before_id: int | None = None,
    ) -> list[dict]:
        where: list[str] = []
        params: list[Any] = []
        if object_uid is not None:
            where.append("o.object_uid=?")
            params.append(object_uid)
        if identity_status is not None:
            where.append("o.identity_status=?")
            params.append(identity_status)
        if recognition_status is not None:
            where.append("o.recognition_status=?")
            params.append(recognition_status)
        if before_id is not None:
            where.append("o.id < ?")
            params.append(int(before_id))
        sql = (
            "SELECT o.*, c.source_kind, c.captured_at_local, c.file_path AS capture_file_path,"
            " c.enhanced_path AS capture_enhanced_path, ob.display_name AS object_name"
            " FROM observations o"
            " JOIN captures c ON c.id=o.capture_id"
            " LEFT JOIN objects ob ON ob.object_uid=o.object_uid"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY COALESCE(o.observed_at_utc, o.created_at_utc) DESC, o.id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._observation_view(dict(r)) for r in rows]

    def unassigned_observations(self, limit: int = 2000) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT o.*, c.source_kind, c.file_path AS capture_file_path,"
                " c.enhanced_path AS capture_enhanced_path"
                " FROM observations o JOIN captures c ON c.id=o.capture_id"
                " WHERE o.object_uid IS NULL"
                " AND o.identity_status IN ('unresolved','candidate','rejected')"
                " ORDER BY COALESCE(o.observed_at_utc, o.created_at_utc) ASC, o.id ASC LIMIT ?",
                (max(1, min(int(limit), 10000)),),
            ).fetchall()
        return [self._observation_view(dict(r)) for r in rows]

    def pending_observations(self, limit: int = 500) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT o.*, c.source_kind, c.captured_at_local, c.file_path AS capture_file_path,"
                " c.enhanced_path AS capture_enhanced_path"
                " FROM observations o JOIN captures c ON c.id=o.capture_id"
                " WHERE o.object_uid IS NULL"
                " AND o.identity_status IN ('unresolved','candidate','rejected')"
                " ORDER BY COALESCE(o.observed_at_utc, o.created_at_utc) DESC, o.id DESC LIMIT ?",
                (max(1, min(int(limit), 2000)),),
            ).fetchall()
        return [self._observation_view(dict(r)) for r in rows]

    def all_observations(self, limit: int = 2000) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT o.*, c.source_kind, c.file_path AS capture_file_path,"
                " c.enhanced_path AS capture_enhanced_path"
                " FROM observations o JOIN captures c ON c.id=o.capture_id"
                " ORDER BY COALESCE(o.observed_at_utc, o.created_at_utc) ASC, o.id ASC LIMIT ?",
                (max(1, min(int(limit), 10000)),),
            ).fetchall()
        return [self._observation_view(dict(r)) for r in rows]

    def assign_observation(
        self,
        observation_uid: str,
        object_uid: str,
        *,
        identity_status: str = "linked",
        conn: sqlite3.Connection | None = None,
        allow_same_frame: bool = False,
    ) -> None:
        """把观察挂到物品上；默认拒绝"同一帧两个框挂同一个物品"。

        同一帧里两个框属于同一件物品，会让移动次数/证据失真（线上出现过 261 组，
        最多一帧 8 个框）。数据迁移等场景可显式传 allow_same_frame=True。
        """
        with self.tx(conn) as c:
            if not allow_same_frame:
                row = c.execute(
                    "SELECT capture_id FROM observations WHERE observation_uid=?",
                    (observation_uid,),
                ).fetchone()
                capture_id = row["capture_id"] if row else None
                if capture_id is not None:
                    clash = c.execute(
                        "SELECT 1 FROM observations WHERE object_uid=? AND capture_id=?"
                        " AND observation_uid!=? LIMIT 1",
                        (object_uid, capture_id, observation_uid),
                    ).fetchone()
                    if clash is not None:
                        raise ValueError("同一帧不能有两个框属于同一物品")
            c.execute(
                "UPDATE observations SET object_uid=?, identity_status=? WHERE observation_uid=?",
                (object_uid, identity_status, observation_uid),
            )
            c.execute(
                "UPDATE identity_candidates SET status='superseded', resolved_at_utc=?,"
                " resolved_by='assignment' WHERE observation_uid=? AND status='pending'",
                (utc_now_iso(), observation_uid),
            )
            self._link_track(c, observation_uid, object_uid)

    def unassign_observation(
        self,
        observation_uid: str,
        *,
        identity_status: str = "unresolved",
        conn: sqlite3.Connection | None = None,
    ) -> None:
        with self.tx(conn) as c:
            c.execute(
                "UPDATE observations SET object_uid=NULL, identity_status=? WHERE observation_uid=?",
                (identity_status, observation_uid),
            )
            c.execute("DELETE FROM observation_tracks WHERE observation_uid=?", (observation_uid,))

    def _link_track(self, conn: sqlite3.Connection, observation_uid: str, object_uid: str) -> str:
        """Attach an observation to a short-lived track, creating one if needed.

        A track is a visual presence session (same camera, <=10 min gap), never
        the permanent Object identity.
        """
        obs = conn.execute(
            "SELECT camera_id, observed_at_utc, created_at_utc FROM observations"
            " WHERE observation_uid=?",
            (observation_uid,),
        ).fetchone()
        if obs is None:
            return ""
        when = obs["observed_at_utc"] or obs["created_at_utc"] or utc_now_iso()
        open_track = conn.execute(
            "SELECT * FROM object_tracks WHERE object_uid=? AND camera_id IS ? AND status='open'"
            " ORDER BY started_at_utc DESC, id DESC LIMIT 1",
            (object_uid, obs["camera_id"]),
        ).fetchone()
        track_uid = open_track["track_uid"] if open_track else None
        if open_track and open_track["started_at_utc"]:
            from datetime import datetime

            try:
                prev = datetime.fromisoformat(str(open_track["started_at_utc"]).replace("Z", "+00:00"))
                cur = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
                if abs((cur - prev).total_seconds()) > 600:
                    track_uid = None
            except ValueError:
                pass
        if not track_uid:
            if open_track:
                conn.execute("UPDATE object_tracks SET status='closed', ended_at_utc=? WHERE id=?",
                             (when, int(open_track["id"])))
            track_uid = new_uid("trk")
            conn.execute(
                "INSERT INTO object_tracks(track_uid, object_uid, camera_id, started_at_utc,"
                " status, created_at_utc) VALUES (?,?,?,?, 'open', ?)",
                (track_uid, object_uid, obs["camera_id"], when, utc_now_iso()),
            )
        conn.execute(
            "INSERT OR IGNORE INTO observation_tracks(observation_uid, track_uid, linked_at_utc)"
            " VALUES (?,?,?)",
            (observation_uid, track_uid, utc_now_iso()),
        )
        conn.execute("UPDATE object_tracks SET ended_at_utc=? WHERE track_uid=?", (when, track_uid))
        return track_uid

    # ---------------- candidates ----------------
    def add_candidate(
        self,
        *,
        observation_uid: str,
        object_uid: str | None,
        candidate_type: str,
        score: float,
        margin: float | None = None,
        reason: str = "",
        evidence: dict | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        candidate_uid = new_uid("cand")
        with self.tx(conn) as c:
            existing = c.execute(
                "SELECT * FROM identity_candidates WHERE observation_uid=? AND status='pending'"
                " AND candidate_type=? AND COALESCE(object_uid,'')=COALESCE(?, '') LIMIT 1",
                (observation_uid, candidate_type, object_uid),
            ).fetchone()
            if existing:
                return dict(existing)
            c.execute(
                "INSERT INTO identity_candidates(candidate_uid, observation_uid, object_uid,"
                " candidate_type, score, margin, reason, evidence_json, status, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?, 'pending', ?)",
                (
                    candidate_uid, observation_uid, object_uid, candidate_type,
                    float(score), margin, reason,
                    json.dumps(evidence or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
            row = c.execute(
                "SELECT * FROM identity_candidates WHERE candidate_uid=?", (candidate_uid,)
            ).fetchone()
        return dict(row) if row else {"candidate_uid": candidate_uid}

    def list_candidates(self, observation_uid: str, *, status: str | None = "pending") -> list[dict]:
        where = " WHERE observation_uid=?"
        params: list[Any] = [observation_uid]
        if status:
            where += " AND status=?"
            params.append(status)
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM identity_candidates" + where + " ORDER BY score DESC, id DESC", params
            ).fetchall()
        return [self._candidate_view(dict(r)) for r in rows]

    def get_candidate(self, candidate_uid: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM identity_candidates WHERE candidate_uid=?", (candidate_uid,)
            ).fetchone()
        return self._candidate_view(dict(row)) if row else None

    def _candidate_view(self, row: dict) -> dict:
        item = dict(row)
        raw = item.get("evidence_json")
        try:
            item["evidence"] = json.loads(raw) if raw else {}
        except ValueError:
            item["evidence"] = {}
        return item

    def pending_candidates(self, limit: int = 100) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT c.*, o.category, o.description, o.object_uid AS current_object_uid,"
                " o.identity_status AS observation_status, o.observed_at_utc,"
                " o.capture_id, o.image_path, o.confidence AS observation_confidence"
                " FROM identity_candidates c JOIN observations o ON o.observation_uid=c.observation_uid"
                " WHERE c.status='pending' ORDER BY c.id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        out = []
        for row in rows:
            item = self._candidate_view(dict(row))
            if item.get("object_uid"):
                target = self.get_object(item["object_uid"])
                item["candidate_object"] = target
            out.append(item)
        return out

    def resolve_candidate(
        self,
        candidate_uid: str,
        status: str,
        *,
        resolved_by: str = "user",
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if status not in {"accepted", "rejected", "superseded"}:
            raise ValueError(f"非法 candidate 状态: {status}")
        with self.tx(conn) as c:
            c.execute(
                "UPDATE identity_candidates SET status=?, resolved_at_utc=?, resolved_by=?"
                " WHERE candidate_uid=?",
                (status, utc_now_iso(), resolved_by, candidate_uid),
            )

    # ---------------- claims / events ----------------
    def create_claim(
        self,
        *,
        observation_uid: str,
        object_uid: str,
        user_name: str | None,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        claim_uid = new_uid("claim")
        now = utc_now_iso()
        with self.tx(conn) as c:
            c.execute(
                "INSERT INTO claims(claim_uid, observation_uid, object_uid, user_name, status,"
                " created_at_utc, updated_at_utc) VALUES (?,?,?,?, 'active', ?, ?)",
                (claim_uid, observation_uid, object_uid, user_name, now, now),
            )
            row = c.execute("SELECT * FROM claims WHERE claim_uid=?", (claim_uid,)).fetchone()
        return dict(row) if row else {"claim_uid": claim_uid}

    def get_claim(self, claim_uid: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM claims WHERE claim_uid=?", (claim_uid,)).fetchone()
        return dict(row) if row else None

    def add_event(
        self,
        *,
        event_type: str,
        object_uid: str | None = None,
        observation_uid: str | None = None,
        from_object_uid: str | None = None,
        to_object_uid: str | None = None,
        actor: str = "system",
        payload: dict | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        event_uid = new_uid("evt")
        with self.tx(conn) as c:
            c.execute(
                "INSERT INTO identity_events(event_uid, event_type, object_uid, observation_uid,"
                " from_object_uid, to_object_uid, actor, payload_json, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    event_uid, event_type, object_uid, observation_uid, from_object_uid,
                    to_object_uid, actor, json.dumps(payload or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
        return {"event_uid": event_uid, "event_type": event_type}

    def list_events(self, object_uid: str | None = None, limit: int = 50) -> list[dict]:
        where = " WHERE object_uid=?" if object_uid else ""
        params: list[Any] = [object_uid] if object_uid else []
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM identity_events" + where + " ORDER BY id DESC LIMIT ?",
                (*params, max(1, min(int(limit), 500))),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item.pop("payload_json") or "{}")
            except ValueError:
                item["payload"] = {}
            out.append(item)
        return out

    # ---------------- vision results / jobs ----------------
    def add_vision_result(
        self,
        *,
        capture_id: int,
        provider: str | None,
        model_id: str | None,
        model_version: str | None,
        prompt_version: str,
        background: dict | None,
        detections: list[dict],
        raw_text: str | None,
        status: str,
        latency_ms: float | None,
        cost_cny: float | None,
        error: str | None,
        conn: sqlite3.Connection | None = None,
    ) -> str:
        vision_result_uid = new_uid("vis")
        with self.tx(conn) as c:
            c.execute(
                "INSERT INTO vision_results(vision_result_uid, capture_id, provider, model_id,"
                " model_version, prompt_version, background_json, detections_json, raw_text,"
                " status, latency_ms, cost_cny, error, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    vision_result_uid, int(capture_id), provider, model_id, model_version,
                    prompt_version, json.dumps(background or {}, ensure_ascii=False),
                    json.dumps(detections, ensure_ascii=False), raw_text, status,
                    latency_ms, cost_cny, error, utc_now_iso(),
                ),
            )
        return vision_result_uid

    def enqueue_vision_job(self, capture_id: int) -> dict:
        job_uid = new_uid("job")
        now = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO vision_jobs(job_uid, capture_id, status, queued_at_utc)"
                " VALUES (?,?, 'queued', ?)",
                (job_uid, int(capture_id), now),
            )
            row = conn.execute("SELECT * FROM vision_jobs WHERE capture_id=?", (int(capture_id),)).fetchone()
        return dict(row) if row else {"job_uid": job_uid}

    def next_vision_job(self) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM vision_jobs WHERE status='queued' ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE vision_jobs SET status='running', started_at_utc=?, attempts=attempts+1"
                " WHERE id=? AND status='queued'",
                (utc_now_iso(), int(row["id"])),
            )
            row = conn.execute("SELECT * FROM vision_jobs WHERE id=?", (row["id"],)).fetchone()
        return dict(row) if row else None

    def finish_vision_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str | None = None,
        skip_reason: str | None = None,
        metrics: dict | None = None,
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE vision_jobs SET status=?, error=?, skip_reason=?, finished_at_utc=?,"
                " metrics_json=? WHERE id=?",
                (
                    status, error, skip_reason, utc_now_iso(),
                    json.dumps(metrics or {}, ensure_ascii=False), int(job_id),
                ),
            )

    def vision_result_for_capture(self, capture_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM vision_results WHERE capture_id=? ORDER BY id DESC LIMIT 1",
                (int(capture_id),),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        for key in ("background_json", "detections_json"):
            try:
                item[key.replace("_json", "")] = json.loads(item.pop(key) or "null")
            except ValueError:
                item[key.replace("_json", "")] = None
        return item
