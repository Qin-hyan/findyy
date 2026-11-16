"""长期移动事件（阶段 C）。

只处理“已确认的身份观测”（pipeline 中 matched/manual）→ 判断位置是否变化 →
创建 `memory_events` 并更新 `tracks` 最小长期状态摘要。

语义：300 天是同一物品“上一次确认移动 → 本次确认移动”的间隔，由后端计算，
不交给 VLM，也不使用接收时间冒充观测时间。
"""

from __future__ import annotations

import math
from datetime import timedelta
from pathlib import Path
from typing import Any

from .config import Config
from .db import Database
from .util import parse_iso, to_iso, utc_now, utc_now_iso


class MemoryEventTracker:
    def __init__(self, db: Database, cfg: Config | None = None):
        self.db = db
        self.cfg = cfg

    # ---------------- 状态写入 ----------------
    def _threshold_days(self) -> float:
        return float(self.cfg.memory.long_gap_threshold_days) if self.cfg else 180.0

    def _log_window_days(self) -> float:
        return float(self.cfg.memory.log_link_window_days) if self.cfg else 14.0

    def on_confirmed_observation(
        self,
        *,
        object_id: int,
        detection_id: int | None,
        capture_id: int | None,
        region_id: int | None,
        region_name: str | None,
        observed_at_utc: str | None,
        confidence: float | None = None,
    ) -> dict[str, Any] | None:
        """记录一次“已确认”的观测；位置变化时创建移动事件。

        返回新建事件的 dict；不满足条件（时间异常/同位置/重复）返回 None。
        """
        if not observed_at_utc:
            # 时间不可信：只更新证据引用不生成事件，避免用接收时间冒充观测时间
            self._update_seen(
                object_id, detection_id, region_id, region_name, seen_at=None
            )
            return None
        observed = parse_iso(observed_at_utc)
        if observed is None:
            return None
        track = self.db.get_track(int(object_id))
        if track is None:
            return None
        last_seen = parse_iso(track.get("last_confirmed_seen_at"))
        if last_seen is not None and observed < last_seen:
            return None  # 时间异常/乱序：不生成事件

        last_region = track.get("last_confirmed_region_id")
        if last_region is None and track.get("last_seen_location") is None:
            # 首次确认：建立 baseline，不算“移动”
            self._update_seen(object_id, detection_id, region_id, region_name, observed_at_utc)
            return None
        if region_id is not None and last_region is not None and int(region_id) == int(last_region):
            self._update_seen(object_id, detection_id, region_id, region_name, observed_at_utc)
            return None
        if region_id is None and region_name is not None and region_name == track.get("last_seen_location"):
            self._update_seen(object_id, detection_id, region_id, region_name, observed_at_utc)
            return None
        if region_id is None and region_name is None:
            self._update_seen(object_id, detection_id, region_id, region_name, observed_at_utc)
            return None

        previous = self._previous_move(object_id)
        previous_at = parse_iso(previous["moved_at_utc"]) if previous else None
        gap_days = None
        if previous_at is not None:
            gap_days = (observed - previous_at).total_seconds() / 86400.0
            if gap_days < 0:
                return None
        dedupe_key = f"{int(object_id)}:{detection_id}" if detection_id is not None else (
            f"{int(object_id)}:{observed_at_utc}:{region_id or region_name}"
        )
        now = utc_now_iso()
        with self.db.connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO memory_events(object_id, kind, from_region_id, from_region_name,"
                " to_region_id, to_region_name, previous_event_id, moved_at_utc, confirmed_at_utc,"
                " gap_days, evidence_detection_id, evidence_capture_id, confidence, status,"
                " dedupe_key, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'active',?,?)",
                (
                    int(object_id),
                    "move",
                    track.get("last_confirmed_region_id"),
                    track.get("last_seen_location"),
                    region_id,
                    region_name,
                    int(previous["id"]) if previous else None,
                    observed_at_utc,
                    now,
                    round(gap_days, 3) if gap_days is not None else None,
                    detection_id,
                    capture_id,
                    confidence,
                    dedupe_key,
                    now,
                ),
            )
            event_id = int(cur.lastrowid) if cur.rowcount else None
            if event_id is None:
                return None
            conn.execute(
                "UPDATE tracks SET last_confirmed_seen_at=?, last_seen_location=?,"
                " last_seen_evidence_id=?, last_confirmed_region_id=?,"
                " last_confirmed_move_at=?, last_confirmed_move_location=?,"
                " last_confirmed_move_event_id=? WHERE id=?",
                (
                    observed_at_utc,
                    region_name,
                    detection_id,
                    region_id,
                    observed_at_utc,
                    region_name,
                    event_id,
                    int(object_id),
                ),
            )
        return self.get_event(event_id)

    def _update_seen(
        self,
        object_id: int,
        detection_id: int | None,
        region_id: int | None,
        region_name: str | None,
        seen_at: str | None,
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE tracks SET"
                " last_confirmed_seen_at=COALESCE(?, last_confirmed_seen_at),"
                " last_seen_location=COALESCE(?, last_seen_location),"
                " last_seen_evidence_id=COALESCE(?, last_seen_evidence_id),"
                " last_confirmed_region_id=COALESCE(?, last_confirmed_region_id)"
                " WHERE id=?",
                (seen_at, region_name, detection_id, region_id, int(object_id)),
            )

    def _previous_move(self, object_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM memory_events WHERE object_id=? ORDER BY moved_at_utc DESC, id DESC LIMIT 1",
                (int(object_id),),
            ).fetchone()
        return dict(row) if row else None

    # ---------------- 读取 ----------------
    def get_event(self, event_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT e.*, t.label, t.class_id, oc.name_zh,"
                " d.crop_path AS evidence_crop_path, c.captured_at_local"
                " FROM memory_events e"
                " JOIN tracks t ON t.id=e.object_id"
                " JOIN object_classes oc ON oc.id=t.class_id"
                " LEFT JOIN detections d ON d.id=e.evidence_detection_id"
                " LEFT JOIN captures c ON c.id=e.evidence_capture_id"
                " WHERE e.id=?",
                (int(event_id),),
            ).fetchone()
        return self._event_view(row) if row else None

    def list_events(
        self,
        *,
        limit: int = 30,
        object_id: int | None = None,
        min_gap_days: float | None = None,
        status: str | None = "active",
    ) -> list[dict]:
        where: list[str] = []
        params: list[Any] = []
        if object_id is not None:
            where.append("e.object_id=?")
            params.append(int(object_id))
        if min_gap_days is not None:
            where.append("e.gap_days >= ?")
            params.append(float(min_gap_days))
        if status is not None:
            where.append("e.status=?")
            params.append(status)
        sql = (
            "SELECT e.*, t.label, t.class_id, oc.name_zh, d.crop_path AS evidence_crop_path,"
            " c.captured_at_local"
            " FROM memory_events e"
            " JOIN tracks t ON t.id=e.object_id"
            " JOIN object_classes oc ON oc.id=t.class_id"
            " LEFT JOIN detections d ON d.id=e.evidence_detection_id"
            " LEFT JOIN captures c ON c.id=e.evidence_capture_id"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY e.moved_at_utc DESC, e.id DESC LIMIT ?"
        params.append(int(limit))
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._event_view(r) for r in rows]

    def long_term_events(self, limit: int = 10, threshold_days: float | None = None) -> list[dict]:
        threshold = self._threshold_days() if threshold_days is None else threshold_days
        events = self.list_events(limit=limit, min_gap_days=threshold, status="active")
        for event in events:
            event["preview_logs"] = self._nearby_logs(event, limit=1, preview_only=True)
        return events

    def mark_seen(self, event_id: int) -> dict | None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE memory_events SET seen_at_utc=? WHERE id=? AND seen_at_utc IS NULL",
                (utc_now_iso(), int(event_id)),
            )
        return self.get_event(event_id)

    def dismiss_event(self, event_id: int) -> dict | None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE memory_events SET status='dismissed', dismissed_at_utc=? WHERE id=?",
                (utc_now_iso(), int(event_id)),
            )
        return self.get_event(event_id)

    def event_detail(self, event_id: int) -> dict | None:
        event = self.get_event(event_id)
        if event is None:
            return None
        event["related_logs"] = self._nearby_logs(event, limit=10)
        return event

    # ---------------- 日志关联 ----------------
    def _nearby_logs(self, event: dict, limit: int = 5, preview_only: bool = False) -> list[dict]:
        """返回明确关联日志 + “与上次移动时间接近”的候选日志，分别标注 link_kind。"""
        object_id = int(event["object_id"])
        current_id = int(event["id"])
        previous_id = event.get("previous_event_id")
        with self.db.connect() as conn:
            explicit = conn.execute(
                "SELECT * FROM user_logs WHERE object_id=? AND deleted_at_utc IS NULL"
                " AND related_event_id IN (?, ?) ORDER BY created_at_utc DESC LIMIT ?",
                (object_id, current_id, previous_id, limit),
            ).fetchall()
        explicit_ids = {int(r["id"]) for r in explicit}
        results = [
            {**dict(r), "link_kind": "related_event", "link_note": "用户明确关联到该移动事件"}
            for r in explicit
        ]
        previous = None
        if previous_id is not None:
            with self.db.connect() as conn:
                previous = conn.execute(
                    "SELECT moved_at_utc FROM memory_events WHERE id=?", (int(previous_id),)
                ).fetchone()
        near_time = previous["moved_at_utc"] if previous else None
        if near_time:
            center = parse_iso(near_time)
            if center is not None:
                window = self._log_window_days()
                start = to_iso(center - timedelta(days=window))
                end = to_iso(center + timedelta(days=window))
                with self.db.connect() as conn:
                    rows = conn.execute(
                        "SELECT * FROM user_logs WHERE object_id=? AND deleted_at_utc IS NULL"
                        " AND created_at_utc >= ? AND created_at_utc <= ?"
                        " ORDER BY created_at_utc DESC LIMIT ?",
                        (object_id, start, end, limit),
                    ).fetchall()
                for row in rows:
                    if int(row["id"]) in explicit_ids:
                        continue
                    results.append(
                        {
                            **dict(row),
                            "link_kind": "time_window_near_previous_move",
                            "link_note": "仅创建时间接近上一次移动，未确认与该次移动的关系",
                        }
                    )
        if preview_only:
            return results[:1]
        return results[:limit]

    # ---------------- 视图辅助 ----------------
    def _event_view(self, row: Any) -> dict:
        item = dict(row)
        crop_path = item.pop("evidence_crop_path", None)
        item["evidence_crop_path"] = crop_path
        item["object_label"] = item.get("label") or item.get("name_zh") or f"物品 #{item['object_id']}"
        item["class_zh"] = item.get("name_zh")
        item["is_long_term"] = (
            item.get("gap_days") is not None
            and float(item.get("gap_days") or 0) >= self._threshold_days()
        )
        item["gap_days"] = round(float(item["gap_days"]), 2) if item.get("gap_days") is not None else None
        return item


def _safe_float(value: Any) -> float | None:
    try:
        f = float(value)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None
