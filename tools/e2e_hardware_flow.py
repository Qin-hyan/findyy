"""End-to-end acceptance flow for the Findy M2 real-hardware chain (HTTP only).

Exercises the product exactly as a user would, through the existing v8 API:
    device status -> fresh observation (camera -> ESP32 mask -> VLM)
    -> pick a new pending observation -> Claim (creates Object)
    -> object detail / timeline / last-seen
    -> another observation -> check the same Object gets the new observation
       (auto-link) or that it stays pending with candidates (no silent merge)

Writes machine-readable evidence to docs/evidence/m2_privacy/e2e_flow_*.json.
Never writes raw camera frames; only references capture ids / masked images.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8765"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def api(client: httpx.Client, method: str, path: str, **kwargs):
    response = client.request(method, BASE + path, **kwargs)
    if response.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {response.status_code}: {response.text[:400]}")
    return response.json()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="docs/evidence/m2_privacy")
    parser.add_argument("--captures", type=int, default=2, help="number of follow-up captures")
    parser.add_argument("--capture-wait", type=float, default=2.0)
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"started_at_utc": now(), "base": BASE, "checks": {}, "steps": []}
    errors: list[str] = []

    with httpx.Client(timeout=300.0, trust_env=False) as client:
        # 0) device / camera / privacy state
        status = api(client, "GET", "/api/v2/device/status")
        report["device_status"] = {
            "device_online": status["device"].get("online"),
            "firmware": status["device"].get("firmware"),
            "device": status["device"].get("device_name"),
            "capabilities": status["device"].get("capabilities"),
            "dynamic_detection": status["device"].get("dynamic_detection"),
            "camera_online": status["camera"].get("online"),
            "camera": status["camera"].get("device_name"),
            "resolution": [status["camera"].get("width"), status["camera"].get("height")],
            "privacy_config_version": status["privacy"].get("config_version"),
            "device_synced": status["privacy"].get("device_synced"),
            "regions": status["privacy"].get("regions"),
            "upload_authorized": status["privacy"].get("upload_authorized"),
            "stats": status["device"].get("stats"),
        }
        report["checks"]["device_online"] = bool(status["device"].get("online"))
        report["checks"]["camera_online"] = bool(status["camera"].get("online"))
        report["checks"]["device_mask_capable"] = bool(
            (status["device"].get("capabilities") or {}).get("fixed_region_mask")
        )
        if not all(report["checks"][k] for k in ("device_online", "camera_online", "device_mask_capable")):
            errors.append("设备/摄像头未就绪，无法执行端到端流程")

        # 1) first real observation
        first = api(client, "POST", "/api/v2/captures?authorize_cloud=true&process=true")
        capture = first.get("capture") or {}
        vision = first.get("vision") or {}
        capture_id = capture.get("id")
        report["steps"].append({"step": "first_capture", "capture_id": capture_id,
                                "privacy_status": capture.get("privacy_status"),
                                "processing_status": capture.get("processing_status"),
                                "vision_ok": vision.get("ok"), "vision_status": vision.get("status")})
        report["checks"]["first_capture_ok"] = bool(first.get("ok"))
        report["checks"]["first_capture_privacy_passed"] = capture.get("privacy_status") == "passed"
        report["checks"]["real_vlm_ok"] = bool(vision.get("ok"))
        if not first.get("ok") or not vision.get("ok"):
            errors.append(f"第一次真实观察失败: {vision.get('error')}")

        # 2) pick a pending observation created by that capture and claim it
        pending = api(client, "GET", f"/api/v2/pending?limit=200")
        items = [i for i in pending.get("items", []) if int(i.get("capture_id") or 0) == int(capture_id or 0)]
        claim_target = None
        for item in items:
            if item.get("category") and item.get("recognition_status") == "recognized":
                claim_target = item
                break
        if claim_target is None and items:
            claim_target = items[0]
        report["checks"]["pending_after_first_capture"] = len(items)
        claimed_object = None
        if claim_target is not None:
            display = f"测试物品 {claim_target.get('category')} #{int(time.time()) % 1000}"
            claim = api(client, "POST", f"/api/v2/observations/{claim_target['observation_uid']}/claim",
                        json={"name": display, "backfill": True})
            claimed_object = {"object_uid": claim.get("object_uid") or (claim.get("object") or {}).get("object_uid")}
            object_uid = claimed_object.get("object_uid")
            report["steps"].append({"step": "claim", "observation_uid": claim_target["observation_uid"],
                                    "object_uid": object_uid, "name": display,
                                    "category": claim_target.get("category")})
            report["checks"]["claim_created_object"] = bool(object_uid)
            if object_uid:
                detail = api(client, "GET", f"/api/v2/objects/{object_uid}")
                timeline = api(client, "GET", f"/api/v2/objects/{object_uid}/timeline")
                last_seen = api(client, "GET", f"/api/v2/objects/{object_uid}/last-seen")
                report["object_after_claim"] = {
                    "object_uid": object_uid,
                    "display_name": (detail.get("object") or {}).get("display_name"),
                    "observation_count": (detail.get("object") or {}).get("observation_count"),
                    "timeline_observations": len(timeline.get("observations") or []),
                    "last_seen": last_seen,
                }
                report["checks"]["object_visible"] = bool((detail.get("object") or {}).get("object_uid"))
                report["checks"]["timeline_has_claim"] = len(timeline.get("observations") or []) >= 1
        else:
            errors.append("第一次观察没有产生可认领的 Observation")
            report["checks"]["claim_created_object"] = False

        # 3) follow-up observations: expect either auto-link to the claimed object
        #    (evidence sufficient) or a pending observation with candidates (no blind merge)
        linked = 0
        pending_followups = 0
        followups = []
        for index in range(max(0, args.captures)):
            time.sleep(args.capture_wait)
            result = api(client, "POST", "/api/v2/captures?authorize_cloud=true&process=true")
            cap = result.get("capture") or {}
            vis = result.get("vision") or {}
            new_capture_id = cap.get("id")
            observations = api(client, "GET", f"/api/v2/observations?limit=200")
            obs = [o for o in observations.get("items", observations.get("observations", []))
                   if int(o.get("capture_id") or 0) == int(new_capture_id or 0)]
            same_object = [o for o in obs if claimed_object and o.get("object_uid") == claimed_object.get("object_uid")]
            if same_object:
                linked += 1
            unresolved = [o for o in obs if not o.get("object_uid")]
            if unresolved:
                pending_followups += 1
            followups.append({
                "capture_id": new_capture_id,
                "vision_ok": vis.get("ok"),
                "observations": len(obs),
                "linked_to_claimed_object": len(same_object),
                "unresolved": len(unresolved),
                "identity_statuses": sorted({o.get("identity_status") for o in obs}),
            })
        report["followups"] = followups
        report["checks"]["followup_captures"] = len(followups)
        report["checks"]["followup_linked_or_pending"] = (linked + pending_followups) > 0
        report["followup_linked_captures"] = linked
        report["followup_pending_captures"] = pending_followups

        # 4) pending queue is still the single place for unknown observations
        pending_after = api(client, "GET", "/api/v2/pending?limit=5")
        report["pending_after"] = pending_after.get("count", len(pending_after.get("items", [])))
        report["checks"]["pending_queue_available"] = True

    report["errors"] = errors
    report["finished_at_utc"] = now()
    passed = all(bool(v) for v in report["checks"].values()) and not errors
    report["result"] = "PASS" if passed else "FAIL"
    out = out_dir / f"e2e_flow_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("result", "checks", "errors")}, ensure_ascii=False, indent=2))
    print("evidence:", out)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())