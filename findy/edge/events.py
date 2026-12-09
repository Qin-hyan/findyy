"""Edge 事件层（R3）：事件落库 + 关键帧 + 上传调度。

职责边界
--------
- **EventStore**：把 :class:`findy.edge.change_detection.ChangeEvent` 写入
  ``change_events`` 表（schema 由 ``findy/edge/schema_change_events.sql`` 定义，
  显式迁移，不在启动时自动执行）；
- **KeyframeSelector**：挑选 before（变化前稳定参考帧）与 after（变化后稳定帧），
  **两张都必须先过隐私处理**，任一失败则整事件作废（fail-closed）；
- **UploadScheduler**：决定"这个事件该不该上传"，含授权门、最小间隔、每小时上限、
  每日预算、重试退避与幂等。

本模块**不做**识别、不建 Object、不改 Observation/Identity/Memory；
它只负责"事件 → 可上传任务"这一段。

未验证声明
----------
所有行为只经过合成帧/临时库的单测；真实桌面链路的准确率与成本未验证
（GT 数据集仍为 ``BLOCKED / AWAITING USER DATA``）。
"""

from __future__ import annotations

import hashlib
import io
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..util import utc_now_iso
from .change_detection import ChangeEvent, ChangeRegion

# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _utc_now(ts: float | None = None) -> str:
    value = time.time() if ts is None else ts
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _regions_to_json(regions: list[ChangeRegion]) -> str:
    return json.dumps([r.to_dict() for r in regions], ensure_ascii=False)


# ---------------------------------------------------------------------------
# 事件存储
# ---------------------------------------------------------------------------
@dataclass
class EventRecord:
    event_uid: str
    state: str
    dedupe_key: str
    before_path: str | None = None
    after_path: str | None = None
    confidence: float = 0.0
    trigger_reason: str = ""
    created: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_uid": self.event_uid,
            "state": self.state,
            "dedupe_key": self.dedupe_key,
            "before_path": self.before_path,
            "after_path": self.after_path,
            "confidence": round(self.confidence, 4),
            "trigger_reason": self.trigger_reason,
            "created": self.created,
        }


