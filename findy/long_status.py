"""48h 连续观察的网页可见状态（只读）。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("data/long_observe")
_cache: dict[str, object] = {"at": 0.0, "value": None}


def _iso(value: str | None) -> str | None:
    return value


def _cloud_summary(root: Path) -> dict:
    counts = {"2s": {"calls": 0, "cost_cny": 0.0, "tokens": 0}, "5s": {"calls": 0, "cost_cny": 0.0, "tokens": 0}}
    ledger = root / "api_usage.jsonl"
    if not ledger.exists():
        return counts
    for line in ledger.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except Exception:
            continue
        phase = row.get("phase")
        if phase not in counts or not row.get("ok"):
            continue
        counts[phase]["calls"] += 1
        counts[phase]["cost_cny"] += float(row.get("cost_cny") or 0)
        counts[phase]["tokens"] += int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0)
    for value in counts.values():
        value["cost_cny"] = round(value["cost_cny"], 4)
    return counts


def summary(root: Path = ROOT) -> dict:
    now = time.time()
    if _cache["value"] and now - float(_cache["at"]) < 8:
        return _cache["value"]  # type: ignore[return-value]
    state = {}
    state_path = root / "state.json"
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    phase = "5s" if state.get("phase") == 1 else "2s"
    files = sorted((root / phase).rglob("*.jpg"), key=lambda p: p.stat().st_mtime) if (root / phase).exists() else []
    total = len(files)
    total_bytes = sum(path.stat().st_size for path in files)
    latest = files[-1] if files else None
    recent = [str(path) for path in files[-8:]]
    started = state.get("started_at_utc")
    elapsed_hours = None
    progress = None
    if started:
        try:
            start = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
            elapsed_hours = round((datetime.now(timezone.utc) - start).total_seconds() / 3600, 2)
            progress = round(min(1.0, max(0.0, elapsed_hours / 48.0)), 4)
        except Exception:
            pass
    value = {
        "ok": True,
        "state": state,
        "phase": phase,
        "interval_seconds": state.get("interval_seconds"),
        "frames": max(total, int(state.get("frames") or 0)),
        "errors": int(state.get("errors") or 0),
        "bytes": total_bytes,
        "megabytes": round(total_bytes / 1024 / 1024, 1),
        "latest_frame_at": datetime.fromtimestamp(latest.stat().st_mtime, timezone.utc).isoformat() if latest else None,
        "latest_image_url": f"/api/long-observe/latest-image?t={int(now)}" if latest else None,
        "recent_count": len(recent),
        "started_at_utc": started,
        "elapsed_hours": elapsed_hours,
        "progress": progress,
        "cloud": _cloud_summary(root),
    }
    _cache["at"] = now
    _cache["value"] = value
    return value


def latest_image(root: Path = ROOT) -> Path | None:
    state = summary(root)
    phase = state.get("phase") or "2s"
    files = sorted((root / phase).rglob("*.jpg"), key=lambda p: p.stat().st_mtime) if (root / phase).exists() else []
    return files[-1] if files else None
