"""Ground Truth event-match metrics for Findy change detection.

This tool computes the acceptance metrics defined in
``docs/testing/ground_truth_dataset_protocol.md`` by matching predicted change
events against annotated ground-truth events.

It is deliberately dependency-free (stdlib only) and works on the JSON formats
described there:

    GT session file:
        {"session_id": "...", "camera": "...", "scene": "...",
         "objects": [{"object_id": "O1", "category": "..."}],
         "events": [{"event_id": "g1", "t_start_s": 12.0, "event_type": "object_moved",
                     "regions": [[x1,y1,x2,y2]], "object_id": "O1"}],
         "frames": [...],   # optional, not used by this tool
         }

    Prediction file:
        {"session_id": "...",
         "events": [{"event_id": "p1", "t_s": 12.4, "event_type": "object_moved",
                     "regions": [[x1,y1,x2,y2]], "object_id": "O1"|null,
                     "confidence": 0.87}]}

Metrics
-------
Change Recall    = TP / (TP + FN)
Change Precision = TP / (TP + FP)
Duplicate Event Rate (DER) = duplicate_predictions / (TP + duplicate_predictions)
Event Latency    = median / mean of (pred.t - gt.t) over matched pairs (seconds)
Identity Association Accuracy = correct_object_id / pairs where both ids are known
Occlusion Recovery Accuracy  = recovered_reappearances / gt_reappearances

Matching rule (parameterised)
-----------------------------
A prediction matches a GT event when all hold:
  * event type is equal, or listed as compatible via ``--compatible``;
  * |pred.t - gt.t| <= ``--t-match`` seconds;
  * max region IoU >= ``--iou`` (if both sides carry regions; otherwise IoU is
    treated as satisfied and the flag ``region_missing`` is counted).

Matching is greedy: candidate pairs are sorted by (time distance, -IoU) and
consumed once.  A prediction that matches an already-consumed GT event is
counted as a duplicate (redundant upload) instead of a TP.

Usage
-----
    python tools/eval_ground_truth.py --gt gt/session.json --pred pred.json
    python tools/eval_ground_truth.py --gt gt_dir --pred pred_dir --out report.json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys
from dataclasses import dataclass, field
from typing import Any, Iterable

# Events that describe a real scene change.  ``no_change`` and
# ``irrelevant_motion`` are negative controls and never count as TP.
POSITIVE_EVENT_TYPES = {
    "object_added",
    "object_removed",
    "object_moved",
    "object_occluded",
    "object_reappeared",
    "object_replaced",
}
NEGATIVE_EVENT_TYPES = {"no_change", "irrelevant_motion", "illumination_change"}


def _iou(a: list[float], b: list[float]) -> float:
    ax1, ay1, ax2, ay2 = (float(v) for v in a)
    bx1, by1, bx2, by2 = (float(v) for v in b)
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _best_region_iou(pred_regions: list[list[float]], gt_regions: list[list[float]]) -> float | None:
    if not pred_regions or not gt_regions:
        return None
    return max(_iou(p, g) for p in pred_regions for g in gt_regions)


@dataclass
class MatchResult:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    duplicates: int = 0
    latencies: list[float] = field(default_factory=list)
    identity_pairs: int = 0
    identity_correct: int = 0
    gt_reappearances: int = 0
    recovered_reappearances: int = 0
    region_missing: int = 0
    matched_pairs: list[dict[str, Any]] = field(default_factory=list)
    unmatched_pred: list[dict[str, Any]] = field(default_factory=list)
    unmatched_gt: list[dict[str, Any]] = field(default_factory=list)

    def metrics(self) -> dict[str, Any]:
        recall = self.tp / (self.tp + self.fn) if (self.tp + self.fn) else None
        precision = self.tp / (self.tp + self.fp) if (self.tp + self.fp) else None
        denom = self.tp + self.duplicates
        der = self.duplicates / denom if denom else None
        identity = (
            self.identity_correct / self.identity_pairs if self.identity_pairs else None
        )
        recovery = (
            self.recovered_reappearances / self.gt_reappearances
            if self.gt_reappearances
            else None
        )
        return {
            "change_recall": recall,
            "change_precision": precision,
            "duplicate_event_rate": der,
            "event_latency_median_s": (
                round(statistics.median(self.latencies), 3) if self.latencies else None
            ),
            "event_latency_mean_s": (
                round(statistics.fmean(self.latencies), 3) if self.latencies else None
            ),
            "identity_association_accuracy": identity,
            "occlusion_recovery_accuracy": recovery,
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "duplicates": self.duplicates,
            "region_missing": self.region_missing,
        }


def normalise_gt_event(raw: dict[str, Any]) -> dict[str, Any]:
    t = raw.get("t_start_s", raw.get("t", raw.get("timestamp_s")))
    return {
        "event_id": str(raw.get("event_id") or raw.get("id") or ""),
        "t": float(t) if t is not None else None,
        "event_type": str(raw.get("event_type") or raw.get("type") or ""),
        "regions": raw.get("regions") or [],
        "object_id": raw.get("object_id"),
    }


def normalise_pred_event(raw: dict[str, Any]) -> dict[str, Any]:
    t = raw.get("t_s", raw.get("t", raw.get("confirmed_at_s")))
    return {
        "event_id": str(raw.get("event_id") or raw.get("id") or ""),
        "t": float(t) if t is not None else None,
        "event_type": str(raw.get("event_type") or raw.get("type") or ""),
        "regions": raw.get("regions") or [],
        "object_id": raw.get("object_id"),
        "confidence": raw.get("confidence"),
    }


def match_events(
    gt_events: Iterable[dict[str, Any]],
    pred_events: Iterable[dict[str, Any]],
    *,
    t_match: float = 5.0,
    iou_threshold: float = 0.3,
    compatible: dict[str, set[str]] | None = None,
    negative_policy: str = "ignore",
) -> MatchResult:
    """Match predictions to GT events and return the metric accumulator.

    ``negative_policy``:
      * ``ignore``  – negative GT events (no_change / irrelevant_motion) are
        not scored; predictions landing inside their window are still FP when
        unmatched against a positive event (conservative, default).
      * ``strict``  – a prediction matched to a negative GT event is an FP.
    """
    compatible = compatible or {}
    gt = [normalise_gt_event(e) for e in gt_events]
    preds = [normalise_pred_event(e) for e in pred_events]
    gt_pos = [e for e in gt if e["event_type"] in POSITIVE_EVENT_TYPES]
    gt_neg = [e for e in gt if e["event_type"] in NEGATIVE_EVENT_TYPES]

    result = MatchResult(gt_reappearances=sum(1 for e in gt_pos if e["event_type"] == "object_reappeared"))

    candidates: list[tuple[float, float, int, int, int | None]] = []
    for pi, p in enumerate(preds):
        if p["t"] is None:
            continue
        for gi, g in enumerate(gt_pos):
            if g["t"] is None:
                continue
            allowed = {g["event_type"]} | compatible.get(g["event_type"], set())
            if p["event_type"] not in allowed:
                continue
            dt = abs(p["t"] - g["t"])
            if dt > t_match:
                continue
            iou = _best_region_iou(p["regions"], g["regions"])
            if iou is None:
                # missing regions on either side: accept on time+type only
                pass
            elif iou < iou_threshold:
                continue
            candidates.append((dt, -(iou if iou is not None else 1.0), pi, gi, gi if iou is not None else -1))

    candidates.sort(key=lambda c: (c[0], c[1]))
    used_pred: set[int] = set()
    used_gt: set[int] = set()
    for dt, neg_iou, pi, gi, region_flag in candidates:
        if pi in used_pred:
            continue
        if gi in used_gt:
            # already explained by an earlier prediction -> redundant upload
            used_pred.add(pi)
            result.duplicates += 1
            result.unmatched_pred.append({**preds[pi], "reason": "duplicate_of_gt", "gt_event_id": gt_pos[gi]["event_id"]})
            continue
        used_pred.add(pi)
        used_gt.add(gi)
        result.tp += 1
        if region_flag == -1:
            result.region_missing += 1
        latency = preds[pi]["t"] - gt_pos[gi]["t"]
        result.latencies.append(latency)
        result.matched_pairs.append(
            {
                "gt_event_id": gt_pos[gi]["event_id"],
                "pred_event_id": preds[pi]["event_id"],
                "latency_s": round(latency, 3),
                "iou": None if region_flag == -1 else round(-neg_iou, 4),
                "gt_type": gt_pos[gi]["event_type"],
                "pred_type": preds[pi]["event_type"],
            }
        )
        if gt_pos[gi]["object_id"] and preds[pi]["object_id"]:
            result.identity_pairs += 1
            if str(gt_pos[gi]["object_id"]) == str(preds[pi]["object_id"]):
                result.identity_correct += 1
        if gt_pos[gi]["event_type"] == "object_reappeared":
            result.recovered_reappearances += 1

    for pi, p in enumerate(preds):
        if pi in used_pred:
            continue
        matched_negative = False
        if negative_policy == "strict":
            for g in gt_neg:
                if g["t"] is None or p["t"] is None:
                    continue
                if abs(p["t"] - g["t"]) <= t_match:
                    matched_negative = True
                    break
        if not matched_negative:
            result.fp += 1
            result.unmatched_pred.append({**p, "reason": "no_gt_match"})

    for gi, g in enumerate(gt_pos):
        if gi not in used_gt:
            result.fn += 1
            result.unmatched_gt.append(g)
    return result


def _load(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _expand(paths: list[str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        if os.path.isdir(p):
            out.extend(sorted(glob.glob(os.path.join(p, "**", "*.json"), recursive=True)))
        else:
            out.append(p)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Findy change detection against ground truth")
    parser.add_argument("--gt", action="append", required=True, help="GT session JSON file or directory")
    parser.add_argument("--pred", action="append", required=True, help="prediction JSON file or directory")
    parser.add_argument("--out", default=None, help="write the full report JSON here")
    parser.add_argument("--t-match", type=float, default=5.0, dest="t_match")
    parser.add_argument("--iou", type=float, default=0.3)
    parser.add_argument(
        "--compatible",
        action="append",
        default=[],
        help="extra type compatibility, e.g. object_moved=object_replaced",
    )
    parser.add_argument("--negative-policy", choices=["ignore", "strict"], default="ignore")
    parser.add_argument("--allow-empty-go", action="store_true", help="do not fail when no GT events exist")
    args = parser.parse_args(argv)

    gt_files = _expand(args.gt)
    pred_files = _expand(args.pred)
    compatible: dict[str, set[str]] = {}
    for item in args.compatible:
        left, _, right = item.partition("=")
        compatible.setdefault(left.strip(), set()).add(right.strip())

    gt_events: list[dict[str, Any]] = []
    pred_events: list[dict[str, Any]] = []
    for f in gt_files:
        payload = _load(f)
        for e in payload.get("events") or []:
            gt_events.append({**e, "_source": os.path.basename(f)})
    for f in pred_files:
        payload = _load(f)
        for e in payload.get("events") or []:
            pred_events.append({**e, "_source": os.path.basename(f)})

    if not gt_events and not args.allow_empty_go:
        print(
            "ERROR: no ground-truth events found. The dataset is likely still "
            "BLOCKED / AWAITING USER DATA; refusing to report metrics on an empty GT.",
            file=sys.stderr,
        )
        return 2

    result = match_events(
        gt_events,
        pred_events,
        t_match=args.t_match,
        iou_threshold=args.iou,
        compatible=compatible,
        negative_policy=args.negative_policy,
    )
    report = {
        "gt_files": [os.path.abspath(f) for f in gt_files],
        "pred_files": [os.path.abspath(f) for f in pred_files],
        "params": {
            "t_match_s": args.t_match,
            "iou_threshold": args.iou,
            "compatible": {k: sorted(v) for k, v in compatible.items()},
            "negative_policy": args.negative_policy,
        },
        "metrics": result.metrics(),
        "matched_pairs": result.matched_pairs,
        "unmatched_predictions": result.unmatched_pred,
        "unmatched_gt": result.unmatched_gt,
    }
    print(json.dumps(report["metrics"], ensure_ascii=False, indent=2))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        print(f"report written: {args.out}")
    return 0 if result.tp > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())