class EventStore:
    """``change_events`` 的读写封装（幂等 + 状态机 + 重试计数）。"""

    TERMINAL_STATES = ("uploaded", "skipped", "failed", "expired", "archived")

    def __init__(self, db: Any) -> None:
        self.db = db

    # -- 建表 -------------------------------------------------------
    def ensure_schema(self) -> dict[str, Any]:
        from .migrations import apply_edge_schema

        return apply_edge_schema(self.db)

    def schema_status(self) -> dict[str, Any]:
        from .migrations import edge_schema_status

        return edge_schema_status(self.db)

    # -- 写入 -------------------------------------------------------
    def create(
        self,
        event: ChangeEvent,
        *,
        camera_id: int,
        before_capture_id: int | None = None,
        after_capture_id: int | None = None,
        before_path: str | None = None,
        after_path: str | None = None,
        privacy_status: str = "unknown",
        privacy_json: dict[str, Any] | None = None,
        upload_authorized: bool = False,
        prompt_version: str | None = None,
    ) -> EventRecord:
        """写入事件；``dedupe_key`` 冲突时返回已有记录（幂等，不重复插入）。"""
        now = _utc_now(event.confirmed_at)
        payload = (
            event.event_uid,
            camera_id,
            event.event_type,
            "confirmed",
            _utc_now(event.started_at),
            now,
            before_capture_id,
            after_capture_id,
            before_path,
            after_path,
            _regions_to_json(event.regions),
            json.dumps(event.scores, ensure_ascii=False),
            float(max(0.0, min(1.0, event.confidence))),
            event.trigger_reason or "",
            event.dedupe_key,
            privacy_status,
            json.dumps(privacy_json or {}, ensure_ascii=False),
            int(bool(upload_authorized)),
            now,
            now,
            prompt_version,
        )
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM change_events WHERE dedupe_key=?", (event.dedupe_key,)
            ).fetchone()
            if existing is not None:
                return EventRecord(
                    event_uid=existing["event_uid"],
                    state=existing["state"],
                    dedupe_key=existing["dedupe_key"],
                    before_path=existing["before_path"],
                    after_path=existing["after_path"],
                    confidence=float(existing["confidence"] or 0.0),
                    trigger_reason=existing["trigger_reason"] or "",
                    created=False,
                )
            conn.execute(
                "INSERT INTO change_events"
                " (event_uid, camera_id, event_type, state, started_at_utc, confirmed_at_utc,"
                "  before_capture_id, after_capture_id, before_path, after_path,"
                "  regions_json, scores_json, confidence, trigger_reason, dedupe_key,"
                "  privacy_status, privacy_json, upload_authorized,"
                "  created_at_utc, updated_at_utc, prompt_version)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                payload,
            )
        return EventRecord(
            event_uid=event.event_uid,
            state="confirmed",
            dedupe_key=event.dedupe_key,
            before_path=before_path,
            after_path=after_path,
            confidence=event.confidence,
            trigger_reason=event.trigger_reason,
            created=True,
        )

    # -- 状态 -------------------------------------------------------
    def mark_ingested(
        self,
        event_uid: str,
        *,
        after_capture_id: int | None = None,
        before_capture_id: int | None = None,
        vision_result_uid: str | None = None,
    ) -> None:
        """把"已落成 observations"写回事件（幂等，可重复调用）。

        与 :meth:`set_state` 分开：状态机语义（uploaded）和业务链接（capture_id）
        是两件事，分开后便于只补写关联而不动状态。
        """
        now = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE change_events SET"
                " after_capture_id=COALESCE(?, after_capture_id),"
                " before_capture_id=COALESCE(?, before_capture_id),"
                " vision_result_uid=COALESCE(?, vision_result_uid),"
                " state=CASE WHEN state IN ('uploaded') THEN state ELSE 'uploaded' END,"
                " processing_status='done', processing_error=NULL,"
                " updated_at_utc=?"
                " WHERE event_uid=?",
                (after_capture_id, before_capture_id, vision_result_uid, now, event_uid),
            )

    def set_state(self, event_uid: str, state: str, **fields: Any) -> bool:
        allowed = {
            "suspected", "confirming", "confirmed", "queued", "uploading",
            "uploaded", "skipped", "failed", "expired", "archived",
        }
        if state not in allowed:
            raise ValueError(f"非法状态：{state}")
        sets = ["state=?", "updated_at_utc=?"]
        values: list[Any] = [state, _utc_now()]
        for key in (
            "processing_status", "processing_error", "vision_job_id",
            "vision_result_uid", "privacy_status", "privacy_json",
            "next_retry_at_utc", "upload_attempts", "archived_at_utc",
        ):
            if key in fields:
                sets.append(f"{key}=?")
                values.append(fields[key])
        values.append(event_uid)
        with self.db.connect() as conn:
            cur = conn.execute(
                f"UPDATE change_events SET {', '.join(sets)} WHERE event_uid=?", values
            )
            return cur.rowcount > 0

    def record_attempt(self, event_uid: str, *, ok: bool, error: str | None = None,
                       retry_after_s: float = 60.0, max_attempts: int = 3) -> dict[str, Any]:
        """记录一次上传尝试，返回 {attempts, state, next_retry_at}。"""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT upload_attempts FROM change_events WHERE event_uid=?", (event_uid,)
            ).fetchone()
            if row is None:
                raise KeyError(f"事件不存在：{event_uid}")
            attempts = int(row["upload_attempts"] or 0) + 1
            if ok:
                conn.execute(
                    "UPDATE change_events SET state='uploaded', processing_status='done',"
                    " upload_attempts=?, processing_error=NULL, next_retry_at_utc=NULL,"
                    " updated_at_utc=? WHERE event_uid=?",
                    (attempts, _utc_now(), event_uid),
                )
                return {"attempts": attempts, "state": "uploaded", "next_retry_at": None}
            if attempts >= max_attempts:
                conn.execute(
                    "UPDATE change_events SET state='failed', processing_status='failed',"
                    " upload_attempts=?, processing_error=?, next_retry_at_utc=NULL,"
                    " updated_at_utc=? WHERE event_uid=?",
                    (attempts, (error or "")[:500], _utc_now(), event_uid),
                )
                return {"attempts": attempts, "state": "failed", "next_retry_at": None}
            next_at = _utc_now(time.time() + retry_after_s)
            conn.execute(
                "UPDATE change_events SET state='queued', processing_status='failed',"
                " upload_attempts=?, processing_error=?, next_retry_at_utc=?,"
                " updated_at_utc=? WHERE event_uid=?",
                (attempts, (error or "")[:500], next_at, _utc_now(), event_uid),
            )
            return {"attempts": attempts, "state": "queued", "next_retry_at": next_at}

    # -- 查询 -------------------------------------------------------
    def get(self, event_uid: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM change_events WHERE event_uid=?", (event_uid,)
            ).fetchone()
            return dict(row) if row else None

    def due_for_upload(self, *, limit: int = 20, now: str | None = None) -> list[dict[str, Any]]:
        """已确认/排队、已授权、未达终态、且到重试时间的事件。"""
        stamp = now or _utc_now()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM change_events"
                " WHERE state IN ('confirmed','queued')"
                "   AND upload_authorized=1"
                "   AND privacy_status='passed'"
                "   AND (next_retry_at_utc IS NULL OR next_retry_at_utc<=?)"
                " ORDER BY id ASC LIMIT ?",
                (stamp, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT state, COUNT(*) AS n FROM change_events GROUP BY state"
            ).fetchall()
            by_state = {r["state"]: int(r["n"]) for r in rows}
            total = sum(by_state.values())
        return {"total": total, "by_state": by_state}


