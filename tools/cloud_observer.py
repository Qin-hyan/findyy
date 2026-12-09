"""连续的云端抽样识别 + token/费用账本。

- 不参与采集；读取 data/long_observe 当前阶段的最新帧。
- 每 interval 秒取一帧，本地超分后调用 DeepSeek，保存 JSON。
- 记录 prompt/completion tokens、估算 USD/CNY，按 2s/5s 阶段分组。
- 不把图片上传到除已配置 DeepSeek 之外的服务。
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from findy.superres import upscale_for_cloud
from findy.vlm.providers import DeepSeekVlm, VlmRequest
from findy.vlm_capture import CLOUD_CAPTURE_PROMPT

log = logging.getLogger("findy.cloud_observer")


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def latest_frame(root: Path, phase: str) -> Path | None:
    files = sorted((root / phase).rglob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def phase_now(root: Path) -> str:
    state_path = root / "state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        return "5s" if state.get("phase") == 1 else "2s"
    except Exception:
        return "2s"


def load_provider():
    store = json.loads((Path("data/vlm_providers.json")).read_text(encoding="utf-8"))
    entry = store["providers"]["deepseek"]
    return DeepSeekVlm(
        model_id=entry.get("model_id") or "deepseek-flash",
        base_url=entry.get("base_url") or "https://api.deepseek.com",
        api_key=entry["api_key"],
        timeout_seconds=120,
        max_retries=0,
    )


def append_ledger(root: Path, row: dict) -> None:
    with (root / "api_usage.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="data/long_observe")
    parser.add_argument("--interval-seconds", type=float, default=600.0)
    parser.add_argument("--hours", type=float, default=48.0)
    parser.add_argument("--input-usd-per-mtok", type=float, default=0.15)
    parser.add_argument("--output-usd-per-mtok", type=float, default=0.60)
    parser.add_argument("--usd-cny", type=float, default=7.2)
    parser.add_argument("--log", default=".tmp_store/cloud_observer.log")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(args.log, encoding="utf-8"), logging.StreamHandler()],
    )
    root = Path(args.root)
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    started = datetime.fromisoformat(str(state["started_at_utc"]).replace("Z", "+00:00"))
    provider = load_provider()
    log.info("云端观察启动 interval=%.0fs", args.interval_seconds)
    next_due = time.monotonic()
    while True:
        elapsed_h = (datetime.now(timezone.utc) - started).total_seconds() / 3600
        if elapsed_h >= args.hours:
            log.info("云端观察达到计划时长")
            break
        phase = phase_now(root)
        frame = latest_frame(root, phase)
        if frame:
            try:
                raw, sr_method = upscale_for_cloud(frame.read_bytes())
                result = provider.generate(VlmRequest(image_bytes=raw, prompt=CLOUD_CAPTURE_PROMPT))
                now = datetime.now(timezone.utc)
                phase_dir = root / "cloud" / phase
                phase_dir.mkdir(parents=True, exist_ok=True)
                record = {
                    "at": iso_now(),
                    "phase": phase,
                    "frame": str(frame),
                    "superres": sr_method,
                    "ok": result.ok,
                    "schema_valid": result.schema_valid,
                    "latency_ms": round(result.latency_ms or 0, 1),
                    "error": result.error,
                    "payload": result.payload,
                    "usage": result.usage,
                }
                out = phase_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}.json"
                out.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
                usage = result.usage or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                cost_usd = (
                    prompt_tokens / 1_000_000 * args.input_usd_per_mtok
                    + completion_tokens / 1_000_000 * args.output_usd_per_mtok
                )
                append_ledger(root, {
                    "at": iso_now(), "phase": phase, "frame": str(frame),
                    "provider": "deepseek", "model": result.model_id or "deepseek-flash",
                    "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                    "cost_usd": round(cost_usd, 8),
                    "cost_cny": round(cost_usd * args.usd_cny, 6),
                    "input_usd_per_mtok": args.input_usd_per_mtok,
                    "output_usd_per_mtok": args.output_usd_per_mtok,
                    "usd_cny": args.usd_cny,
                    "ok": result.ok,
                })
                log.info("cloud phase=%s ok=%s tokens=%s/%s", phase, result.ok, prompt_tokens, completion_tokens)
            except Exception as exc:
                log.exception("云端识别失败")
                append_ledger(root, {"at": iso_now(), "phase": phase, "error": f"{type(exc).__name__}: {exc}"})
        next_due += max(10.0, args.interval_seconds)
        delay = next_due - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_due = time.monotonic()
    provider.close()
    log.info("云端观察结束")


if __name__ == "__main__":
    main()
