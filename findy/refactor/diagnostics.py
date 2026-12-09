"""自检/体检：回答"我不在的时候 Pi 有没有好好跑"。

背景
----
用户带电脑离开、Pi 断网独立运行。回来时最想知道三件事：
1. 有没有持续采集（中间断没断、断了多久）；
2. 有没有持续记忆（观察/物品有没有增长、识别有没有卡住）；
3. 机器状态（磁盘、温度、备份、清理是否正常）。

这个模块只读不写：把上面三项算成一份 JSON，并给出 `verdict`（ok/warn/fail）和原因。
"""

from __future__ import annotations

import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _parse_utc(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.strptime(text, TS_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        except ValueError:
            return None


def _read_temp_c() -> float | None:
    path = Path("/sys/class/thermal/thermal_zone0/temp")
    try:
        return round(int(path.read_text().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def _uptime_s() -> float | None:
    try:
        return round(float(Path("/proc/uptime").read_text().split()[0]), 1)
    except (OSError, ValueError, IndexError):
        return None


def _disk() -> dict[str, Any]:
    try:
        usage = shutil.disk_usage("/")
        return {
            "total_gb": round(usage.total / 1024**3, 1),
            "free_gb": round(usage.free / 1024**3, 1),
            "used_percent": round(usage.used / usage.total * 100, 1),
        }
    except OSError:
        return {}


def build_diagnostics(cfg: Any, db: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """汇总最近 24 小时的运行情况。"""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=24)
    since_iso = since.strftime(TS_FORMAT)

    with db.connect() as conn:
        counts = {}
        for label, sql in (
            ("captures", "SELECT COUNT(*) c FROM captures"),
            ("observations", "SELECT COUNT(*) c FROM observations"),
            ("objects", "SELECT COUNT(*) c FROM objects WHERE status='ACTIVE'"),
            ("vision_ok", "SELECT COUNT(*) c FROM vision_results WHERE status='ok'"),
        ):
            counts[label] = int(conn.execute(sql).fetchone()["c"])

        captures_24h = int(
            conn.execute(
                "SELECT COUNT(*) c FROM captures WHERE captured_at_utc >= ?", (since_iso,)
            ).fetchone()["c"]
        )
        captures_1h = int(
            conn.execute(
                "SELECT COUNT(*) c FROM captures WHERE captured_at_utc >= ?",
                ((now - timedelta(hours=1)).strftime(TS_FORMAT),),
            ).fetchone()["c"]
        )
        # 只统计成功识别，且时间口径与其它项一致（避免出现 total < 24h 的矛盾）
        vision_24h = int(
            conn.execute(
                "SELECT COUNT(*) c FROM vision_results WHERE status='ok' AND created_at_utc >= ?",
                (since_iso,),
            ).fetchone()["c"]
        )
        failed_recent = int(
            conn.execute(
                "SELECT COUNT(*) c FROM captures WHERE processing_status='failed'"
            ).fetchone()["c"]
        )
        queued = int(
            conn.execute(
                "SELECT COUNT(*) c FROM captures WHERE processing_status='v2_queued'"
            ).fetchone()["c"]
        )
        # 最近 24 小时的抓拍时间点，用于算最大空档
        rows = conn.execute(
            "SELECT captured_at_utc FROM captures WHERE captured_at_utc >= ?"
            " ORDER BY captured_at_utc ASC",
            (since_iso,),
        ).fetchall()
        last_capture_row = conn.execute(
            "SELECT captured_at_utc FROM captures ORDER BY id DESC LIMIT 1"
        ).fetchone()

    times = [t for t in (_parse_utc(r["captured_at_utc"]) for r in rows) if t is not None]
    max_gap_min: float | None = None
    hourly: dict[str, int] = {}
    if times:
        gaps = [(times[i] - times[i - 1]).total_seconds() / 60 for i in range(1, len(times))]
        max_gap_min = round(max(gaps), 1) if gaps else 0.0
        for t in times:
            key = t.strftime("%m-%d %H:00")
            hourly[key] = hourly.get(key, 0) + 1

    last_capture = _parse_utc(last_capture_row["captured_at_utc"]) if last_capture_row else None
    minutes_since_capture = (
        round((now - last_capture).total_seconds() / 60, 1) if last_capture else None
    )

    # 注意：Path("") 会变成 "."，必须先用字符串判空，否则会去仓库根目录找备份
    raw_backup_dir = str(getattr(getattr(cfg, "backup", None), "dir", "") or "").strip()
    repo_root = Path(__file__).resolve().parents[2]
    if raw_backup_dir:
        backup_dir = Path(raw_backup_dir)
        if not backup_dir.is_absolute():
            backup_dir = repo_root / backup_dir
    else:
        backup_dir = Path(str(cfg.app.data_dir))
        if not backup_dir.is_absolute():
            backup_dir = repo_root / backup_dir
        backup_dir = backup_dir / "backups"
    latest_backup = None
    latest_backup_age_h = None
    try:
        files = sorted(backup_dir.glob("findy-*.sqlite"), key=lambda p: p.name, reverse=True)
        if files:
            latest_backup = files[0].name
            latest_backup_age_h = round((time.time() - files[0].stat().st_mtime) / 3600, 1)
    except OSError:
        pass

    temp_c = _read_temp_c()
    disk = _disk()

    # ---------------- 判定 ----------------
    problems: list[str] = []
    warnings: list[str] = []
    if captures_24h == 0:
        problems.append("最近 24 小时没有任何抓拍，采集可能已停")
    if minutes_since_capture is not None and minutes_since_capture > 30:
        warnings.append(f"最近一帧在 {minutes_since_capture} 分钟前，采集节奏变慢")
    if max_gap_min is not None and max_gap_min > 60:
        warnings.append(f"最近 24 小时存在 {max_gap_min} 分钟没有抓拍的空档")
    if disk and disk.get("free_gb", 99) < 5:
        problems.append(f"磁盘只剩 {disk['free_gb']}GB")
    if temp_c is not None and temp_c >= 80:
        warnings.append(f"温度偏高（{temp_c}°C），建议加散热")
    if latest_backup_age_h is not None and latest_backup_age_h > 48:
        warnings.append(f"最近一次备份在 {latest_backup_age_h} 小时前")
    if queued > 200:
        warnings.append(f"待识别积压 {queued} 帧，网络恢复后会慢慢补")

    verdict = "fail" if problems else ("warn" if warnings else "ok")

    return {
        "server_time_utc": now.strftime(TS_FORMAT),
        "verdict": verdict,
        "problems": problems,
        "warnings": warnings,
        "uptime_seconds": _uptime_s(),
        "captures": {
            "total": counts["captures"],
            "last_1h": captures_1h,
            "last_24h": captures_24h,
            "minutes_since_last": minutes_since_capture,
            "max_gap_minutes_24h": max_gap_min,
            "hourly_last_24h": hourly,
        },
        "memory": {
            "observations": counts["observations"],
            "objects": counts["objects"],
            "vision_ok_total": counts["vision_ok"],
            "vision_last_24h": vision_24h,
        },
        "pipeline": {
            "failed_captures": failed_recent,
            "queued_captures": queued,
        },
        "machine": {
            "disk": disk,
            "temperature_c": temp_c,
            "backup_latest": latest_backup,
            "backup_age_hours": latest_backup_age_h,
        },
    }