# ---------------------------------------------------------------------------
# 关键帧
# ---------------------------------------------------------------------------
@dataclass
class Keyframes:
    ok: bool
    before_bytes: bytes | None = None
    after_bytes: bytes | None = None
    before_path: str | None = None
    after_path: str | None = None
    before_sha256: str | None = None
    after_sha256: str | None = None
    privacy: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "before_path": self.before_path,
            "after_path": self.after_path,
            "before_sha256": self.before_sha256,
            "after_sha256": self.after_sha256,
            "privacy_status": self.privacy.get("status"),
            "error": self.error,
        }


class KeyframeSelector:
    """选 before/after 两张关键帧，**先隐私后落盘**（fail-closed）。

    - before：变化前最后一个稳定参考帧；
    - after：变化确认后的稳定帧；
    - 任一帧隐私处理失败 → 整个事件作废，绝不落盘、绝不上传。
    """

    def __init__(
        self,
        privacy: Any,
        *,
        base_dir: str | Path,
        rel_root: str | Path | None = None,
        jpeg_quality: int = 90,
        source_kind: str = "webcam",
    ) -> None:
        self.privacy = privacy
        self.base_dir = Path(base_dir)
        self.rel_root = Path(rel_root) if rel_root is not None else self.base_dir
        self.jpeg_quality = int(jpeg_quality)
        self.source_kind = source_kind

    def _rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.rel_root))
        except ValueError:
            return str(path)

    def _encode_privacy(self, frame_bgr) -> tuple[bytes | None, dict[str, Any]]:
        import cv2
        from PIL import Image

        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(rgb)
        result = self.privacy.process(pil, source_kind=self.source_kind)
        meta = result.metadata()
        if not result.passed:
            return None, meta
        buf = io.BytesIO()
        result.image.convert("RGB").save(buf, format="JPEG", quality=self.jpeg_quality)
        return buf.getvalue(), meta

    def select(
        self,
        event_uid: str,
        before_frame,
        after_frame,
        *,
        write: bool = True,
    ) -> Keyframes:
        before_bytes, before_meta = self._encode_privacy(before_frame)
        if before_bytes is None:
            return Keyframes(ok=False, privacy=before_meta, error="关键帧隐私处理失败（before）")
        after_bytes, after_meta = self._encode_privacy(after_frame)
        if after_bytes is None:
            return Keyframes(ok=False, privacy=after_meta, error="关键帧隐私处理失败（after）")

        before_path = after_path = None
        if write:
            target = self.base_dir / event_uid
            target.mkdir(parents=True, exist_ok=True)
            bp = target / "before.jpg"
            ap = target / "after.jpg"
            bp.write_bytes(before_bytes)
            ap.write_bytes(after_bytes)
            before_path, after_path = self._rel(bp), self._rel(ap)

        merged = {
            "status": "passed",
            "before": before_meta,
            "after": after_meta,
        }
        return Keyframes(
            ok=True,
            before_bytes=before_bytes,
            after_bytes=after_bytes,
            before_path=before_path,
            after_path=after_path,
            before_sha256=_sha256(before_bytes),
            after_sha256=_sha256(after_bytes),
            privacy=merged,
        )


# ---------------------------------------------------------------------------
# 上传调度
# ---------------------------------------------------------------------------
@dataclass
class UploadDecision:
    allowed: bool
    reason: str
    event_uid: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "reason": self.reason, "event_uid": self.event_uid}


