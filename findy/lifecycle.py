"""物品生命周期、观察记录聚合与习惯统计基础。

关键原则：
- 原始观察事件 = ``detections``（已有）：时间、检测框、置信度、位置、截图、来源齐备。
- 首见证据 = ``tracks.first_*``：首次写入后永不覆盖。
- 移动事件 = ``memory_events``：只由已确认身份、稳定语义位置变化触发。
- 生命周期 = ``tracks.lifecycle_status``，与移动状态分开；
  失效必须同时满足时间、有效观察机会数量、机会覆盖天数与近期机会间隔。
- 习惯统计只使用“有效观察区间”，不把连续帧数直接当停留时长。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from .config import Config
from .db import Database
from .util import parse_iso, to_iso, utc_now, utc_now_iso


class LifecycleManager:
    def __init__(self, db: Database, cfg: Config | None = None):
        self.db = db
        self.cfg = cfg

    # ---------------- 失效判定 ----------------
    def _inactive_days(self) -> float:
        return float(self.cfg.lifecycle.inactive_days) if self.cfg else 7.0

    def _sources(self) -> list[str] | None:
        return list(self.cfg.lifecycle.valid_sources) if self.cfg else None

    def evidence_for(self, track: dict, now: datetime | None = None) -> dict:
        """计算“若现在判定失效”所依据的真实机会证据，不写库。"""
        now = now or utc_now()
        last_seen = parse_iso(
            track.get("last_confirmed_seen_at")
            or track.get("last_seen_utc")
            or track.get("first_seen_utc")
        )
        if last_seen is None:
            return {
                "eligible": False,
                "reason": "没有可信的最后确认时间",
                "elapsed_days": None,
                "valid_opportunities": 0,
                "covered_days": 0,
            }
        start_iso = to_iso(last_seen)
        end_iso = to_iso(now)
        stats = self.db.opportunity_stats(start_iso, end_iso, self._sources())
        elapsed_days = (now - last_seen).total_seconds() / 86400.0
        last_opp = parse_iso(stats.get("last_opportunity_at"))
        gap_hours = (now - last_opp).total_seconds() / 3600.0 if last_opp else None
        min_opps = int(self.cfg.lifecycle.min_valid_opportunities) if self.cfg else 12
        min_days = float(self.cfg.lifecycle.min_coverage_days) if self.cfg else 5.0
        max_gap = float(self.cfg.lifecycle.max_opportunity_gap_hours) if self.cfg else 36.0
        reasons: list[str] = []
        if elapsed_days <= self._inactive_days():
            reasons.append("未超过失效时间阈值")
        if stats["valid_opportunities"] < min_opps:
            reasons.append("有效观察机会不足")
        if stats["covered_days"] < min_days:
            reasons.append("有效观察覆盖天数不足")
        if gap_hours is None or gap_hours > max_gap:
            reasons.append("最近没有足够新的有效观察机会（设备离线/遮挡/故障期间不判失效）")
        return {
            "eligible": not reasons,
            "reason": "；".join(reasons) if reasons else "满足失效条件",
            "elapsed_days": round(elapsed_days, 2),
            "valid_opportunities": stats["valid_opportunities"],
            "covered_days": stats["covered_days"],
            "first_opportunity_at": stats.get("first_opportunity_at"),
            "last_opportunity_at": stats.get("last_opportunity_at"),
            "last_opportunity_gap_hours": round(gap_hours, 2) if gap_hours is not None else None,
            "thresholds": {
                "inactive_days": self._inactive_days(),
                "min_valid_opportunities": min_opps,
                "min_coverage_days": min_days,
                "max_opportunity_gap_hours": max_gap,
            },
        }

    def refresh(self, now: datetime | None = None) -> dict:
        """把满足条件的 ACTIVE 物品标为 INACTIVE；返回真实判定证据。"""
        now = now or utc_now()
        now_iso = to_iso(now)
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT t.*, oc.name_zh FROM tracks t"
                " JOIN object_classes oc ON oc.id=t.class_id"
                " WHERE t.status='active' AND t.lifecycle_status='ACTIVE'"
                " AND COALESCE(t.last_confirmed_seen_at, t.last_seen_utc, t.first_seen_utc) IS NOT NULL"
            ).fetchall()
        changed: list[dict] = []
        for row in rows:
            track = dict(row)
            evidence = self.evidence_for(track, now)
            if not evidence["eligible"]:
                continue
            self.db.set_lifecycle_status(int(track["id"]), "INACTIVE", now_iso)
            self.db.add_lifecycle_event(
                object_id=int(track["id"]),
                kind="became_inactive",
                from_status="ACTIVE",
                to_status="INACTIVE",
                event_at_utc=now_iso,
                detail={
                    "last_confirmed_seen_at": track.get("last_confirmed_seen_at")
                    or track.get("last_seen_utc"),
                    **evidence,
                },
            )
            changed.append(
                {
                    "object_id": int(track["id"]),
                    "label": track.get("label") or track.get("name_zh"),
                    "evidence": evidence,
                }
            )
        return {"changed": changed, "checked": len(rows), "at_utc": now_iso}

    def mark_reappeared(
        self,
        *,
        object_id: int,
        detection_id: int | None,
        capture_id: int | None,
        observed_at_utc: str | None,
        confidence: float | None = None,
    ) -> dict | None:
        """已失效物品被确认重新看到：恢复 ACTIVE，保留首次证据与全部历史。"""
        track = self.db.get_track(int(object_id))
        if track is None or track.get("lifecycle_status") != "INACTIVE":
            return None
        at = observed_at_utc or utc_now_iso()
        self.db.set_lifecycle_status(int(object_id), "ACTIVE", at)
        self.db.add_lifecycle_event(
            object_id=int(object_id),
            kind="reappeared",
            from_status="INACTIVE",
            to_status="ACTIVE",
            event_at_utc=at,
            evidence_detection_id=detection_id,
            evidence_capture_id=capture_id,
            detail={"confidence": confidence, "first_seen_utc": track.get("first_seen_utc")},
        )
        return self.db.lifecycle_events(int(object_id), limit=1)[0]

    # ---------------- 观察 / 移动视图 ----------------
    def _observation_view(self, detection_id: int | None) -> dict | None:
        if not detection_id:
            return None
        det = self.db.get_detection(int(detection_id))
        if det is None:
            return None
        cap = self.db.get_capture(int(det["capture_id"])) or {}
        bbox = [float(v) for v in str(det.get("bbox_norm") or "0,0,1,1").split(",")]
        return {
            "detection_id": int(det["id"]),
            "capture_id": int(det["capture_id"]),
            "class_zh": det.get("name_zh"),
            "confidence": det.get("conf"),
            "bbox_norm": bbox,
            "region": det.get("region_name"),
            "captured_at_utc": det.get("captured_at_utc") or cap.get("captured_at_utc"),
            "captured_at_local": cap.get("captured_at_local"),
            "time_synced": bool(det.get("captured_at_utc") or cap.get("time_synced")),
            "source_kind": cap.get("source_kind") or "unknown",
            "image_url": f"/api/captures/{det['capture_id']}/image",
            "crop_url": f"/api/detections/{det['id']}/crop",
        }

    def _latest_detection_id(self, object_id: int) -> int | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT d.id FROM detections d JOIN captures c ON c.id=d.capture_id"
                " WHERE d.track_id=?"
                " ORDER BY COALESCE(d.captured_at_utc, c.captured_at_utc, c.received_at_utc) DESC,"
                " d.id DESC LIMIT 1",
                (int(object_id),),
            ).fetchone()
        return int(row["id"]) if row else None

    def object_history(self, object_id: int, move_limit: int = 50) -> dict | None:
        track = self.db.get_track(int(object_id))
        if track is None:
            return None
        first = self._observation_view(track.get("first_detection_id"))
        if first is None:
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT id FROM detections WHERE track_id=?"
                    " ORDER BY COALESCE(captured_at_utc, created_at_utc) ASC, id ASC LIMIT 1",
                    (int(object_id),),
                ).fetchone()
            first = self._observation_view(int(row["id"])) if row else None
        last = self._observation_view(self._latest_detection_id(int(object_id)))
        all_moves = self.db_moves(int(object_id), limit=1000)
        recent = all_moves[: max(1, int(move_limit))]
        move_count = len(all_moves)
        lifecycle = track.get("lifecycle_status") or "ACTIVE"
        if lifecycle == "INACTIVE":
            case = "inactive"
        elif move_count == 0:
            case = "never_moved"
        else:
            case = "moved_stable"
        return {
            "object_id": int(object_id),
            "object_uid": track.get("object_uid"),
            "label": track.get("label") or track.get("name_zh"),
            "class_zh": track.get("name_zh"),
            "color": track.get("color"),
            "lifecycle_status": lifecycle,
            "movement_status": track.get("movement_status") or "UNKNOWN",
            "case": case,
            "first_observation": first,
            "last_observation": last,
            "move_count": move_count,
            "last_move": all_moves[0] if all_moves else None,
            "moves": recent,
            "moves_truncated": move_count > len(recent),
            "sightings": self.db.track_sighting_count(int(object_id)),
            "lifecycle_events": self.db.lifecycle_events(int(object_id), limit=10),
            "created_at_utc": track.get("created_at_utc"),
        }

    def db_moves(self, object_id: int, limit: int = 50) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_events WHERE object_id=?"
                " ORDER BY moved_at_utc DESC, id DESC LIMIT ?",
                (int(object_id), int(limit)),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            det_id = item.get("evidence_detection_id")
            cap_id = item.get("evidence_capture_id")
            item["image_url"] = f"/api/captures/{cap_id}/image" if cap_id else None
            item["crop_url"] = f"/api/detections/{det_id}/crop" if det_id else None
            out.append(item)
        return out

    def grouped_objects(self, *, move_limit: int = 3, limit: int = 100) -> dict:
        """最近观察页下方：按 Object ID 聚合，而不是按摄像头帧排列。"""
        if self.cfg and getattr(self.cfg.lifecycle, "refresh_on_read", True):
            self.refresh()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT t.id, COALESCE(t.last_confirmed_seen_at, t.last_seen_utc, t.first_seen_utc)"
                " AS last_at FROM tracks t"
                " WHERE t.status='active' AND EXISTS ("
                "   SELECT 1 FROM detections d WHERE d.track_id=t.id"
                " ) ORDER BY last_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        items = [self.object_history(int(r["id"]), move_limit=move_limit) for r in rows]
        items = [i for i in items if i]
        # 失效物品排前，提醒用户；其余按最后观察时间。
        items.sort(
            key=lambda i: (
                0 if i["lifecycle_status"] == "INACTIVE" else 1,
                -(parse_iso(
                    (i.get("last_observation") or {}).get("captured_at_utc")
                    or (i.get("first_observation") or {}).get("captured_at_utc")
                    or ""
                ) or datetime.min.replace(tzinfo=utc_now().tzinfo)).timestamp(),
            )
        )
        pending = len(self.db.list_pending_links(status="pending"))
        return {
            "items": items,
            "pending_identity_count": pending,
            "groups_note": "按物品身份聚合；同一位置重复观察不会生成移动记录",
        }

    # ---------------- 习惯统计（真实观察区间） ----------------
    def habit_stats(
        self,
        object_id: int,
        *,
        session_gap_minutes: float = 10.0,
        min_session_seconds: float = 30.0,
    ) -> dict:
        """按有效观察会话估算停留，不把每秒重复帧数当停留时长。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT d.id, d.region_id, d.region_name,"
                " COALESCE(d.captured_at_utc, c.captured_at_utc, c.received_at_utc) AS at"
                " FROM detections d JOIN captures c ON c.id=d.capture_id"
                " WHERE d.track_id=? AND d.captured_at_utc IS NOT NULL"
                " ORDER BY at ASC, d.id ASC",
                (int(object_id),),
            ).fetchall()
            move_count = conn.execute(
                "SELECT COUNT(*) AS n FROM memory_events WHERE object_id=?", (int(object_id),)
            ).fetchone()["n"]
        observations = [dict(r) for r in rows if parse_iso(r["at"])]
        gap = timedelta(minutes=max(1.0, float(session_gap_minutes)))
        sessions: list[dict] = []
        current: dict | None = None
        for obs in observations:
            at = parse_iso(obs["at"])
            region = obs.get("region_name") or "未分区"
            if (
                current is None
                or region != current["region"]
                or at - current["last"] > gap
            ):
                if current is not None:
                    sessions.append(current)
                current = {
                    "region": region,
                    "region_id": obs.get("region_id"),
                    "start": at,
                    "last": at,
                    "observations": 1,
                }
            else:
                current["last"] = at
                current["observations"] += 1
        if current is not None:
            sessions.append(current)
        position_counts: dict[str, int] = {}
        position_dwell: dict[str, float] = {}
        last_visit: dict[str, str] = {}
        for s in sessions:
            region = s["region"]
            seconds = max(float(min_session_seconds), (s["last"] - s["start"]).total_seconds())
            position_counts[region] = position_counts.get(region, 0) + 1
            position_dwell[region] = position_dwell.get(region, 0.0) + seconds
            last_visit[region] = to_iso(s["last"])
        total_dwell = sum(position_dwell.values())
        positions = [
            {
                "region": region,
                "visits": position_counts[region],
                "dwell_seconds": round(position_dwell[region], 1),
                "dwell_ratio": round(position_dwell[region] / total_dwell, 4) if total_dwell else 0,
                "last_visit_at_utc": last_visit.get(region),
            }
            for region in position_counts
        ]
        positions.sort(key=lambda p: (-p["dwell_seconds"], p["region"]))
        times = [parse_iso(o["at"]) for o in observations]
        span_days = (
            (max(times) - min(times)).total_seconds() / 86400.0 if len(times) >= 2 else 0.0
        )
        move_frequency = (float(move_count) / (span_days / 7.0)) if span_days >= 1 else None
        common = positions[0]["region"] if positions else None
        return {
            "object_id": int(object_id),
            "based_on": "effective_observation_sessions",
            "note": "停留时长按观察会话合并估算；连续帧数不直接等于停留时间",
            "session_gap_minutes": float(session_gap_minutes),
            "session_count": len(sessions),
            "observation_count": len(observations),
            "positions": positions,
            "common_region": common,
            "last_visit_at_utc": last_visit.get(common) if common else None,
            "move_count": int(move_count),
            "move_frequency_per_week": round(move_frequency, 3) if move_frequency is not None else None,
            "observation_span_days": round(span_days, 1),
            "sufficient_data": len(sessions) >= 3,
            "ai_inferences_separate": True,
        }

    def save_ai_inference(
        self,
        object_id: int,
        kind: str,
        payload: dict,
        *,
        model_version: str | None = None,
        confidence: float | None = None,
    ) -> int:
        """AI 推断单独存表，绝不写入 last_observation / last_seen_location。"""
        with self.db.connect() as conn:
            cur = conn.execute(
                "INSERT INTO ai_habit_inferences(object_id, kind, payload_json, model_version,"
                " confidence, is_prediction, created_at_utc) VALUES (?,?,?,?,?,1,?)",
                (
                    int(object_id), kind, json.dumps(payload, ensure_ascii=False),
                    model_version, confidence, utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def ai_inferences(self, object_id: int, limit: int = 20) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ai_habit_inferences WHERE object_id=? ORDER BY id DESC LIMIT ?",
                (int(object_id), int(limit)),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item.pop("payload_json"))
            except ValueError:
                item["payload"] = None
            item["is_prediction"] = True
            out.append(item)
        return out
