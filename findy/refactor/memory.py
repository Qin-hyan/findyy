"""Memory Engine v8.

All facts are derived from observations linked to an Object.  Unknown region
is represented as ``None``/``未知``; this module never invents "desk left" or
"room corner" from a bbox.
"""

from __future__ import annotations

import json

from ..config import Config
from ..db import Database
from ..util import utc_now_iso
from .store import V8Store


class V8MemoryEngine:
    def __init__(self, cfg: Config, db: Database):
        self.cfg = cfg
        self.db = db
        self.store = V8Store(db)

    def refresh_object(self, object_uid: str) -> dict | None:
        observations = self.store.list_observations(object_uid=object_uid, limit=2000)
        if not observations:
            self.store.refresh_object_summary(object_uid)
            return None
        ordered = sorted(
            observations,
            key=lambda o: (o.get("observed_at_utc") or o.get("created_at_utc") or "", o.get("id") or 0),
        )
        # 只在最近两次“位置已知”的观察之间生成移动；未知位置不生成。
        known = [o for o in ordered if o.get("region_name") or o.get("region_id")]
        if len(known) >= 2:
            previous, current = known[-2], known[-1]
            if (previous.get("region_name") or previous.get("region_id")) != (
                current.get("region_name") or current.get("region_id")
            ):
                self._insert_move(object_uid, previous, current)
        self.store.refresh_object_summary(object_uid)
        return self.summary(object_uid)

    def _insert_move(self, object_uid: str, previous: dict, current: dict) -> None:
        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM object_moves WHERE object_uid=? AND from_observation_uid=?"
                " AND to_observation_uid=? LIMIT 1",
                (object_uid, previous["observation_uid"], current["observation_uid"]),
            ).fetchone()
            if exists:
                return
            conn.execute(
                "INSERT INTO object_moves(object_uid, from_observation_uid, to_observation_uid,"
                " from_region_name, to_region_name, moved_at_utc, confidence, evidence_json, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    object_uid, previous["observation_uid"], current["observation_uid"],
                    previous.get("region_name"), current.get("region_name"),
                    current.get("observed_at_utc") or current.get("created_at_utc"),
                    current.get("confidence"),
                    json.dumps(
                        {
                            "from_capture_id": previous.get("capture_id"),
                            "to_capture_id": current.get("capture_id"),
                            "from_bbox": previous.get("bbox_norm"),
                            "to_bbox": current.get("bbox_norm"),
                        },
                        ensure_ascii=False,
                    ),
                    utc_now_iso(),
                ),
            )

    def summary(self, object_uid: str) -> dict | None:
        obj = self.store.get_object(object_uid)
        if obj is None:
            return None
        observations = self.store.list_observations(object_uid=object_uid, limit=2000)
        ordered = sorted(
            observations,
            key=lambda o: (o.get("observed_at_utc") or o.get("created_at_utc") or "", o.get("id") or 0),
        )
        last = ordered[-1] if ordered else None
        first = ordered[0] if ordered else None
        with self.db.connect() as conn:
            moves = [dict(r) for r in conn.execute(
                "SELECT * FROM object_moves WHERE object_uid=? ORDER BY moved_at_utc ASC, id ASC",
                (object_uid,),
            ).fetchall()]
            event_count = conn.execute(
                "SELECT COUNT(*) AS n FROM identity_events WHERE object_uid=?", (object_uid,)
            ).fetchone()["n"]
        return {
            "object": obj,
            "first_observation": first,
            "last_observation": last,
            "observation_count": len(ordered),
            "last_seen_at_utc": last.get("observed_at_utc") if last else None,
            "last_seen_region": last.get("region_name") if last else None,
            "last_seen_image": last.get("image_path") if last else None,
            "last_seen_evidence": (
                {
                    "observation_uid": last["observation_uid"],
                    "capture_id": last["capture_id"],
                    "image_path": last.get("image_path"),
                    "bbox_norm": last.get("bbox_norm"),
                }
                if last else None
            ),
            # 物品档案（用户定义）：第一次出现在哪、一共移动几次、最近三次回忆帧
            "first_seen_at_utc": first.get("observed_at_utc") if first else None,
            "first_seen_region": first.get("region_name") if first else None,
            "first_seen_evidence": (
                {
                    "observation_uid": first["observation_uid"],
                    "capture_id": first.get("capture_id"),
                    "image_path": first.get("image_path"),
                    "bbox_norm": first.get("bbox_norm"),
                }
                if first else None
            ),
            "recent_frames": [
                {
                    "observation_uid": o.get("observation_uid"),
                    "observed_at_utc": o.get("observed_at_utc"),
                    "region_name": o.get("region_name"),
                    "capture_id": o.get("capture_id"),
                    "bbox_norm": o.get("bbox_norm"),
                    "confidence": o.get("confidence"),
                }
                for o in ordered[-3:][::-1]
            ],
            "moves": moves,
            "move_count": len(moves),
            "event_count": int(event_count or 0),
            "position_unknown": bool(last is None or not last.get("region_name")),
            "note": "位置仅来自区域配置或明确的 Observation 证据；无区域时标记为未知",
        }

    def list_summaries(self, *, limit: int = 200, status: str = "ACTIVE") -> list[dict]:
        objects = self.store.list_objects(status=status, limit=limit)
        out = []
        for obj in objects:
            summary = self.summary(obj["object_uid"])
            if summary:
                out.append(summary)
        return out
