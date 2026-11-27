"""30-minute stability soak for the Findy M2 real-hardware chain.

Every interval it drives one real observation through the existing v8 API and
records: device/camera state, ESP32 per-stage timings and PSRAM, capture/v8
processing status, real VLM latency/status, observation counts, failures, and
whether the API stayed responsive. Writes JSONL + a summary JSON.

Usage (defaults to 30 min / 40 s):
    .venv314\\Scripts\\python.exe tools\\hardware_soak.py --minutes 30 --interval 40
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8765"
OUT_DIR = Path("docs/evidence/m2_privacy")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=float, default=30.0)
    parser.add_argument("--interval", type=float, default=40.0)
    parser.add_argument("--out-dir", default=str(OUT_DIR))
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = out_dir / f"soak_{stamp}.jsonl"

    deadline = time.monotonic() + args.minutes * 60.0
    rows: list[dict] = []
    started = now()
    with httpx.Client(timeout=300.0, trust_env=False) as client, jsonl_path.open("w", encoding="utf-8") as fh:
        index = 0
        while time.monotonic() < deadline:
            index += 1
            row: dict = {"n": index, "started_at_utc": now()}
            t0 = time.perf_counter()
            try:
                status = client.get(f"{BASE}/api/v2/device/status").json()
                row["device_online"] = bool(status["device"].get("online"))
                row["camera_online"] = bool(status["camera"].get("online"))
                row["free_psram"] = status["device"].get("free_psram")
                row["free_internal"] = status["device"].get("free_internal")
                row["device_frames_ok"] = (status["device"].get("stats") or {}).get("frames_ok")
                row["device_frames_failed"] = (status["device"].get("stats") or {}).get("frames_failed")
                row["privacy_config_version"] = status["privacy"].get("config_version")
                row["device_synced"] = status["privacy"].get("device_synced")
                row["capture_started"] = now()
                cap_t0 = time.perf_counter()
                result = client.post(f"{BASE}/api/v2/captures?authorize_cloud=true&process=true").json()
                row["capture_ms"] = int((time.perf_counter() - cap_t0) * 1000)
                capture = result.get("capture") or {}
                vision = result.get("vision") or {}
                row["capture_id"] = capture.get("id")
                row["privacy_status"] = capture.get("privacy_status")
                row["processing_status"] = capture.get("processing_status")
                row["vision_ok"] = bool(vision.get("ok"))
                row["vision_stage"] = vision.get("stage")
                row["vision_error"] = vision.get("error")
                row["detections_count"] = capture.get("detections_count")
                # capture detail carries device evidence + observation identity statuses
                try:
                    detail = client.get(f"{BASE}/api/v2/captures/{capture.get('id')}").json()
                    detections = detail.get("detections") or []
                    row["observations"] = len(detections)
                    row["identity_statuses"] = sorted({d.get("link_status") for d in detections if d.get("link_status")})
                    privacy_json = json.loads(capture.get("privacy_json") or "{}")
                    device = privacy_json.get("device") or {}
                    row["device_frame_id"] = device.get("frame_id")
                    row["device_config_version"] = device.get("config_version")
                    row["mask_verified"] = device.get("mask_verified")
                    row["device_metrics"] = device.get("metrics")
                except Exception as exc:  # noqa: BLE001
                    row["detail_error"] = f"{type(exc).__name__}: {exc}"
                if index % 5 == 0:
                    v2 = client.get(f"{BASE}/api/v2/status").json()
                    row["pending"] = v2.get("pending")
                    row["objects"] = v2.get("objects")
                    row["observations_total"] = v2.get("observations")
                    row["worker"] = v2.get("worker")
                row["ok"] = bool(result.get("ok")) and bool(vision.get("ok")) and capture.get("privacy_status") == "passed"
            except Exception as exc:  # noqa: BLE001
                row["ok"] = False
                row["error"] = f"{type(exc).__name__}: {exc}"
            row["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
            row["finished_at_utc"] = now()
            rows.append(row)
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            print(json.dumps({k: row.get(k) for k in
                              ("n", "ok", "capture_ms", "privacy_status", "vision_ok", "observations", "error")},
                             ensure_ascii=False), flush=True)
            remaining = deadline - time.monotonic()
            time.sleep(max(0.0, min(args.interval, remaining)))

    def stats(key: str) -> dict:
        values = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
        if not values:
            return {}
        return {"n": len(values), "min": min(values), "mean": round(statistics.mean(values), 1),
                "p50": statistics.median(values), "max": max(values)}

    summary = {
        "started_at_utc": started,
        "finished_at_utc": now(),
        "duration_minutes": args.minutes,
        "interval_seconds": args.interval,
        "iterations": len(rows),
        "ok_iterations": sum(1 for r in rows if r.get("ok")),
        "failed_iterations": sum(1 for r in rows if not r.get("ok")),
        "privacy_passed": sum(1 for r in rows if r.get("privacy_status") == "passed"),
        "privacy_failed": sum(1 for r in rows if r.get("privacy_status") not in (None, "passed")),
        "vlm_ok": sum(1 for r in rows if r.get("vision_ok")),
        "vlm_failed": sum(1 for r in rows if r.get("vision_ok") is False),
        "observations_total_created": sum(int(r.get("observations") or 0) for r in rows),
        "mask_verified": sum(1 for r in rows if r.get("mask_verified")),
        "device_offline_events": sum(1 for r in rows if r.get("device_online") is False),
        "camera_offline_events": sum(1 for r in rows if r.get("camera_online") is False),
        "capture_ms": stats("capture_ms"),
        "free_psram": stats("free_psram"),
        "free_internal": stats("free_internal"),
        "device_stage_ms": {
            "decode": [r.get("device_metrics", {}).get("decode_ms") for r in rows if r.get("device_metrics")],
            "mask": [r.get("device_metrics", {}).get("mask_ms") for r in rows if r.get("device_metrics")],
            "encode": [r.get("device_metrics", {}).get("encode_ms") for r in rows if r.get("device_metrics")],
            "total": [r.get("device_metrics", {}).get("total_ms") for r in rows if r.get("device_metrics")],
        },
        "errors": [r.get("error") or r.get("vision_error") for r in rows if not r.get("ok")][:20],
    }
    for key in ("decode", "mask", "encode", "total"):
        values = [v for v in summary["device_stage_ms"][key] if isinstance(v, (int, float))]
        summary["device_stage_ms"][key] = {
            "n": len(values),
            "min": min(values) if values else None,
            "mean": round(statistics.mean(values), 1) if values else None,
            "max": max(values) if values else None,
        }
    summary_path = out_dir / f"soak_summary_{stamp}.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SOAK SUMMARY")
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:4000])
    print("summary:", summary_path, "jsonl:", jsonl_path)
    return 0 if summary["failed_iterations"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())