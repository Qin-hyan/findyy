"""Live check for the adaptive cadence motion trigger.

Run while somebody moves an object / waves a hand in front of the camera:
polls /api/v2/service/status and reports whether the movement burst started,
how many high-rate local frames were captured, how many observations were
committed, and whether the committed capture carries motion evidence.

Usage: .venv314\\Scripts\\python.exe tools\\verify_motion_trigger.py --seconds 25
"""

from __future__ import annotations

import argparse
import json
import time

import httpx

BASE = "http://127.0.0.1:8765"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=25.0)
    args = parser.parse_args()
    deadline = time.monotonic() + args.seconds
    peak = {"score": 0.0, "regions": 0, "moving": False}
    bursts = 0
    commits: set[int] = set()
    reasons: set[str] = set()
    samples = 0
    with httpx.Client(timeout=20.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            samples += 1
            try:
                status = client.get(f"{BASE}/api/v2/service/status").json()["service"]
            except Exception as exc:  # noqa: BLE001
                print("status error:", exc)
                time.sleep(0.5)
                continue
            cadence = status.get("cadence") or {}
            score = cadence.get("motion_score") or 0.0
            if score > peak["score"]:
                peak = {"score": score, "regions": cadence.get("motion_regions") or 0,
                        "moving": bool(cadence.get("in_motion"))}
            if cadence.get("in_motion"):
                bursts = max(bursts, int(cadence.get("burst_started_at") is not None))
            if cadence.get("last_commit_reason"):
                reasons.add(str(cadence["last_commit_reason"]))
            if status.get("last_capture_id"):
                commits.add(int(status["last_capture_id"]))
            print(json.dumps({
                "t": round(time.monotonic() - (deadline - args.seconds), 1),
                "tier": cadence.get("tier"),
                "in_motion": cadence.get("in_motion"),
                "score": score,
                "regions": cadence.get("motion_regions"),
                "burst_captures": cadence.get("burst_captures"),
                "last_commit_reason": cadence.get("last_commit_reason"),
                "cycles": status.get("cycles"),
            }, ensure_ascii=False), flush=True)
            time.sleep(1.0)

    # inspect the most recent capture's stored motion evidence
    motion_evidence = None
    try:
        with httpx.Client(timeout=20.0, trust_env=False) as client:
            captures = client.get(f"{BASE}/api/v2/captures?limit=3").json()["captures"]
            for capture in captures:
                quality = capture.get("quality_json")
                if isinstance(quality, str):
                    try:
                        quality = json.loads(quality)
                    except ValueError:
                        quality = None
                if isinstance(quality, dict) and quality.get("motion"):
                    motion_evidence = {
                        "capture_id": capture.get("id"),
                        "motion": quality["motion"],
                    }
                    break
    except Exception:  # noqa: BLE001
        pass

    report = {
        "samples": samples,
        "peak_motion_score": peak["score"],
        "peak_regions": peak["regions"],
        "motion_triggered": bool(bursts or reasons),
        "commit_reasons": sorted(reasons),
        "distinct_capture_ids": sorted(commits),
        "motion_evidence_on_capture": motion_evidence,
        "result": "PASS" if (bursts or reasons) else "FAIL",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["result"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())