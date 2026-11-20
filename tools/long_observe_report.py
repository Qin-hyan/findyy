"""汇总 48h 连续观察数据。

用法：python tools/long_observe_report.py --root data/long_observe
输出：data/long_observe/report.md + report.json
"""

from __future__ import annotations

import argparse
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

PHASES = ("2s", "5s")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def summarize(root: Path) -> dict:
    state = {}
    state_path = root / "state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    events = []
    events_path = root / "events.jsonl"
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except Exception:
                pass
    result = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "state": state,
        "phases": {},
        "api_usage": {},
    }
    for phase in PHASES:
        files = sorted((root / phase).rglob("*.jpg"))
        times = []
        total_bytes = 0
        for path in files:
            sidecar = path.with_suffix(".json")
            captured = None
            if sidecar.exists():
                try:
                    captured = parse_iso(json.loads(sidecar.read_text(encoding="utf-8")).get("saved_at_utc"))
                except Exception:
                    pass
            if captured:
                times.append(captured)
            total_bytes += path.stat().st_size
        intervals = [
            round((times[i + 1] - times[i]).total_seconds(), 3)
            for i in range(len(times) - 1)
        ]
        result["phases"][phase] = {
            "frames": len(files),
            "bytes": total_bytes,
            "megabytes": round(total_bytes / 1024 / 1024, 2),
            "first_frame_utc": times[0].isoformat() if times else None,
            "last_frame_utc": times[-1].isoformat() if times else None,
            "median_interval_seconds": round(statistics.median(intervals), 3) if intervals else None,
            "max_interval_seconds": round(max(intervals), 3) if intervals else None,
            "errors": sum(1 for e in events if e.get("event") == "error" and e.get("at", "")[:10] >= (times[0].date().isoformat() if times else "")),
        }
        usage = []
        ledger = root / "api_usage.jsonl"
        if ledger.exists():
            for line in ledger.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if row.get("phase") == phase:
                    usage.append(row)
        result["api_usage"][phase] = {
            "calls": len(usage),
            "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in usage),
            "completion_tokens": sum(int(r.get("completion_tokens") or 0) for r in usage),
            "cost_usd": round(sum(float(r.get("cost_usd") or 0) for r in usage), 6),
            "cost_cny": round(sum(float(r.get("cost_cny") or 0) for r in usage), 4),
        }
    return result


def render_markdown(data: dict) -> str:
    lines = [
        "# Findy 连续观察实验报告",
        "",
        f"- 生成时间：{data['generated_at_utc']}",
        f"- 开始时间：{data['state'].get('started_at_utc', '未知')}",
        f"- 计划：前 24h 每 2s 一张，后 24h 每 5s 一张",
        "",
        "## 采集",
        "",
        "| 阶段 | 帧数 | 体积 MB | 首帧 | 末帧 | 中位间隔 | 最大间隔 | 错误 |",
        "|---|---:|---:|---|---|---:|---:|---:|",
    ]
    for phase in PHASES:
        p = data["phases"][phase]
        lines.append(
            f"| {phase} | {p['frames']} | {p['megabytes']} | {p['first_frame_utc'] or '—'} | "
            f"{p['last_frame_utc'] or '—'} | {p['median_interval_seconds'] or '—'} | "
            f"{p['max_interval_seconds'] or '—'} | {p['errors']} |"
        )
    lines += [
        "",
        "## 云端 API 费用",
        "",
        "| 阶段 | 调用次数 | prompt tokens | completion tokens | 估计 USD | 估计 CNY |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for phase in PHASES:
        u = data["api_usage"][phase]
        lines.append(
            f"| {phase} | {u['calls']} | {u['prompt_tokens']} | {u['completion_tokens']} | "
            f"{u['cost_usd']} | {u['cost_cny']} |"
        )
    lines += [
        "",
        "## 说明",
        "",
        "- API 费用为按 token 单价估算，最终以 DeepSeek 账单为准。",
        "- 采集只为观察记录，未对每帧跑本地检测，也未对每帧调用云端。",
        "- 5s 阶段是与 2s 阶段不同的独立采集节拍（同一设备，分时进行）。",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="data/long_observe")
    args = parser.parse_args()
    root = Path(args.root)
    data = summarize(root)
    (root / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "report.md").write_text(render_markdown(data), encoding="utf-8")
    print(root / "report.md")
    print(json.dumps(data["phases"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
