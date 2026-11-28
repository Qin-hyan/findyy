"""采集设备注册表（本地、仅登记，不做认证）。

说明：这是本地原型设备清单，用于让 ESP32 / Android 的 device_id 有可读标签和最后出现时间；
**不是认证机制**，不签发 token，不能防伪造。真正的设备认证属于云端阶段 4（云端已有设备 token）。
"""

from __future__ import annotations

from typing import Any

from .db import Database
from .util import utc_now_iso

ALLOWED_SOURCES = {"android", "esp32", "upload", "webcam"}


class DeviceRegistry:
    def __init__(self, db: Database):
        self.db = db

    def register(self, *, device_id: str, label: str | None, source_type: str) -> dict[str, Any]:
        device_id = (device_id or "").strip()[:64]
        if not device_id:
            raise ValueError("device_id 不能为空")
        source_type = (source_type or "").strip()
        if source_type not in ALLOWED_SOURCES:
            raise ValueError(f"source_type 必须是 {', '.join(sorted(ALLOWED_SOURCES))}")
        label = (label or "").strip()[:40] or None
        now = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO devices(device_id, label, source_type, created_at_utc, last_seen_utc, status)"
                " VALUES (?,?,?,?,?,'active')"
                " ON CONFLICT(device_id) DO UPDATE SET"
                " label=COALESCE(excluded.label, devices.label),"
                " source_type=excluded.source_type, last_seen_utc=excluded.last_seen_utc,"
                " status='active'",
                (device_id, label, source_type, now, now),
            )
        return self.get(device_id) or {}

    def touch(self, device_id: str) -> None:
        if not device_id:
            return
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE devices SET last_seen_utc=? WHERE device_id=?",
                (utc_now_iso(), device_id[:64]),
            )

    def get(self, device_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM devices WHERE device_id=?", (device_id[:64],)
            ).fetchone()
        return dict(row) if row else None

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM devices WHERE status='active' ORDER BY last_seen_utc DESC, id DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [dict(r) for r in rows]
