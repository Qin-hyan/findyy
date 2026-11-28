"""通用小工具：UTC 时间与 ISO 8601 序列化。"""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> datetime:
    """返回当前 UTC 时间（带时区）。"""
    return datetime.now(timezone.utc)


def to_iso(moment: datetime) -> str:
    """把带时区的 datetime 统一序列化为 ``...Z`` 形式。"""
    if moment.tzinfo is None:
        raise ValueError("to_iso 需要带时区的 datetime")
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def utc_now_iso() -> str:
    """返回当前 UTC 时间的 ISO 字符串。"""
    return to_iso(utc_now())
