"""SQLite 数据访问层。

所有时间字段用 UTC ISO8601 字符串（'YYYY-MM-DDTHH:MM:SSZ'）存储；
未同步时间一律存 NULL 并记录 time_source，绝不伪造墙钟时间。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from .classes import ObjectCatalog, ObjectClass
from .util import parse_iso, utc_now_iso
from .zones import Region

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _min_iso(a: str | None, b: str | None) -> str | None:
    """较早的 ISO 时间（None 视为未知，不参与比较）。"""
    values = [v for v in (a, b) if v]
    return min(values) if values else None


def _max_iso(a: str | None, b: str | None) -> str | None:
    """较晚的 ISO 时间（None 视为未知，不参与比较）。"""
    values = [v for v in (a, b) if v]
    return max(values) if values else None


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ---------------- 连接 ----------------
    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        # Windows/受限临时目录下，SQLite 的排序/子查询临时文件可能触发
        # "unable to open database file"；v8 迁移和大范围回溯使用内存临时表。
        conn.execute("PRAGMA temp_store = MEMORY")
        # 断电/掉盘时 WAL 比 rollback journal 更抗损坏（文档承诺过，之前没实现）
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError:
            pass
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        with self.connect() as conn:
            previous_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            conn.executescript(sql)
            # 轻量迁移：老库补列，避免用户必须删库重来
            self._ensure_column(conn, "tracks", "last_bbox_norm", "TEXT")
            self._ensure_column(conn, "tracks", "color", "TEXT")
            self._ensure_column(conn, "captures", "source_kind", "TEXT")
            self._ensure_column(conn, "captures", "detect_ms", "INTEGER")
            self._ensure_column(conn, "captures", "embed_ms", "INTEGER")
            self._ensure_column(conn, "captures", "process_ms", "INTEGER")
            self._ensure_column(conn, "captures", "detect_error", "TEXT")
            self._ensure_column(conn, "captures", "device_seq_raw", "INTEGER")
            self._ensure_column(conn, "captures", "quality_json", "TEXT")
            self._ensure_column(conn, "captures", "device_id", "TEXT")
            self._ensure_column(conn, "detections", "color_hist", "BLOB")
            # v7：持续采集/处理队列/隐私/超分/VLM 追踪
            self._ensure_column(conn, "captures", "task_id", "TEXT")
            self._ensure_column(conn, "captures", "original_path", "TEXT")
            self._ensure_column(conn, "captures", "privacy_status", "TEXT")
            self._ensure_column(conn, "captures", "privacy_json", "TEXT")
            self._ensure_column(conn, "captures", "enhanced_path", "TEXT")
            self._ensure_column(conn, "captures", "superres_json", "TEXT")
            self._ensure_column(conn, "captures", "processing_status", "TEXT NOT NULL DEFAULT 'captured'")
            self._ensure_column(conn, "captures", "processing_error", "TEXT")
            self._ensure_column(conn, "captures", "processing_started_at_utc", "TEXT")
            self._ensure_column(conn, "captures", "processing_finished_at_utc", "TEXT")
            self._ensure_column(conn, "captures", "skip_reason", "TEXT")
            self._ensure_column(conn, "captures", "phash", "TEXT")
            self._ensure_column(conn, "captures", "scene_change_score", "REAL")
            self._ensure_column(conn, "captures", "vlm_provider", "TEXT")
            self._ensure_column(conn, "captures", "vlm_model", "TEXT")
            self._ensure_column(conn, "captures", "pipeline_version", "TEXT NOT NULL DEFAULT 'legacy'")
            self._ensure_column(conn, "captures", "vlm_upload_authorized", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "tracks", "visual_description", "TEXT")
            self._ensure_column(conn, "tracks", "attributes_json", "TEXT")
            # 位置记忆最小长期状态摘要（见 docs/design/position_memory.md）
            self._ensure_column(conn, "tracks", "last_confirmed_seen_at", "TEXT")
            self._ensure_column(conn, "tracks", "last_seen_location", "TEXT")
            self._ensure_column(conn, "tracks", "last_seen_evidence_id", "INTEGER")
            self._ensure_column(conn, "tracks", "last_confirmed_region_id", "INTEGER")
            self._ensure_column(conn, "tracks", "last_confirmed_move_at", "TEXT")
            self._ensure_column(conn, "tracks", "last_confirmed_move_location", "TEXT")
            self._ensure_column(conn, "tracks", "last_confirmed_move_event_id", "INTEGER")
            self._ensure_column(conn, "tracks", "user_created", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "tracks", "description", "TEXT")
            self._ensure_column(conn, "tracks", "cover_image_path", "TEXT")
            # v6：永久首见证据、生命周期、移动状态与多视角身份
            self._ensure_column(conn, "tracks", "object_uid", "TEXT")
            self._ensure_column(conn, "tracks", "first_capture_id", "INTEGER")
            self._ensure_column(conn, "tracks", "first_detection_id", "INTEGER")
            self._ensure_column(conn, "tracks", "first_region_id", "INTEGER")
            self._ensure_column(conn, "tracks", "first_region_name", "TEXT")
            self._ensure_column(conn, "tracks", "first_bbox_norm", "TEXT")
            self._ensure_column(conn, "tracks", "lifecycle_status", "TEXT NOT NULL DEFAULT 'ACTIVE'")
            self._ensure_column(conn, "tracks", "lifecycle_changed_at_utc", "TEXT")
            self._ensure_column(conn, "tracks", "movement_status", "TEXT NOT NULL DEFAULT 'UNKNOWN'")
            self._ensure_column(conn, "tracks", "move_candidate_region_id", "INTEGER")
            self._ensure_column(conn, "tracks", "move_candidate_region_name", "TEXT")
            self._ensure_column(conn, "tracks", "move_candidate_since_utc", "TEXT")
            self._ensure_column(conn, "tracks", "move_candidate_hits", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "tracks", "move_candidate_first_detection_id", "INTEGER")
            if previous_version < 6:
                # 只在实际升级时回填历史；之后新观测由 pipeline 实时写入，避免每次启动全表扫描。
                self._backfill_v6(conn)
            if previous_version < 7:
                self._backfill_v7(conn)
            conn.execute(
                "UPDATE captures SET device_seq_raw = device_seq"
                " WHERE device_seq_raw IS NULL AND device_seq IS NOT NULL"
            )
            # 老数据的来源回填：只依据既有 time_source 语义，绝不猜测为真机。
            # 明确已有 source_kind 的记录不覆盖。
            conn.execute(
                "UPDATE captures SET source_kind = CASE"
                " WHEN time_source LIKE 'sntp%' THEN 'esp32'"
                " WHEN time_source IN ('client', 'client_unsynced') THEN 'upload'"
                " WHEN time_source IN ('file_mtime', 'manual') THEN 'replay'"
                " ELSE 'unknown' END"
                " WHERE source_kind IS NULL OR source_kind = ''"
            )
            # v8 的 Object/Observation 表由 schema.sql 创建；历史数据迁移由
            # findy/refactor/migrate.py 显式执行，不在每次 init_schema 时自动写库。
            conn.execute("PRAGMA user_version = 8")

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
        if table not in {"tracks", "captures", "detections"}:
            raise ValueError(f"不允许迁移未知表: {table}")
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def _backfill_v6(self, conn: sqlite3.Connection) -> None:
        """v6 历史数据迁移：只从既有证据回填，不猜测、不强行合并。"""
        conn.execute(
            "UPDATE tracks SET object_uid = 'obj-' || printf('%06d', id)"
            " WHERE object_uid IS NULL OR object_uid = ''"
        )
        # 首见：该 track 最早一条 detection 的真实截图/检测框/区域。
        # 只在为空时写入，之后永不覆盖。
        conn.execute(
            "UPDATE tracks SET"
            " first_detection_id = ("
            "   SELECT d.id FROM detections d WHERE d.track_id=tracks.id"
            "   ORDER BY COALESCE(d.captured_at_utc, d.created_at_utc) ASC, d.id ASC LIMIT 1"
            " ),"
            " first_capture_id = ("
            "   SELECT d.capture_id FROM detections d WHERE d.track_id=tracks.id"
            "   ORDER BY COALESCE(d.captured_at_utc, d.created_at_utc) ASC, d.id ASC LIMIT 1"
            " ),"
            " first_region_id = ("
            "   SELECT d.region_id FROM detections d WHERE d.track_id=tracks.id"
            "   ORDER BY COALESCE(d.captured_at_utc, d.created_at_utc) ASC, d.id ASC LIMIT 1"
            " ),"
            " first_region_name = ("
            "   SELECT d.region_name FROM detections d WHERE d.track_id=tracks.id"
            "   ORDER BY COALESCE(d.captured_at_utc, d.created_at_utc) ASC, d.id ASC LIMIT 1"
            " ),"
            " first_bbox_norm = ("
            "   SELECT d.bbox_norm FROM detections d WHERE d.track_id=tracks.id"
            "   ORDER BY COALESCE(d.captured_at_utc, d.created_at_utc) ASC, d.id ASC LIMIT 1"
            " ),"
            " first_seen_utc = COALESCE(first_seen_utc, ("
            "   SELECT d.captured_at_utc FROM detections d WHERE d.track_id=tracks.id"
            "   ORDER BY COALESCE(d.captured_at_utc, d.created_at_utc) ASC, d.id ASC LIMIT 1"
            " ))"
            " WHERE first_detection_id IS NULL AND EXISTS ("
            "   SELECT 1 FROM detections d WHERE d.track_id=tracks.id"
            " )"
        )
        conn.execute(
            "UPDATE tracks SET movement_status = CASE"
            " WHEN EXISTS (SELECT 1 FROM memory_events e WHERE e.object_id=tracks.id) THEN 'MOVED_STABLE'"
            " WHEN last_confirmed_seen_at IS NOT NULL OR last_seen_utc IS NOT NULL THEN 'NEVER_MOVED'"
            " ELSE 'UNKNOWN' END"
            " WHERE movement_status IS NULL OR movement_status = 'UNKNOWN'"
        )
        conn.commit()
        conn.execute(
            "UPDATE tracks SET lifecycle_status='ACTIVE'"
            " WHERE lifecycle_status IS NULL OR lifecycle_status = ''"
        )
        # 多视角历史：既有 detection 的 DINOv2 特征可直接作为视图，不重新跑模型。
        conn.execute(
            "INSERT OR IGNORE INTO track_views(track_id, detection_id, embedding, color_hist,"
            " bbox_norm, region_id, observed_at_utc, created_at_utc)"
            " SELECT d.track_id, d.id, d.embedding, d.color_hist, d.bbox_norm, d.region_id,"
            " d.captured_at_utc, COALESCE(d.created_at_utc, ?)"
            " FROM detections d WHERE d.track_id IS NOT NULL AND d.embedding IS NOT NULL",
            (utc_now_iso(),),
        )
        conn.commit()
        # 有效观察机会：只回填真实、时间可信、状态 ok 且无检测错误的帧；
        # recorded（只采集未推理）、low_quality、detect_failed、replay 均不算。
        conn.execute(
            "INSERT OR IGNORE INTO observation_opportunities(camera_id, capture_id, observed_at_utc,"
            " source_kind, valid, invalid_reason, created_at_utc)"
            " SELECT c.camera_id, c.id, c.captured_at_utc, COALESCE(c.source_kind,'unknown'),"
            " CASE WHEN c.status='ok' AND c.time_synced=1 AND c.detect_error IS NULL"
            "           AND COALESCE(c.source_kind,'unknown') != 'replay' THEN 1 ELSE 0 END,"
            " CASE WHEN c.status='recorded' THEN 'capture_only_no_inference'"
            "      WHEN c.status='low_quality' THEN 'low_quality'"
            "      WHEN c.status='detect_failed' THEN 'detect_failed'"
            "      WHEN c.time_synced=0 THEN 'time_unsynced'"
            "      WHEN COALESCE(c.source_kind,'unknown')='replay' THEN 'replay_not_real'"
            "      ELSE NULL END,"
            " COALESCE(c.received_at_utc, ?)"
            " FROM captures c WHERE c.captured_at_utc IS NOT NULL",
            (utc_now_iso(),),
        )
        conn.commit()
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tracks_object_uid ON tracks(object_uid)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tracks_lifecycle"
            " ON tracks(lifecycle_status, last_confirmed_seen_at)"
        )

    def ping(self) -> bool:
        try:
            with self.connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    # ---------------- 元数据 / 身份维护 ----------------
    def meta_get(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def meta_set(self, key: str, value: str | None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def unassigned_detections(self, limit: int = 1000) -> list[dict]:
        """未归属物品身份、但已有外观特征的观测（历史回溯候选）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT d.*, oc.name_zh, c.source_kind, c.captured_at_local,"
                " c.captured_at_utc AS capture_at_utc"
                " FROM detections d JOIN object_classes oc ON oc.id=d.class_id"
                " JOIN captures c ON c.id=d.capture_id"
                " WHERE d.track_id IS NULL AND d.embedding IS NOT NULL"
                " AND length(d.embedding) > 0"
                " ORDER BY COALESCE(c.captured_at_utc, c.received_at_utc) ASC, d.id ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def detections_missing_embedding(self, limit: int = 500) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT d.*, oc.name_zh FROM detections d"
                " JOIN object_classes oc ON oc.id=d.class_id"
                " WHERE (d.embedding IS NULL OR length(d.embedding)=0)"
                " AND d.crop_path IS NOT NULL ORDER BY d.id ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_detection_embedding(self, detection_id: int, embedding: np.ndarray) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE detections SET embedding=? WHERE id=?",
                (embedding.astype(np.float32).tobytes(), int(detection_id)),
            )

    def set_track_prototype(
        self,
        track_id: int,
        prototype: np.ndarray,
        color_hist: np.ndarray | None = None,
        prototype_n: int | None = None,
    ) -> None:
        with self.connect() as conn:
            if color_hist is None:
                conn.execute(
                    "UPDATE tracks SET prototype=?, prototype_n=? WHERE id=?",
                    (
                        prototype.astype(np.float32).tobytes(),
                        int(prototype_n or 1),
                        int(track_id),
                    ),
                )
            else:
                conn.execute(
                    "UPDATE tracks SET prototype=?, color_hist=?, prototype_n=? WHERE id=?",
                    (
                        prototype.astype(np.float32).tobytes(),
                        color_hist.astype(np.float32).tobytes(),
                        int(prototype_n or 1),
                        int(track_id),
                    ),
                )

    def recompute_track_identity(self, track_id: int) -> dict | None:
        """从已归属观测重算主原型/颜色直方图，供认领、拆分、撤销后保持一致。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT embedding, color_hist FROM detections"
                " WHERE track_id=? AND embedding IS NOT NULL AND length(embedding)>0",
                (int(track_id),),
            ).fetchall()
            if not rows:
                return None
            vectors = [np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]
            vectors = [v for v in vectors if v.size > 0]
            if not vectors:
                return None
            size = min(v.size for v in vectors)
            matrix = np.stack([v[:size] for v in vectors], axis=0)
            proto = matrix.mean(axis=0)
            norm = float(np.linalg.norm(proto))
            if norm > 0:
                proto = proto / norm
            hists = [
                np.frombuffer(r["color_hist"], dtype=np.float32)
                for r in rows
                if r["color_hist"]
            ]
            hist = None
            if hists:
                hsize = min(h.size for h in hists)
                hist = np.stack([h[:hsize] for h in hists], axis=0).mean(axis=0)
            conn.execute(
                "UPDATE tracks SET prototype=?, color_hist=COALESCE(?, color_hist),"
                " prototype_n=? WHERE id=?",
                (proto.tobytes(), hist.tobytes() if hist is not None else None,
                 len(vectors), int(track_id)),
            )
        return {"prototype_n": len(vectors), "dim": int(proto.size)}

    def set_track_last_observation(
        self,
        track_id: int,
        *,
        seen_iso: str | None,
        capture_id: int | None,
        region_id: int | None,
        bbox_norm: str | None,
    ) -> None:
        """只在新观测更晚时推进最近位置，历史回溯不能把 last_seen 倒退。"""
        if not seen_iso:
            return
        with self.connect() as conn:
            conn.execute(
                "UPDATE tracks SET"
                " last_seen_utc=CASE WHEN last_seen_utc IS NULL OR ? > last_seen_utc"
                "   THEN ? ELSE last_seen_utc END,"
                " last_capture_id=CASE WHEN last_seen_utc IS NULL OR ? >= last_seen_utc"
                "   THEN COALESCE(?, last_capture_id) ELSE last_capture_id END,"
                " last_region_id=CASE WHEN last_seen_utc IS NULL OR ? >= last_seen_utc"
                "   THEN COALESCE(?, last_region_id) ELSE last_region_id END,"
                " last_bbox_norm=CASE WHEN last_seen_utc IS NULL OR ? >= last_seen_utc"
                "   THEN COALESCE(?, last_bbox_norm) ELSE last_bbox_norm END"
                " WHERE id=?",
                (
                    seen_iso, seen_iso, seen_iso, capture_id,
                    seen_iso, region_id, seen_iso, bbox_norm, int(track_id),
                ),
            )

    def track_capture_ids(self, track_id: int) -> set[int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT capture_id FROM detections WHERE track_id=?",
                (int(track_id),),
            ).fetchall()
        return {int(r["capture_id"]) for r in rows}

    def track_capture_sets(self) -> dict[int, set[int]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT track_id, capture_id FROM detections WHERE track_id IS NOT NULL"
            ).fetchall()
        out: dict[int, set[int]] = {}
        for row in rows:
            out.setdefault(int(row["track_id"]), set()).add(int(row["capture_id"]))
        return out

    def detach_detection(self, detection_id: int, method: str = "identity_undo") -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE detections SET track_id=NULL, link_status='ambiguous',"
                " link_method=?, link_score=NULL WHERE id=?",
                (method, int(detection_id)),
            )
            conn.execute("DELETE FROM track_views WHERE detection_id=?", (int(detection_id),))

    def restore_pending_link(self, pending_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE pending_links SET status='pending', resolved_track_id=NULL,"
                " resolved_at_utc=NULL WHERE id=?",
                (int(pending_id),),
            )

    def remove_memory_for_detections(self, detection_ids: list[int]) -> int:
        if not detection_ids:
            return 0
        placeholders = ",".join("?" * len(detection_ids))
        with self.connect() as conn:
            conn.execute(
                f"DELETE FROM memory_events WHERE evidence_detection_id IN ({placeholders})",
                detection_ids,
            )
            cur = conn.execute(
                f"DELETE FROM position_samples WHERE detection_id IN ({placeholders})",
                detection_ids,
            )
        return int(cur.rowcount or 0)

    def split_track_detections(
        self, source_track_id: int, detection_ids: list[int], *, label: str | None = None
    ) -> int:
        """把误并入的观测拆到新 Object ID；原档案保留其余观测。"""
        ids = sorted({int(i) for i in detection_ids})
        if not ids:
            raise ValueError("没有选择要拆分的观测")
        with self.connect() as conn:
            source = conn.execute("SELECT * FROM tracks WHERE id=?", (int(source_track_id),)).fetchone()
            if source is None:
                raise KeyError("Object ID 不存在")
            placeholders = ",".join("?" * len(ids))
            rows = conn.execute(
                f"SELECT * FROM detections WHERE id IN ({placeholders}) AND track_id=?",
                (*ids, int(source_track_id)),
            ).fetchall()
            if len(rows) != len(ids):
                raise ValueError("部分观测不属于该 Object ID")
            first = rows[0]
            emb = (
                np.frombuffer(first["embedding"], dtype=np.float32)
                if first["embedding"]
                else np.zeros(8, dtype=np.float32)
            )
            hist = (
                np.frombuffer(first["color_hist"], dtype=np.float32)
                if first["color_hist"]
                else np.zeros(15, dtype=np.float32)
            )
        new_id = self.create_track(
            class_id=int(first["class_id"]),
            label=label or source["label"] or "拆分物品",
            color=source["color"],
            color_hex=first["color_hex"],
            prototype=emb,
            color_hist=hist,
            seen_iso=first["captured_at_utc"],
            capture_id=int(first["capture_id"]),
            region_id=first["region_id"],
            bbox_norm=first["bbox_norm"],
            user_confirmed=True,
            first_detection_id=int(first["id"]),
            first_region_name=first["region_name"],
        )
        with self.connect() as conn:
            placeholders = ",".join("?" * len(ids))
            conn.execute(
                f"UPDATE detections SET track_id=?, link_status='manual', link_method='split',"
                f" link_score=1.0 WHERE id IN ({placeholders})",
                (new_id, *ids),
            )
            conn.execute(
                f"UPDATE track_views SET track_id=? WHERE detection_id IN ({placeholders})",
                (new_id, *ids),
            )
            conn.execute(
                f"UPDATE position_samples SET object_id=? WHERE detection_id IN ({placeholders})",
                (new_id, *ids),
            )
            conn.execute(
                f"UPDATE memory_events SET object_id=?,"
                f" dedupe_key=replace(dedupe_key, ?, ?) WHERE evidence_detection_id IN ({placeholders})",
                (new_id, str(source_track_id), str(new_id), *ids),
            )
            remaining = conn.execute(
                "SELECT COUNT(*) AS n FROM detections WHERE track_id=?", (int(source_track_id),)
            ).fetchone()["n"]
        self.recompute_track_identity(new_id)
        self.recompute_track_identity(int(source_track_id))
        with self.connect() as conn:
            if int(remaining) == 0:
                conn.execute("UPDATE tracks SET status='archived' WHERE id=?", (int(source_track_id),))
            conn.execute(
                "INSERT INTO track_events(track_id, kind, from_track_id, to_track_id,"
                " detail_json, created_at_utc) VALUES (?,?,?,?,?,?)",
                (
                    new_id, "split", int(source_track_id), new_id,
                    json.dumps({"detection_ids": ids, "label": label}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
        return new_id

    def _backfill_v7(self, conn: sqlite3.Connection) -> None:
        """v7：历史抓拍标记为未重新验证隐私，绝不假设旧帧已通过新隐私门。"""
        conn.execute(
            "UPDATE captures SET privacy_status = COALESCE(privacy_status, 'legacy_unverified')"
        )
        conn.execute(
            "UPDATE captures SET processing_status = CASE"
            " WHEN detections_count > 0 OR status IN ('ok','low_quality','detect_failed') THEN 'done'"
            " ELSE 'captured' END"
            " WHERE processing_status IS NULL OR processing_status = 'captured'"
        )
        conn.commit()

    # ---------------- 基础实体 ----------------
    def ensure_camera(
        self, name: str, source: str, model: str, width: int, height: int, tz_name: str
    ) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM cameras WHERE name = ?", (name,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE cameras SET source=?, model=?, width=?, height=?, tz_name=? WHERE id=?",
                    (source, model, width, height, tz_name, row["id"]),
                )
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO cameras(name, source, model, width, height, tz_name, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?)",
                (name, source, model, width, height, tz_name, utc_now_iso()),
            )
            return int(cur.lastrowid)

    def sync_regions(self, camera_id: int, regions: list[Region]) -> dict[str, int]:
        """以 YAML 为准同步区域配置；返回 name -> id。空多边形区域跳过（未标定）。"""
        mapping: dict[str, int] = {}
        with self.connect() as conn:
            for r in regions:
                if len(r.polygon) < 3:
                    continue
                row = conn.execute(
                    "SELECT id FROM regions WHERE camera_id=? AND name=?", (camera_id, r.name)
                ).fetchone()
                payload = json.dumps(r.polygon)
                if row:
                    conn.execute(
                        "UPDATE regions SET polygon_norm=?, kind=? WHERE id=?",
                        (payload, r.kind, row["id"]),
                    )
                    mapping[r.name] = int(row["id"])
                else:
                    cur = conn.execute(
                        "INSERT INTO regions(camera_id, name, polygon_norm, kind) VALUES (?,?,?,?)",
                        (camera_id, r.name, payload, r.kind),
                    )
                    mapping[r.name] = int(cur.lastrowid)
        return mapping

    def sync_catalog(self, catalog: ObjectCatalog) -> dict[str, int]:
        """把 YAML 词表同步进 DB（类与别名），返回 zh -> class_id。"""
        mapping: dict[str, int] = {}
        with self.connect() as conn:
            for c in catalog.classes:
                row = conn.execute(
                    "SELECT id FROM object_classes WHERE name_zh = ?", (c.zh,)
                ).fetchone()
                if row:
                    class_id = int(row["id"])
                    conn.execute(
                        "UPDATE object_classes SET name_en=?, threshold=?, context_only=? WHERE id=?",
                        (c.en, c.threshold, int(c.context_only), class_id),
                    )
                else:
                    cur = conn.execute(
                        "INSERT INTO object_classes(name_zh, name_en, is_open_vocab, threshold, context_only)"
                        " VALUES (?,?,?,?,?)",
                        (c.zh, c.en, int(not c.context_only), c.threshold, int(c.context_only)),
                    )
                    class_id = int(cur.lastrowid)
                mapping[c.zh] = class_id
                for alias in c.all_names():
                    conn.execute(
                        "INSERT OR IGNORE INTO aliases(class_id, alias, lang) VALUES (?,?, 'zh')",
                        (class_id, alias),
                    )
        return mapping

    def class_id_map(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT id, name_zh FROM object_classes").fetchall()
        return {r["name_zh"]: int(r["id"]) for r in rows}

    def class_name(self, class_id: int) -> str:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT name_zh FROM object_classes WHERE id=?", (class_id,)
            ).fetchone()
        return row["name_zh"] if row else f"class#{class_id}"

    def ensure_object_class(self, name_zh: str, name_en: str | None = None) -> int:
        """VLM 开放词表类别落库；同一中文名幂等，不覆盖既有阈值。"""
        name_zh = (name_zh or "未知物品").strip()[:80] or "未知物品"
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM object_classes WHERE name_zh=?", (name_zh,)
            ).fetchone()
            if row:
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO object_classes(name_zh, name_en, is_open_vocab, threshold, context_only)"
                " VALUES (?,?,1,NULL,0)",
                (name_zh, (name_en or name_zh).strip()[:120]),
            )
            return int(cur.lastrowid)

    def update_track_visual(
        self,
        track_id: int,
        *,
        description: str | None,
        attributes_json: str | None,
        seen_iso: str | None,
        capture_id: int,
        region_id: int | None,
        bbox_norm: str | None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE tracks SET visual_description=COALESCE(?, visual_description),"
                " attributes_json=COALESCE(?, attributes_json),"
                " last_seen_utc=CASE WHEN ? IS NULL THEN last_seen_utc"
                "   WHEN last_seen_utc IS NULL OR ? > last_seen_utc THEN ? ELSE last_seen_utc END,"
                " last_capture_id=CASE WHEN ? IS NULL THEN last_capture_id"
                "   WHEN last_seen_utc IS NULL OR ? >= last_seen_utc THEN ? ELSE last_capture_id END,"
                " last_region_id=COALESCE(?, last_region_id),"
                " last_bbox_norm=COALESCE(?, last_bbox_norm), prototype_n=prototype_n+1"
                " WHERE id=?",
                (
                    description, attributes_json,
                    seen_iso, seen_iso, seen_iso,
                    seen_iso, seen_iso, int(capture_id),
                    region_id, bbox_norm, int(track_id),
                ),
            )

    def region_name(self, region_id: int | None) -> str | None:
        if region_id is None:
            return None
        with self.connect() as conn:
            row = conn.execute("SELECT name FROM regions WHERE id=?", (region_id,)).fetchone()
        return row["name"] if row else None

    # ---------------- 抓拍 ----------------
    def add_capture(self, record: dict[str, Any]) -> tuple[int, bool]:
        """插入一帧；同相机同 device_seq 幂等。返回 (id, 是否新建)。"""
        cols = [
            "camera_id", "device_seq", "device_seq_raw", "captured_at_utc", "captured_at_local",
            "epoch_s", "time_synced", "time_source", "uptime_ms", "received_at_utc", "file_path",
            "image_width", "image_height", "image_bytes", "sha256", "source_ref", "source_kind",
            "device_id", "status", "detect_ms", "embed_ms", "process_ms", "detect_error", "quality_json",
            "task_id", "original_path", "privacy_status", "privacy_json", "enhanced_path",
            "superres_json", "processing_status", "processing_error", "processing_started_at_utc",
            "processing_finished_at_utc", "skip_reason", "phash", "scene_change_score",
            "vlm_provider", "vlm_model", "pipeline_version", "vlm_upload_authorized",
            "detections_count",
        ]
        with self.connect() as conn:
            if record.get("device_seq") is not None:
                row = conn.execute(
                    "SELECT id, sha256 FROM captures WHERE camera_id=? AND device_seq=?",
                    (record["camera_id"], record["device_seq"]),
                ).fetchone()
                if row:
                    incoming_sha = record.get("sha256")
                    existing_sha = row["sha256"]
                    # 同一 seq、同一图片 => 设备重试/重复请求，幂等返回。
                    # 同一 seq、不同图片 => 设备重启后 seq 归零；不能把新画面丢弃，
                    # 也不能覆盖旧证据：分配一个数据库内唯一 seq，保留原始 seq 供展示。
                    if not incoming_sha or not existing_sha or incoming_sha == existing_sha:
                        return int(row["id"]), False
                    max_seq = conn.execute(
                        "SELECT MAX(device_seq) FROM captures WHERE camera_id=?",
                        (record["camera_id"],),
                    ).fetchone()[0]
                    record["device_seq_raw"] = int(record["device_seq"])
                    record["device_seq"] = int(max_seq or 0) + 1
            if record.get("device_seq") is not None and record.get("device_seq_raw") is None:
                record["device_seq_raw"] = record["device_seq"]
            if record.get("processing_status") is None:
                record["processing_status"] = "captured"
            if record.get("detections_count") is None:
                record["detections_count"] = 0
            if record.get("pipeline_version") is None:
                record["pipeline_version"] = "legacy"
            if record.get("vlm_upload_authorized") is None:
                record["vlm_upload_authorized"] = 0
            values = [record.get(c) for c in cols]
            cur = conn.execute(
                f"INSERT INTO captures({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                values,
            )
            return int(cur.lastrowid), True

    def set_capture_status(self, capture_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE captures SET status=? WHERE id=?", (status, capture_id))

    def record_opportunity(
        self,
        *,
        camera_id: int,
        capture_id: int,
        observed_at_utc: str | None,
        source_kind: str,
        region_id: int | None = None,
        valid: bool = True,
        invalid_reason: str | None = None,
    ) -> int:
        """登记一次真实观察机会（幂等，按 capture_id 唯一）。"""
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO observation_opportunities(camera_id, capture_id, observed_at_utc,"
                " region_id, source_kind, valid, invalid_reason, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT(capture_id) DO UPDATE SET"
                " observed_at_utc=excluded.observed_at_utc, source_kind=excluded.source_kind,"
                " region_id=excluded.region_id, valid=excluded.valid,"
                " invalid_reason=excluded.invalid_reason",
                (
                    int(camera_id), int(capture_id), observed_at_utc, region_id, source_kind,
                    int(bool(valid)), invalid_reason, now,
                ),
            )
            row = conn.execute(
                "SELECT id FROM observation_opportunities WHERE capture_id=?", (int(capture_id),)
            ).fetchone()
        return int(row["id"]) if row else 0

    def opportunities_between(
        self, start_utc: str, end_utc: str, valid_sources: list[str] | None = None
    ) -> list[dict]:
        where = ["valid=1", "observed_at_utc >= ?", "observed_at_utc < ?"]
        params: list[Any] = [start_utc, end_utc]
        if valid_sources:
            where.append("source_kind IN (" + ",".join("?" * len(valid_sources)) + ")")
            params.extend(valid_sources)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM observation_opportunities WHERE " + " AND ".join(where)
                + " ORDER BY observed_at_utc ASC, id ASC",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def opportunity_stats(
        self, start_utc: str, end_utc: str, valid_sources: list[str] | None = None
    ) -> dict:
        rows = self.opportunities_between(start_utc, end_utc, valid_sources)
        days = sorted({str(r["observed_at_utc"])[:10] for r in rows if r.get("observed_at_utc")})
        return {
            "valid_opportunities": len(rows),
            "covered_days": len(days),
            "first_opportunity_at": rows[0]["observed_at_utc"] if rows else None,
            "last_opportunity_at": rows[-1]["observed_at_utc"] if rows else None,
        }

    def last_opportunity(self, valid_sources: list[str] | None = None) -> dict | None:
        where = ["valid=1"]
        params: list[Any] = []
        if valid_sources:
            where.append("source_kind IN (" + ",".join("?" * len(valid_sources)) + ")")
            params.extend(valid_sources)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM observation_opportunities WHERE " + " AND ".join(where)
                + " ORDER BY observed_at_utc DESC, id DESC LIMIT 1",
                params,
            ).fetchone()
        return dict(row) if row else None

    def set_lifecycle_status(self, track_id: int, status: str, changed_at_utc: str | None = None) -> None:
        if status not in {"ACTIVE", "INACTIVE"}:
            raise ValueError(f"非法生命周期状态: {status}")
        with self.connect() as conn:
            conn.execute(
                "UPDATE tracks SET lifecycle_status=?, lifecycle_changed_at_utc=? WHERE id=?",
                (status, changed_at_utc or utc_now_iso(), int(track_id)),
            )

    def add_lifecycle_event(
        self,
        *,
        object_id: int,
        kind: str,
        from_status: str | None,
        to_status: str,
        event_at_utc: str,
        evidence_detection_id: int | None = None,
        evidence_capture_id: int | None = None,
        detail: dict | None = None,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO lifecycle_events(object_id, kind, from_status, to_status, event_at_utc,"
                " evidence_detection_id, evidence_capture_id, detail_json, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    int(object_id), kind, from_status, to_status, event_at_utc,
                    evidence_detection_id, evidence_capture_id,
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def lifecycle_events(self, object_id: int, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM lifecycle_events WHERE object_id=? ORDER BY id DESC LIMIT ?",
                (int(object_id), int(limit)),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            if item.get("detail_json"):
                try:
                    item["detail"] = json.loads(item["detail_json"])
                except ValueError:
                    item["detail"] = None
            item.pop("detail_json", None)
            out.append(item)
        return out

    def set_capture_detections_count(self, capture_id: int, count: int) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE captures SET detections_count=? WHERE id=?", (count, capture_id))

    def set_capture_metrics(
        self,
        capture_id: int,
        *,
        detect_ms: int | None = None,
        embed_ms: int | None = None,
        process_ms: int | None = None,
        detect_error: str | None = None,
    ) -> None:
        """记录检测/embedding 耗时与检测失败原因（真实测量值，不伪造）。"""
        with self.connect() as conn:
            conn.execute(
                "UPDATE captures SET detect_ms=?, embed_ms=?, process_ms=?, detect_error=? WHERE id=?",
                (detect_ms, embed_ms, process_ms, detect_error, capture_id),
            )

    def get_capture(self, capture_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM captures WHERE id=?", (capture_id,)).fetchone()
        return dict(row) if row else None

    def list_captures(self, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT c.*, (SELECT COUNT(*) FROM detections d WHERE d.capture_id=c.id) AS det_count"
                " FROM captures c ORDER BY COALESCE(c.captured_at_utc, c.received_at_utc) DESC, c.id DESC"
                " LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_capture_processing(self, capture_id: int, **fields: Any) -> None:
        allowed = {
            "task_id", "original_path", "privacy_status", "privacy_json", "enhanced_path",
            "superres_json", "processing_status", "processing_error", "processing_started_at_utc",
            "processing_finished_at_utc", "skip_reason", "phash", "scene_change_score",
            "vlm_provider", "vlm_model", "pipeline_version", "vlm_upload_authorized",
            "status", "detections_count",
        }
        keys = [k for k in fields if k in allowed]
        if not keys:
            return
        with self.connect() as conn:
            conn.execute(
                "UPDATE captures SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?",
                [fields[k] for k in keys] + [int(capture_id)],
            )

    def captures_for_task(self, task_id: str, limit: int = 100) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM captures WHERE task_id=? ORDER BY id DESC LIMIT ?",
                (task_id, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 连续采集任务 ----------------
    def create_capture_task(self, task_id: str, interval_seconds: float) -> dict:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO capture_tasks(id, state, interval_seconds, created_at_utc,"
                " updated_at_utc) VALUES (?, 'STARTING', ?, ?, ?)",
                (task_id, float(interval_seconds), now, now),
            )
            row = conn.execute("SELECT * FROM capture_tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else {}

    def update_capture_task(self, task_id: str, **fields: Any) -> dict:
        allowed = {
            "state", "started_at_utc", "stopped_at_utc", "cycles", "successes", "failures",
            "last_success_at_utc", "last_error", "last_error_at_utc", "last_capture_id",
            "queue_depth", "interval_seconds",
        }
        keys = [k for k in fields if k in allowed]
        if keys:
            with self.connect() as conn:
                conn.execute(
                    "UPDATE capture_tasks SET " + ", ".join(f"{k}=?" for k in keys)
                    + ", updated_at_utc=? WHERE id=?",
                    [fields[k] for k in keys] + [utc_now_iso(), task_id],
                )
        return self.get_capture_task(task_id) or {}

    def get_capture_task(self, task_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM capture_tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def latest_capture_task(self) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM capture_tasks ORDER BY created_at_utc DESC, id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def recover_capture_tasks(self, reason: str = "服务重启，采集线程已停止") -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE capture_tasks SET state='ERROR', last_error=?, last_error_at_utc=?,"
                " stopped_at_utc=?, updated_at_utc=?"
                " WHERE state IN ('STARTING','RUNNING','STOPPING')",
                (reason, now, now, now),
            )
            return int(cur.rowcount or 0)

    # ---------------- 处理队列 ----------------
    def enqueue_processing(self, capture_id: int, task_id: str | None = None) -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO processing_jobs(capture_id, task_id, status, queued_at_utc)"
                " VALUES (?,?, 'queued', ?)",
                (int(capture_id), task_id, now),
            )
            if cur.rowcount:
                return int(cur.lastrowid)
            row = conn.execute(
                "SELECT id FROM processing_jobs WHERE capture_id=?", (int(capture_id),)
            ).fetchone()
        return int(row["id"]) if row else 0

    def next_queued_job(self) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM processing_jobs WHERE status='queued'"
                " ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE processing_jobs SET status='running', started_at_utc=?, attempts=attempts+1"
                " WHERE id=? AND status='queued'",
                (utc_now_iso(), int(row["id"])),
            )
            row = conn.execute("SELECT * FROM processing_jobs WHERE id=?", (row["id"],)).fetchone()
        return dict(row) if row else None

    def finish_processing_job(
        self,
        job_id: int,
        *,
        status: str,
        stage: str | None = None,
        error: str | None = None,
        skip_reason: str | None = None,
        metrics: dict | None = None,
    ) -> None:
        metrics = metrics or {}
        allowed = {"privacy_ms", "superres_ms", "vlm_latency_ms", "identity_ms", "total_ms"}
        keys = [k for k in metrics if k in allowed]
        sets = ["status=?", "stage=?", "error=?", "skip_reason=?", "finished_at_utc=?"]
        params: list[Any] = [status, stage, error, skip_reason, utc_now_iso()]
        sets += [f"{k}=?" for k in keys]
        params += [metrics[k] for k in keys]
        params.append(int(job_id))
        with self.connect() as conn:
            conn.execute("UPDATE processing_jobs SET " + ", ".join(sets) + " WHERE id=?", params)

    def queue_depth(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM processing_jobs WHERE status IN ('queued','running')"
            ).fetchone()
        return int(row["n"])

    def requeue_processing_job(self, job_id: int, error: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE processing_jobs SET status='queued', error=?, stage='retry',"
                " started_at_utc=NULL, finished_at_utc=NULL WHERE id=?",
                (error, int(job_id)),
            )

    def processing_stats(self) -> dict:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM processing_jobs GROUP BY status"
            ).fetchall()
            last = conn.execute(
                "SELECT * FROM processing_jobs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return {
            "by_status": {str(r["status"]): int(r["n"]) for r in rows},
            "queue_depth": sum(
                int(r["n"]) for r in rows if r["status"] in {"queued", "running"}
            ),
            "last_job": dict(last) if last else None,
        }

    def add_vlm_observation(self, record: dict[str, Any]) -> int:
        cols = [
            "capture_id", "provider", "model_id", "status", "detections_json", "latency_ms",
            "cost_cny", "error", "raw_text", "created_at_utc",
        ]
        with self.connect() as conn:
            cur = conn.execute(
                f"INSERT INTO vlm_observations({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [record.get(c) for c in cols],
            )
            return int(cur.lastrowid)

    def vlm_observations(self, capture_id: int | None = None, limit: int = 50) -> list[dict]:
        where = " WHERE capture_id=?" if capture_id is not None else ""
        params: list[Any] = [int(capture_id)] if capture_id is not None else []
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vlm_observations" + where + " ORDER BY id DESC LIMIT ?",
                (*params, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_captures(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"])

    # ---------------- 检测 ----------------
    def add_detection(self, record: dict[str, Any]) -> int:
        cols = [
            "capture_id", "track_id", "class_id", "region_id", "region_name", "bbox_norm",
            "bbox_px", "conf", "crop_path", "embedding", "color_hist", "color_hex", "link_score",
            "link_method", "link_status", "captured_at_utc", "created_at_utc",
        ]
        values = [record.get(c) for c in cols]
        with self.connect() as conn:
            cur = conn.execute(
                f"INSERT INTO detections({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                values,
            )
            return int(cur.lastrowid)

    def attach_detection(self, detection_id: int, track_id: int, score: float, method: str, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE detections SET track_id=?, link_score=?, link_method=?, link_status=? WHERE id=?",
                (track_id, score, method, status, detection_id),
            )

    def add_link_candidate(self, detection_id: int, track_id: int, score: float) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO link_candidates(detection_id, candidate_track_id, score, created_at_utc)"
                " VALUES (?,?,?,?)",
                (detection_id, track_id, score, utc_now_iso()),
            )

    def link_candidates(self, detection_id: int) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT lc.score, t.id AS track_id, t.label, t.object_uid, oc.name_zh"
                " FROM link_candidates lc JOIN tracks t ON t.id=lc.candidate_track_id"
                " JOIN object_classes oc ON oc.id=t.class_id"
                " WHERE lc.detection_id=? ORDER BY lc.score DESC",
                (detection_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 灰区挂起 / 身份事件 ----------------
    def add_pending_link(
        self,
        detection_id: int,
        capture_id: int,
        class_id: int,
        best_track_id: int | None,
        best_score: float,
        second_score: float | None,
        margin: float | None,
        reason: str,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO pending_links(detection_id, capture_id, class_id, best_track_id,"
                " best_score, second_score, margin, reason, status, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,'pending',?)",
                (
                    detection_id, capture_id, class_id, best_track_id, float(best_score),
                    None if second_score is None else float(second_score),
                    None if margin is None else float(margin), reason, utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_pending_link(self, pending_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT p.*, oc.name_zh, c.source_kind AS source_kind"
                " FROM pending_links p JOIN object_classes oc ON oc.id=p.class_id"
                " JOIN captures c ON c.id=p.capture_id WHERE p.id=?",
                (pending_id,),
            ).fetchone()
        return dict(row) if row else None

    def pending_link_for_detection(self, detection_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_links WHERE detection_id=?", (detection_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_pending_links(self, limit: int = 50, status: str = "pending") -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT p.*, oc.name_zh, c.captured_at_local, c.source_kind AS source_kind,"
                " c.file_path AS capture_file_path"
                " FROM pending_links p JOIN object_classes oc ON oc.id=p.class_id"
                " JOIN captures c ON c.id=p.capture_id"
                " WHERE p.status=? ORDER BY p.id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def pending_links_for_track(self, track_id: int, limit: int = 5) -> list[dict]:
        """某物品名下仍挂起的灰区观测（用于后续强证据自动落定）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_links WHERE status='pending' AND best_track_id=?"
                " ORDER BY id ASC LIMIT ?",
                (track_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def resolve_pending_link(
        self,
        pending_id: int,
        status: str,
        resolved_track_id: int | None = None,
    ) -> None:
        if status not in {"confirmed", "rejected"}:
            raise ValueError(f"非法的挂起状态: {status}")
        with self.connect() as conn:
            conn.execute(
                "UPDATE pending_links SET status=?, resolved_track_id=?, resolved_at_utc=?"
                " WHERE id=? AND status='pending'",
                (status, resolved_track_id, utc_now_iso(), pending_id),
            )

    def add_track_event(
        self,
        kind: str,
        track_id: int | None = None,
        detection_id: int | None = None,
        capture_id: int | None = None,
        from_track_id: int | None = None,
        to_track_id: int | None = None,
        score: float | None = None,
        detail: dict | None = None,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO track_events(track_id, detection_id, capture_id, kind,"
                " from_track_id, to_track_id, score, detail_json, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    track_id, detection_id, capture_id, kind, from_track_id, to_track_id,
                    None if score is None else float(score),
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def track_events(self, track_id: int, limit: int = 50) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM track_events WHERE track_id=? ORDER BY id DESC LIMIT ?",
                (track_id, limit),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            if item.get("detail_json"):
                try:
                    item["detail"] = json.loads(item["detail_json"])
                except Exception:
                    item["detail"] = None
            item.pop("detail_json", None)
            out.append(item)
        return out

    def track_events_for_claim(self, claim_id: str, limit: int = 50) -> list[dict]:
        """按认领 ID 找事件；detail_json 里保存了 claim_id 与完整关联清单。"""
        if not claim_id:
            return []
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM track_events WHERE detail_json LIKE ?"
                " ORDER BY id DESC LIMIT ?",
                (f'%"{claim_id}"%', int(limit)),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["detail"] = json.loads(item.get("detail_json") or "{}")
            except Exception:
                item["detail"] = {}
            item.pop("detail_json", None)
            if item["detail"].get("claim_id") == claim_id:
                out.append(item)
        return out

    def get_detection(self, detection_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT d.*, oc.name_zh, oc.name_en FROM detections d"
                " JOIN object_classes oc ON oc.id=d.class_id WHERE d.id=?",
                (detection_id,),
            ).fetchone()
        return dict(row) if row else None

    def detections_for_capture(self, capture_id: int) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT d.*, oc.name_zh, oc.name_en, c.source_kind AS source_kind,"
                " t.label AS track_label, t.object_uid AS object_uid"
                " FROM detections d"
                " JOIN object_classes oc ON oc.id=d.class_id"
                " JOIN captures c ON c.id=d.capture_id"
                " LEFT JOIN tracks t ON t.id=d.track_id"
                " WHERE d.capture_id=? ORDER BY d.conf DESC",
                (capture_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def detections_for_track(self, track_id: int, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT d.*, c.file_path, c.captured_at_local, c.time_synced, c.source_kind AS source_kind"
                " FROM detections d JOIN captures c ON c.id=d.capture_id"
                " WHERE d.track_id=? ORDER BY COALESCE(c.captured_at_utc, c.received_at_utc) DESC, d.id DESC"
                " LIMIT ?",
                (track_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 物品轨迹 ----------------
    def create_track(
        self,
        class_id: int,
        label: str | None,
        color: str | None,
        color_hex: str | None,
        prototype: np.ndarray,
        color_hist: np.ndarray,
        seen_iso: str | None,
        capture_id: int,
        region_id: int | None,
        bbox_norm: str | None = None,
        user_confirmed: bool = False,
        *,
        first_detection_id: int | None = None,
        first_region_name: str | None = None,
        movement_status: str = "NEVER_MOVED",
    ) -> int:
        now = utc_now_iso()
        object_uid = f"obj-{uuid.uuid4().hex[:16]}"
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO tracks(class_id, label, color, color_hex, prototype, color_hist, prototype_n,"
                " first_seen_utc, last_seen_utc, last_bbox_norm, last_capture_id, last_region_id, status,"
                " user_confirmed, created_at_utc, object_uid, first_capture_id, first_detection_id,"
                " first_region_id, first_region_name, first_bbox_norm, lifecycle_status,"
                " movement_status)"
                " VALUES (?,?,?,?,?,?,1,?,?,?,?,?,'active',?,?,?,?,?,?,?,?,'ACTIVE',?)",
                (
                    class_id, label, color, color_hex,
                    prototype.astype(np.float32).tobytes(),
                    color_hist.astype(np.float32).tobytes(),
                    seen_iso, seen_iso, bbox_norm, capture_id, region_id, int(user_confirmed), now,
                    object_uid, capture_id, first_detection_id, region_id, first_region_name,
                    bbox_norm, movement_status,
                ),
            )
            return int(cur.lastrowid)

    def add_track_view(
        self,
        track_id: int,
        embedding: np.ndarray,
        color_hist: np.ndarray | None,
        *,
        detection_id: int | None = None,
        bbox_norm: str | None = None,
        region_id: int | None = None,
        observed_at_utc: str | None = None,
    ) -> int | None:
        """保存一个多视角身份样本；由调用方先做多样性筛选。"""
        if embedding is None or embedding.size == 0:
            return None
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO track_views(track_id, detection_id, embedding, color_hist,"
                " bbox_norm, region_id, observed_at_utc, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (
                    int(track_id),
                    detection_id,
                    embedding.astype(np.float32).tobytes(),
                    color_hist.astype(np.float32).tobytes() if color_hist is not None else None,
                    bbox_norm,
                    region_id,
                    observed_at_utc,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid) if cur.rowcount else None

    def track_views(self, track_id: int, limit: int = 32) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM track_views WHERE track_id=? ORDER BY id DESC LIMIT ?",
                (int(track_id), int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def track_views_for_classes(self, class_ids: list[int], max_per_track: int = 8) -> dict[int, list[dict]]:
        """候选检索所需的多视角特征（按 track 分组，只取最近的若干视图）。"""
        if not class_ids:
            return {}
        placeholders = ",".join("?" * len(class_ids))
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT v.* FROM track_views v JOIN tracks t ON t.id=v.track_id"
                f" WHERE t.class_id IN ({placeholders}) AND t.status='active'"
                " ORDER BY v.track_id, v.id DESC",
                list(class_ids),
            ).fetchall()
        grouped: dict[int, list[dict]] = {}
        for row in rows:
            tid = int(row["track_id"])
            bucket = grouped.setdefault(tid, [])
            if len(bucket) < max_per_track:
                bucket.append(dict(row))
        return grouped

    def update_track(
        self,
        track_id: int,
        prototype: np.ndarray,
        color_hist: np.ndarray,
        color: str | None,
        color_hex: str | None,
        seen_iso: str | None,
        capture_id: int,
        region_id: int | None,
        bbox_norm: str | None = None,
        alpha: float = 0.2,
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            row = conn.execute("SELECT prototype, color_hist, prototype_n FROM tracks WHERE id=?", (track_id,)).fetchone()
            if row is None:
                raise KeyError(f"track 不存在: {track_id}")
            old = np.frombuffer(row["prototype"], dtype=np.float32) if row["prototype"] else None
            if old is not None and old.size == prototype.size:
                merged = (1 - alpha) * old + alpha * prototype.astype(np.float32)
                norm = float(np.linalg.norm(merged))
                if norm > 0:
                    merged = merged / norm
            else:
                merged = prototype.astype(np.float32)
            old_hist = np.frombuffer(row["color_hist"], dtype=np.float32) if row["color_hist"] else None
            if old_hist is not None and old_hist.size == color_hist.size:
                hist = (1 - alpha) * old_hist + alpha * color_hist.astype(np.float32)
            else:
                hist = color_hist.astype(np.float32)
            conn.execute(
                "UPDATE tracks SET prototype=?, color_hist=?, color=COALESCE(?, color),"
                " color_hex=COALESCE(?, color_hex),"
                " prototype_n=prototype_n+1, last_seen_utc=COALESCE(?, last_seen_utc),"
                " last_bbox_norm=COALESCE(?, last_bbox_norm),"
                " last_capture_id=?, last_region_id=COALESCE(?, last_region_id) WHERE id=?",
                (merged.tobytes(), hist.tobytes(), color, color_hex, seen_iso, bbox_norm, capture_id, region_id, track_id),
            )

    def get_track(self, track_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT t.*, oc.name_zh, oc.name_en, r.name AS last_region_name"
                " FROM tracks t JOIN object_classes oc ON oc.id=t.class_id"
                " LEFT JOIN regions r ON r.id=t.last_region_id WHERE t.id=?",
                (track_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_tracks(self, status: str = "active", limit: int = 100) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.*, oc.name_zh, oc.name_en, r.name AS last_region_name,"
                " (SELECT COUNT(*) FROM detections d WHERE d.track_id=t.id) AS sightings"
                " FROM tracks t JOIN object_classes oc ON oc.id=t.class_id"
                " LEFT JOIN regions r ON r.id=t.last_region_id"
                " WHERE t.status=? ORDER BY COALESCE(t.last_seen_utc, t.created_at_utc) DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def active_tracks_for_class(self, class_id: int) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.* FROM tracks t WHERE t.class_id=? AND t.status='active'"
                " ORDER BY COALESCE(t.last_seen_utc, t.created_at_utc) DESC",
                (class_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def active_tracks_for_classes(self, class_ids: list[int]) -> list[dict]:
        """身份关联候选池：可同时包含多个可混淆类别（类别只降权，不硬切）。"""
        if not class_ids:
            return []
        placeholders = ",".join("?" * len(class_ids))
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT t.* FROM tracks t WHERE t.class_id IN ({placeholders}) AND t.status='active'"
                " ORDER BY COALESCE(t.last_seen_utc, t.created_at_utc) DESC",
                list(class_ids),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_track_label(self, track_id: int, label: str | None, user_confirmed: bool = True) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE tracks SET label=?, user_confirmed=? WHERE id=?",
                (label, int(user_confirmed), track_id),
            )

    def set_first_observation(
        self,
        track_id: int,
        *,
        capture_id: int,
        detection_id: int,
        region_id: int | None,
        region_name: str | None,
        bbox_norm: str | None,
    ) -> None:
        """只补空值；首次观察证据一旦存在，后续观测不得覆盖。"""
        with self.connect() as conn:
            conn.execute(
                "UPDATE tracks SET first_capture_id=COALESCE(first_capture_id, ?),"
                " first_detection_id=COALESCE(first_detection_id, ?),"
                " first_region_id=COALESCE(first_region_id, ?),"
                " first_region_name=COALESCE(first_region_name, ?),"
                " first_bbox_norm=COALESCE(first_bbox_norm, ?) WHERE id=?",
                (int(capture_id), int(detection_id), region_id, region_name, bbox_norm, int(track_id)),
            )

    def track_sighting_count(self, track_id: int) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM detections WHERE track_id=?", (track_id,)
            ).fetchone()
        return int(row["n"])

    def track_region_history(self, track_id: int, limit: int = 50) -> list[dict]:
        """按时间正序返回某物品出现过的区域变化（用于"是否移动过"）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT d.region_id, d.region_name, COALESCE(c.captured_at_utc, c.received_at_utc) AS seen_at,"
                " c.time_synced, d.capture_id"
                " FROM detections d JOIN captures c ON c.id=d.capture_id"
                " WHERE d.track_id=? ORDER BY d.id ASC LIMIT ?",
                (track_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def merge_tracks(self, source_track_id: int, target_track_id: int) -> int:
        """人工确认关联：把 source 的观测并入 target，并合并原型/颜色/时间。

        旧实现只改 detections.track_id 与 source.status，target 的 prototype 仍是旧的，
        合并后新观测依旧匹配不上（缺陷 D4）。这里按 prototype_n 加权合并并 L2 归一化，
        同时合并颜色直方图、first_seen/last_seen，写 track_events 审计。
        """
        if source_track_id == target_track_id:
            return target_track_id
        with self.connect() as conn:
            source = conn.execute("SELECT * FROM tracks WHERE id=?", (source_track_id,)).fetchone()
            target = conn.execute("SELECT * FROM tracks WHERE id=?", (target_track_id,)).fetchone()
            if source is None or target is None:
                raise KeyError("track 不存在")
            conn.execute(
                "UPDATE detections SET track_id=? WHERE track_id=?",
                (target_track_id, source_track_id),
            )
            # 同一 detection 可能同时把两条轨迹列为候选；合并前先清掉会撞唯一键的重复行。
            conn.execute(
                "DELETE FROM link_candidates WHERE candidate_track_id=? AND detection_id IN"
                " (SELECT detection_id FROM link_candidates WHERE candidate_track_id=?)",
                (source_track_id, target_track_id),
            )
            conn.execute(
                "UPDATE link_candidates SET candidate_track_id=? WHERE candidate_track_id=?",
                (target_track_id, source_track_id),
            )
            conn.execute(
                "UPDATE track_views SET track_id=? WHERE track_id=?",
                (target_track_id, source_track_id),
            )
            # 身份合并必须贯穿所有业务表，避免“我的物品合并了、日志/位置仍挂在旧 ID”。
            conn.execute(
                "UPDATE position_samples SET object_id=? WHERE object_id=?",
                (target_track_id, source_track_id),
            )
            conn.execute(
                "UPDATE user_logs SET object_id=? WHERE object_id=?",
                (target_track_id, source_track_id),
            )
            conn.execute(
                "UPDATE lifecycle_events SET object_id=? WHERE object_id=?",
                (target_track_id, source_track_id),
            )
            conn.execute(
                "UPDATE ai_habit_inferences SET object_id=? WHERE object_id=?",
                (target_track_id, source_track_id),
            )
            conn.execute(
                "UPDATE memory_events SET object_id=?,"
                " dedupe_key=replace(dedupe_key, ?, ?) WHERE object_id=?",
                (target_track_id, f"{source_track_id}:", f"{target_track_id}:", source_track_id),
            )

            s_proto = (
                np.frombuffer(source["prototype"], dtype=np.float32) if source["prototype"] else None
            )
            t_proto = (
                np.frombuffer(target["prototype"], dtype=np.float32) if target["prototype"] else None
            )
            s_n = int(source["prototype_n"] or 0)
            t_n = int(target["prototype_n"] or 0)
            if s_proto is not None and t_proto is not None and s_proto.size == t_proto.size:
                total_n = max(1, s_n + t_n)
                merged = (s_proto.astype(np.float32) * s_n + t_proto.astype(np.float32) * t_n) / total_n
                norm = float(np.linalg.norm(merged))
                if norm > 0:
                    merged = merged / norm
                proto_blob = merged.tobytes()
                proto_n = total_n
            else:
                proto_blob = target["prototype"]
                proto_n = t_n

            s_hist = (
                np.frombuffer(source["color_hist"], dtype=np.float32) if source["color_hist"] else None
            )
            t_hist = (
                np.frombuffer(target["color_hist"], dtype=np.float32) if target["color_hist"] else None
            )
            if s_hist is not None and t_hist is not None and s_hist.size == t_hist.size:
                total_n = max(1, s_n + t_n)
                hist_blob = (
                    (s_hist.astype(np.float32) * s_n + t_hist.astype(np.float32) * t_n) / total_n
                ).tobytes()
            else:
                hist_blob = target["color_hist"]

            first_seen = _min_iso(source["first_seen_utc"], target["first_seen_utc"])
            last_seen = _max_iso(source["last_seen_utc"], target["last_seen_utc"])
            conn.execute(
                "UPDATE tracks SET prototype=?, color_hist=?, prototype_n=?, first_seen_utc=?,"
                " last_seen_utc=? WHERE id=?",
                (proto_blob, hist_blob, proto_n, first_seen, last_seen, target_track_id),
            )
            # 首次观察证据不可被覆盖：只在新来源更早时替换为更早的真实证据。
            s_first_at = parse_iso(source["first_seen_utc"]) if source["first_seen_utc"] else None
            t_first_at = parse_iso(target["first_seen_utc"]) if target["first_seen_utc"] else None
            if s_first_at is not None and (t_first_at is None or s_first_at < t_first_at):
                conn.execute(
                    "UPDATE tracks SET first_capture_id=?, first_detection_id=?,"
                    " first_region_id=?, first_region_name=?, first_bbox_norm=? WHERE id=?",
                    (
                        source["first_capture_id"], source["first_detection_id"],
                        source["first_region_id"], source["first_region_name"],
                        source["first_bbox_norm"], target_track_id,
                    ),
                )
            conn.execute("UPDATE tracks SET status='merged' WHERE id=?", (source_track_id,))
            conn.execute(
                "INSERT INTO track_events(track_id, kind, from_track_id, to_track_id, detail_json, created_at_utc)"
                " VALUES (?,?,?,?,?,?)",
                (
                    target_track_id, "merged", source_track_id, target_track_id,
                    json.dumps(
                        {"source_prototype_n": s_n, "target_prototype_n": t_n, "merged_prototype_n": proto_n},
                        ensure_ascii=False,
                    ),
                    utc_now_iso(),
                ),
            )
            return target_track_id

    def duplicate_track_suspects(
        self, threshold: float = 0.92, class_id: int | None = None
    ) -> list[dict]:
        """找出外观高度相似但被拆成多条 active track 的疑似重复身份（验收/UI 提示用）。

        不做自动合并：只报告证据，避免把“同款多件”错误合并。阈值应在有 GT 后校准。
        """
        with self.connect() as conn:
            if class_id is None:
                rows = conn.execute(
                    "SELECT t.id, t.class_id, t.label, t.prototype, oc.name_zh"
                    " FROM tracks t JOIN object_classes oc ON oc.id=t.class_id"
                    " WHERE t.status='active' AND t.prototype IS NOT NULL ORDER BY t.class_id, t.id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT t.id, t.class_id, t.label, t.prototype, oc.name_zh"
                    " FROM tracks t JOIN object_classes oc ON oc.id=t.class_id"
                    " WHERE t.status='active' AND t.prototype IS NOT NULL AND t.class_id=? ORDER BY t.id",
                    (class_id,),
                ).fetchall()
        by_class: dict[int, list[dict]] = {}
        for row in rows:
            by_class.setdefault(int(row["class_id"]), []).append(dict(row))
        suspects: list[dict] = []
        for cid, items in by_class.items():
            vecs = [np.frombuffer(i["prototype"], dtype=np.float32) for i in items]
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    a, b = vecs[i], vecs[j]
                    if a is None or b is None or a.size != b.size or a.size == 0:
                        continue
                    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
                    if na == 0 or nb == 0:
                        continue
                    sim = float(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))
                    if sim >= threshold:
                        suspects.append(
                            {
                                "class_zh": items[i]["name_zh"],
                                "track_a": int(items[i]["id"]),
                                "track_b": int(items[j]["id"]),
                                "label_a": items[i]["label"],
                                "label_b": items[j]["label"],
                                "similarity": round(sim, 4),
                            }
                        )
        return suspects

    # ---------------- 云端同步发件箱 ----------------
    def enqueue_cloud_event(self, capture_id: int | None, client_event_id: str, payload: dict) -> int:
        """把一条待上传观测放进本地发件箱（同一 client_event_id 幂等）。"""
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO cloud_outbox(capture_id, client_event_id, payload_json,"
                " status, attempts, created_at_utc, updated_at_utc)"
                " VALUES (?,?,?,'pending',0,?,?)",
                (capture_id, client_event_id, json.dumps(payload, ensure_ascii=False), now, now),
            )
            if cur.rowcount == 0:
                row = conn.execute(
                    "SELECT id FROM cloud_outbox WHERE client_event_id=?", (client_event_id,)
                ).fetchone()
                return int(row["id"]) if row else 0
            return int(cur.lastrowid)

    def pending_cloud_events(self, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM cloud_outbox WHERE status IN ('pending', 'failed')"
                " ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item.pop("payload_json"))
            except (TypeError, ValueError):
                item["payload"] = None
            out.append(item)
        return out

    def mark_cloud_event(self, event_id: int, status: str, error: str | None = None) -> None:
        if status not in {"sent", "failed", "pending"}:
            raise ValueError(f"非法云端发件状态: {status}")
        with self.connect() as conn:
            conn.execute(
                "UPDATE cloud_outbox SET status=?, attempts=attempts+1, last_error=?, updated_at_utc=?"
                " WHERE id=?",
                (status, error, utc_now_iso(), event_id),
            )

    def cloud_outbox_stats(self) -> dict:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM cloud_outbox GROUP BY status"
            ).fetchall()
            last = conn.execute(
                "SELECT last_error FROM cloud_outbox WHERE last_error IS NOT NULL"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
        counts = {str(r["status"]): int(r["n"]) for r in rows}
        return {
            "pending": counts.get("pending", 0),
            "failed": counts.get("failed", 0),
            "sent": counts.get("sent", 0),
            "last_error": last["last_error"] if last else None,
        }

    # ---------------- 今日摘要 ----------------
    def summary_received_between(self, start_utc: str, end_utc: str) -> dict:
        """按“入库时间 received_at_utc”统计某窗口的观察活动（用于首页“今天”）。

        口径说明：这是“今天入库/处理了什么”，不等于“物品在今天被真实看到”；
        回放演示数据的 captured_at 可能是旧时间，因此 window_kind=received 必须
        在 API/UI 中如实标注，避免把推断说成实时观察。
        """
        with self.connect() as conn:
            captures = conn.execute(
                "SELECT COUNT(*) AS n FROM captures WHERE received_at_utc >= ? AND received_at_utc < ?",
                (start_utc, end_utc),
            ).fetchone()["n"]
            detections = conn.execute(
                "SELECT COUNT(*) AS n FROM detections d JOIN captures c ON c.id=d.capture_id"
                " WHERE c.received_at_utc >= ? AND c.received_at_utc < ?",
                (start_utc, end_utc),
            ).fetchone()["n"]
            items_seen = conn.execute(
                "SELECT COUNT(DISTINCT d.track_id) AS n FROM detections d"
                " JOIN captures c ON c.id=d.capture_id"
                " WHERE c.received_at_utc >= ? AND c.received_at_utc < ? AND d.track_id IS NOT NULL",
                (start_utc, end_utc),
            ).fetchone()["n"]
            new_items = conn.execute(
                "SELECT COUNT(*) AS n FROM tracks WHERE created_at_utc >= ? AND created_at_utc < ?",
                (start_utc, end_utc),
            ).fetchone()["n"]
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM pending_links WHERE status='pending'"
            ).fetchone()["n"]
            last = conn.execute(
                "SELECT id FROM captures WHERE received_at_utc >= ? AND received_at_utc < ?"
                " ORDER BY received_at_utc DESC, id DESC LIMIT 1",
                (start_utc, end_utc),
            ).fetchone()
            latest_rows = conn.execute(
                "SELECT t.id AS track_id, t.label, t.color, t.status, oc.name_zh,"
                " MAX(d.id) AS last_detection_id"
                " FROM detections d JOIN tracks t ON t.id=d.track_id"
                " JOIN object_classes oc ON oc.id=t.class_id"
                " JOIN captures c ON c.id=d.capture_id"
                " WHERE c.received_at_utc >= ? AND c.received_at_utc < ? AND d.track_id IS NOT NULL"
                " GROUP BY t.id ORDER BY MAX(d.id) DESC LIMIT 3",
                (start_utc, end_utc),
            ).fetchall()
            event_rows = conn.execute(
                "SELECT e.id, e.kind, e.created_at_utc, e.track_id, oc.name_zh, t.label"
                " FROM track_events e"
                " LEFT JOIN tracks t ON t.id=e.track_id"
                " LEFT JOIN object_classes oc ON oc.id=t.class_id"
                " WHERE e.created_at_utc >= ? AND e.created_at_utc < ?"
                " ORDER BY e.id DESC LIMIT 5",
                (start_utc, end_utc),
            ).fetchall()
        latest_items = []
        for row in latest_rows:
            det = None
            with self.connect() as conn:
                det = conn.execute(
                    "SELECT d.id, d.capture_id, d.conf, d.link_status, d.region_name,"
                    " d.captured_at_utc, c.captured_at_local, d.crop_path,"
                    " c.source_kind, c.time_synced"
                    " FROM detections d JOIN captures c ON c.id=d.capture_id WHERE d.id=?",
                    (row["last_detection_id"],),
                ).fetchone()
            latest_items.append(
                {
                    "track_id": int(row["track_id"]),
                    "label": row["label"] or row["name_zh"],
                    "class_zh": row["name_zh"],
                    "status": row["status"],
                    "last_detection_id": int(row["last_detection_id"]),
                    "confidence": det["conf"] if det else None,
                    "link_status": det["link_status"] if det else None,
                    "time_local": det["captured_at_local"] if det else None,
                    "time_synced": bool(det["time_synced"]) if det else False,
                    "source_kind": (det["source_kind"] if det else None) or "unknown",
                    "crop_url": f"/api/detections/{row['last_detection_id']}/crop",
                }
            )
        return {
            "captures": int(captures),
            "detections": int(detections),
            "items_seen": int(items_seen),
            "new_items": int(new_items),
            "pending_links": int(pending),
            "last_capture_id": int(last["id"]) if last else None,
            "latest_items": latest_items,
            "recent_events": [
                {
                    "id": int(r["id"]),
                    "kind": r["kind"],
                    "track_id": r["track_id"],
                    "label": r["label"] or r["name_zh"],
                    "class_zh": r["name_zh"],
                    "created_at_utc": r["created_at_utc"],
                }
                for r in event_rows
            ],
        }

    # ---------------- 查询日志 / 反馈 / 统计 ----------------
    def log_query(
        self, raw_text: str, plan: dict, parser: str, result_count: int, answer: str, latency_ms: int
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO query_log(raw_text, plan_json, parser, result_count, answer, latency_ms, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?)",
                (raw_text, json.dumps(plan, ensure_ascii=False), parser, result_count, answer, latency_ms, utc_now_iso()),
            )
            return int(cur.lastrowid)

    def add_feedback(self, detection_id: int | None, track_id: int | None, action: str, payload: dict | None = None) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO feedback(detection_id, track_id, action, payload, created_at_utc)"
                " VALUES (?,?,?,?,?)",
                (detection_id, track_id, action, json.dumps(payload or {}, ensure_ascii=False), utc_now_iso()),
            )
            return int(cur.lastrowid)

    def recent_queries(self, limit: int = 10) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM query_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 端到端验收运行 ----------------
    def create_acceptance_run(self, mode: str, source_kind: str, source_ref: str | None) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO acceptance_runs(mode, source_kind, source_ref, started_at_utc, status)"
                " VALUES (?,?,?,?, 'running')",
                (mode, source_kind, source_ref, utc_now_iso()),
            )
            return int(cur.lastrowid)

    def get_acceptance_run(self, run_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM acceptance_runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def latest_acceptance_run(self) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM acceptance_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def active_acceptance_run(self) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM acceptance_runs WHERE status='running' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def finish_acceptance_run(self, run_id: int, summary: dict) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE acceptance_runs SET status='finished', finished_at_utc=?, summary_json=? WHERE id=?",
                (utc_now_iso(), json.dumps(summary, ensure_ascii=False), run_id),
            )

    def add_acceptance_event(
        self,
        run_id: int,
        kind: str,
        ok: bool,
        *,
        source_kind: str | None = None,
        detail: dict | None = None,
        capture_id: int | None = None,
        query_log_id: int | None = None,
        latency_ms: int | None = None,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO acceptance_events(run_id, kind, ok, source_kind, detail_json,"
                " capture_id, query_log_id, latency_ms, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    kind,
                    int(ok),
                    source_kind,
                    json.dumps(detail or {}, ensure_ascii=False),
                    capture_id,
                    query_log_id,
                    latency_ms,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def acceptance_events(self, run_id: int) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM acceptance_events WHERE run_id=? ORDER BY id ASC", (run_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def captures_for_run(self, run_id: int) -> list[dict]:
        """本轮验收实际成功关联的抓拍（按事件顺序去重）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT c.* FROM captures c WHERE c.id IN ("
                " SELECT capture_id FROM acceptance_events"
                " WHERE run_id=? AND kind='capture' AND capture_id IS NOT NULL"
                ") ORDER BY c.id ASC",
                (run_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self.connect() as conn:
            captures = conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"]
            detections = conn.execute("SELECT COUNT(*) AS n FROM detections").fetchone()["n"]
            tracks = conn.execute("SELECT COUNT(*) AS n FROM tracks WHERE status='active'").fetchone()["n"]
            ambiguous = conn.execute(
                "SELECT COUNT(*) AS n FROM detections WHERE link_status='ambiguous'"
            ).fetchone()["n"]
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM pending_links WHERE status='pending'"
            ).fetchone()["n"]
            last = conn.execute(
                "SELECT COALESCE(captured_at_utc, received_at_utc) AS t FROM captures ORDER BY id DESC LIMIT 1"
            ).fetchone()
            unsynced = conn.execute(
                "SELECT COUNT(*) AS n FROM captures WHERE time_synced=0"
            ).fetchone()["n"]
            source_rows = conn.execute(
                "SELECT COALESCE(NULLIF(source_kind, ''), 'unknown') AS k, COUNT(*) AS n"
                " FROM captures GROUP BY k"
            ).fetchall()
        return {
            "captures": int(captures),
            "detections": int(detections),
            "active_tracks": int(tracks),
            "ambiguous_links": int(ambiguous),
            "pending_links": int(pending),
            "unsynced_captures": int(unsynced),
            "last_capture_at": last["t"] if last else None,
            "captures_by_source": {str(r["k"]): int(r["n"]) for r in source_rows},
        }

    def class_counts(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT oc.name_zh, t.status, COUNT(*) AS n FROM tracks t"
                " JOIN object_classes oc ON oc.id=t.class_id GROUP BY oc.name_zh, t.status"
            ).fetchall()
        return [dict(r) for r in rows]