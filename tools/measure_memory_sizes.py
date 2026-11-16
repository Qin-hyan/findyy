"""测量位置学习样本的真实大小，用于确定系统默认存储额度（不写死）。

用法：
    python tools/measure_memory_sizes.py [--db data/findy.sqlite] [--samples-per-day 200]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="位置学习样本大小实测")
    parser.add_argument("--db", type=Path, default=REPO_ROOT / "data" / "findy.sqlite")
    parser.add_argument("--default-bytes", type=int, default=268435456)
    parser.add_argument("--samples-per-day", type=int, default=200)
    args = parser.parse_args(argv)

    if not args.db.exists():
        print(f"[measure] 数据库不存在: {args.db}")
        return 1
    uri = f"file:{args.db.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT d.id, d.crop_path, length(d.embedding) AS emb_bytes FROM detections d"
    ).fetchall()
    con.close()

    crop_sizes: list[int] = []
    missing = 0
    for row in rows:
        path = Path(row["crop_path"] or "")
        if not path.is_absolute():
            path = REPO_ROOT / path
        if path.exists():
            crop_sizes.append(path.stat().st_size)
        else:
            missing += 1
    emb_sizes = [int(r["emb_bytes"] or 0) for r in rows]

    # 位置样本会复制 ROI（crop）到 memory_fifo，并记录 embedding 大小 + 行开销
    per_sample = [
        (crop_sizes[i] if i < len(crop_sizes) else 0) + (emb_sizes[i] if i < len(emb_sizes) else 0) + 256
        for i in range(max(len(crop_sizes), len(emb_sizes)))
    ]
    if not per_sample:
        print("[measure] 没有检测记录，无法测量；请先抓拍/回放写入 DB")
        return 2
    avg = statistics.mean(per_sample)
    median = statistics.median(per_sample)
    p95 = sorted(per_sample)[int(len(per_sample) * 0.95) - 1] if len(per_sample) >= 2 else per_sample[0]
    default = args.default_bytes
    capacity = int(default // avg) if avg else 0
    days = capacity / max(1, args.samples_per_day)
    result = {
        "db": str(args.db),
        "detections": len(rows),
        "crop_files_found": len(crop_sizes),
        "crop_files_missing": missing,
        "crop_bytes_median": statistics.median(crop_sizes) if crop_sizes else None,
        "embedding_bytes_median": statistics.median(emb_sizes) if emb_sizes else None,
        "per_sample_bytes_median": median,
        "per_sample_bytes_avg": round(avg, 1),
        "per_sample_bytes_p95": p95,
        "default_storage_bytes": default,
        "estimated_capacity_samples": capacity,
        "estimated_days_at_samples_per_day": round(days, 1),
        "samples_per_day_assumed": args.samples_per_day,
        "note": "样本=ROI 副本 + embedding + 256B 行开销；不含用户日志/物品档案（不受 FIFO 影响）",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
