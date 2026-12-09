"""离线分析：同一类别多档案 / 疑似重复（不联网、不读图像）。

用法：
  python tools/analyze_duplicates.py --config config/findy.yaml
  python tools/analyze_duplicates.py --config .tmp_store/real_esp32.yaml --limit 50

输出 JSON：每类档案数、检测数、疑似重复对数；可选候选明细（脱敏）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from findy.config import load_config  # noqa: E402
from findy.db import Database  # noqa: E402
from findy.duplicates import find_duplicate_candidates  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Findy 同类别多档案/重复候选离线分析")
    parser.add_argument("--config", required=True, help="findy YAML 配置")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--min-score", type=float, default=0.45)
    parser.add_argument("--details", action="store_true", help="输出候选明细")
    args = parser.parse_args()

    cfg = load_config(args.config)
    db = Database(cfg.db_path)
    tracks = db.list_tracks(limit=2000)
    per_class: Counter[str] = Counter()
    for t in tracks:
        per_class[str(t.get("name_zh") or "未知")] += 1
    pairs = find_duplicate_candidates(
        db, cfg, limit=max(1, args.limit), min_score=max(0.0, min(args.min_score, 1.0))
    )
    summary = {
        "captures": len(db.list_captures(limit=5000)),
        "tracks": len(tracks),
        "per_class": dict(per_class.most_common()),
        "duplicate_pairs": len(pairs),
        "levels": dict(Counter(p["level"] for p in pairs)),
        "candidates": [
            {
                "level": p["level"],
                "score": p["score"],
                "class_zh": p["class_zh"],
                "a_track": p["a"]["track_id"],
                "b_track": p["b"]["track_id"],
            }
            for p in pairs
        ]
        if args.details
        else [],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