class UploadScheduler:
    """上传闸门：授权 + 间隔 + 每小时上限 + 每日预算 + 幂等。"""

    def __init__(
        self,
        *,
        min_interval_s: float = 20.0,
        max_per_hour: int = 30,
        daily_budget_cny: float | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.min_interval_s = float(min_interval_s)
        self.max_per_hour = int(max_per_hour)
        self.daily_budget_cny = daily_budget_cny
        self._clock = clock
        self._last_upload_at: float | None = None
        self._hour_window_start: float | None = None
        self._hour_count = 0
        self._day_start: float | None = None
        self._day_cost = 0.0
        self.skipped: dict[str, int] = {}

    def _roll_windows(self, now: float) -> None:
        if self._hour_window_start is None or now - self._hour_window_start >= 3600:
            self._hour_window_start = now
            self._hour_count = 0
        if self._day_start is None or now - self._day_start >= 86400:
            self._day_start = now
            self._day_cost = 0.0

    def _skip(self, reason: str) -> UploadDecision:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1
        return UploadDecision(allowed=False, reason=reason)

    def check(self, event: dict[str, Any]) -> UploadDecision:
        now = self._clock()
        self._roll_windows(now)
        uid = event.get("event_uid")

        if not int(event.get("upload_authorized") or 0):
            return self._skip("not_authorized")
        if str(event.get("privacy_status") or "") != "passed":
            return self._skip("privacy_not_passed")
        if str(event.get("state") or "") in EventStore.TERMINAL_STATES:
            return self._skip("terminal_state")
        if self._last_upload_at is not None and now - self._last_upload_at < self.min_interval_s:
            return self._skip("min_interval")
        if self._hour_count >= self.max_per_hour:
            return self._skip("hourly_cap")
        if self.daily_budget_cny is not None and self._day_cost >= self.daily_budget_cny:
            return self._skip("daily_budget")
        return UploadDecision(allowed=True, reason="ok", event_uid=uid)

    def note_success(self, *, cost_cny: float = 0.0) -> None:
        now = self._clock()
        self._roll_windows(now)
        self._last_upload_at = now
        self._hour_count += 1
        self._day_cost += float(cost_cny or 0.0)

    def note_failure(self) -> None:
        # 失败也占用间隔，避免失败风暴
        self._last_upload_at = self._clock()

    def stats(self) -> dict[str, Any]:
        now = self._clock()
        self._roll_windows(now)
        return {
            "min_interval_s": self.min_interval_s,
            "max_per_hour": self.max_per_hour,
            "hour_count": self._hour_count,
            "day_cost_cny": round(self._day_cost, 4),
            "daily_budget_cny": self.daily_budget_cny,
            "skipped": dict(self.skipped),
        }


# ---------------------------------------------------------------------------
# 组合：事件 → 关键帧 → 落库 → 排队
# ---------------------------------------------------------------------------
class EdgeEventManager:
    """把变化事件落成可上传的 ``change_events`` 行（R3 的编排层）。"""

    def __init__(
        self,
        store: EventStore,
        keyframes: KeyframeSelector,
        scheduler: UploadScheduler,
        *,
        camera_id: int = 0,
        upload_authorized: bool = False,
        prompt_version: str | None = None,
    ) -> None:
        self.store = store
        self.keyframes = keyframes
        self.scheduler = scheduler
        self.camera_id = camera_id
        self.upload_authorized = upload_authorized
        self.prompt_version = prompt_version

    def handle(
        self,
        event: ChangeEvent,
        before_frame,
        after_frame,
        *,
        before_capture_id: int | None = None,
        after_capture_id: int | None = None,
        write: bool = True,
    ) -> dict[str, Any]:
        frames = self.keyframes.select(event.event_uid, before_frame, after_frame, write=write)
        if not frames.ok:
            return {
                "ok": False,
                "stage": "keyframe",
                "error": frames.error,
                "privacy": frames.privacy,
            }
        record = self.store.create(
            event,
            camera_id=self.camera_id,
            before_capture_id=before_capture_id,
            after_capture_id=after_capture_id,
            before_path=frames.before_path,
            after_path=frames.after_path,
            privacy_status="passed",
            privacy_json=frames.privacy,
            upload_authorized=self.upload_authorized,
            prompt_version=self.prompt_version,
        )
        decision = self.scheduler.check(
            self.store.get(record.event_uid) or {"event_uid": record.event_uid}
        )
        if decision.allowed:
            self.store.set_state(record.event_uid, "queued", processing_status="queued")
        return {
            "ok": True,
            "event": record.to_dict(),
            "keyframes": frames.to_dict(),
            "upload": decision.to_dict(),
        }