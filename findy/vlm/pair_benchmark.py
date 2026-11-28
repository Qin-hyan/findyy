"""VLM pair 任务：两张图是否同一件物品 / 两次观察是否发生位置变化。

与 `benchmark.py` 分开，避免改动单图 benchmark；复用同一 Provider/配置/schema。
当前无真实 API Key：dry-run 只校验输入与配置，真实调用标记 NOT_VERIFIED。

用法：
    python -m findy.vlm.pair_benchmark --pairs pairs.json --dry-run
    python -m findy.vlm.pair_benchmark --pairs pairs.json --provider qwen --limit 5
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from findy.vlm.config import create_provider, load_vlm_config
from findy.vlm.providers import (
    BudgetExceededError,
    MissingApiKeyError,
    VLM_PAIR_PROMPT,
    VlmError,
    VlmRequest,
)

DEFAULT_PAIRS = REPO_ROOT / "data" / "vlm_pairs" / "pairs.json"
DEFAULT_OUT = REPO_ROOT / "data" / "vlm_benchmark"


def load_pairs(path: Path, limit: int) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("pairs") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("pairs JSON 必须是数组或 {\"pairs\": [...]}")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"pairs[{index}] 必须是对象")
        a = item.get("a")
        b = item.get("b")
        if not a or not b:
            raise ValueError(f"pairs[{index}] 缺少 a/b 图片路径")
        a_path = (path.parent / a).resolve() if not Path(a).is_absolute() else Path(a)
        b_path = (path.parent / b).resolve() if not Path(b).is_absolute() else Path(b)
        for label, p in (("a", a_path), ("b", b_path)):
            if not p.exists() or p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                raise ValueError(f"pairs[{index}].{label} 不是有效图片: {p}")
        out.append(
            {
                "id": item.get("id") or f"pair-{index}",
                "a": a_path,
                "b": b_path,
                "gt_same_object": item.get("gt_same_object"),
                "gt_position_changed": item.get("gt_position_changed"),
            }
        )
    return out[:limit] if limit else out


def _accuracy(rows: list[dict], gt_key: str, pred_key: str) -> dict[str, Any]:
    judged = [r for r in rows if isinstance(r.get("gt", {}).get(gt_key), bool)]
    if not judged:
        return {"status": "NOT_VERIFIED", "reason": "没有人工 GT", "n": 0}
    correct = sum(1 for r in judged if r.get("pred", {}).get(pred_key) == r["gt"][gt_key])
    return {
        "status": "MEASURED",
        "n": len(judged),
        "correct": correct,
        "accuracy": round(correct / len(judged), 4),
    }


def run(args: argparse.Namespace) -> int:
    pairs = load_pairs(Path(args.pairs), args.limit)
    config = load_vlm_config(args.config, environ=os.environ)
    configs = [
        c
        for c in config.providers.values()
        if (not args.provider or c.name in args.provider)
    ]
    if not configs:
        print("没有匹配的 provider", file=sys.stderr)
        return 2
    paths = {p for item in pairs for p in (item["a"], item["b"])}
    report: dict[str, Any] = {
        "pairs_file": str(Path(args.pairs).resolve()),
        "pair_count": len(pairs),
        "unique_images": len(paths),
        "dry_run": bool(args.dry_run),
        "mode": "pair",
        "providers": [],
        "not_verified": [],
    }
    for cfg in configs:
        entry: dict[str, Any] = {
            "provider": cfg.name,
            "model_id": cfg.model_id,
            "enabled": cfg.enabled,
            "status": "UNKNOWN",
            "requests": 0,
            "results": [],
        }
        if args.dry_run or not cfg.enabled:
            entry["status"] = "DRY_RUN" if args.dry_run else "DISABLED"
            entry["not_verified_reason"] = (
                "dry-run，未发送请求" if args.dry_run else "provider 未启用"
            )
            report["not_verified"].append({"provider": cfg.name, "reason": entry["not_verified_reason"]})
            report["providers"].append(entry)
            continue
        if not cfg.has_api_key(os.environ):
            entry["status"] = "MISSING_API_KEY"
            entry["not_verified_reason"] = f"未配置 API Key（{cfg.key_env_name}）"
            report["not_verified"].append({"provider": cfg.name, "reason": entry["not_verified_reason"]})
            report["providers"].append(entry)
            continue
        try:
            provider = create_provider(cfg)
        except MissingApiKeyError as exc:
            entry["status"] = "MISSING_API_KEY"
            entry["error"] = str(exc)
            report["providers"].append(entry)
            continue
        for item in pairs:
            req = VlmRequest(
                image_bytes=item["a"].read_bytes(),
                image_mime=_mime(item["a"]),
                image_bytes_b=item["b"].read_bytes(),
                image_mime_b=_mime(item["b"]),
                prompt=VLM_PAIR_PROMPT,
            )
            try:
                result = provider.generate(req)
            except (VlmError, BudgetExceededError) as exc:
                entry["status"] = "ERROR"
                entry["error"] = f"{type(exc).__name__}: {exc}"
                break
            entry["requests"] += 1
            pred = result.payload or {}
            entry["results"].append(
                {
                    "pair_id": item["id"],
                    "ok": result.ok,
                    "schema_valid": result.schema_valid,
                    "latency_ms": round(result.latency_ms, 2),
                    "cost_cny": result.cost_cny,
                    "pred": {
                        "same_object": pred.get("same_object"),
                        "position_changed": pred.get("position_changed"),
                    },
                    "gt": {
                        "gt_same_object": item["gt_same_object"],
                        "gt_position_changed": item["gt_position_changed"],
                    },
                    "error": result.error,
                }
            )
        entry["status"] = "COMPLETED" if entry["requests"] else entry["status"]
        entry["same_object_accuracy"] = _accuracy(entry["results"], "gt_same_object", "same_object")
        entry["position_changed_accuracy"] = _accuracy(
            entry["results"], "gt_position_changed", "position_changed"
        )
        report["providers"].append(entry)
    report["not_verified"].append(
        {
            "provider": "*",
            "reason": "未完成真实 API 调用/未提供真实 image-upload 授权时，本报告不产生质量/费用结论",
        }
    )
    out = Path(args.out) if args.out else DEFAULT_OUT / "vlm_pair_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"pair benchmark 完成: {out}")
    for item in report["not_verified"]:
        print(f"NOT_VERIFIED: {item['provider']} ({item['reason']})", file=sys.stderr)
    return 0


def _mime(path: Path) -> str:
    return "image/png" if path.suffix.lower() == ".png" else "image/jpeg"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Findy VLM pair 任务 Benchmark（同一物品/位置变化）")
    parser.add_argument("--pairs", default=str(DEFAULT_PAIRS), help="pair JSON（a/b 图片 + 可选 GT）")
    parser.add_argument("--config", default=None, help="VLM 配置（默认 config/vlm.yaml）")
    parser.add_argument("--provider", action="append", default=None, help="provider 名，可重复")
    parser.add_argument("--limit", type=int, default=0, help="最多 pair 数（0=全部）")
    parser.add_argument("--dry-run", action="store_true", help="只校验，不发请求")
    parser.add_argument("--out", default=None, help="报告 JSON 输出路径")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        print(f"pair benchmark 输入错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
