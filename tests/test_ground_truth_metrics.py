"""Unit tests for ``tools/eval_ground_truth.py`` (metric implementation only).

IMPORTANT: every event used here is a *tiny synthetic fixture* built inline to
exercise the matching arithmetic.  It is NOT a ground-truth dataset and must
never be reported as a real measurement.  The real dataset is still
``BLOCKED / AWAITING USER DATA`` (see docs/testing/ground_truth_dataset_protocol.md).
"""
from __future__ import annotations

import json

import pytest

from tools.eval_ground_truth import main, match_events


def gt(event_id, t, etype, regions=None, object_id=None):
    item = {"event_id": event_id, "t_start_s": t, "event_type": etype}
    if regions is not None:
        item["regions"] = regions
    if object_id is not None:
        item["object_id"] = object_id
    return item


def pred(event_id, t, etype, regions=None, object_id=None, confidence=0.9):
    item = {"event_id": event_id, "t_s": t, "event_type": etype, "confidence": confidence}
    if regions is not None:
        item["regions"] = regions
    if object_id is not None:
        item["object_id"] = object_id
    return item


def test_perfect_match_yields_recall_and_precision_one():
    region = [[0.1, 0.2, 0.3, 0.4]]
    result = match_events(
        [gt("g1", 10.0, "object_moved", region, "O1"), gt("g2", 60.0, "object_added", region, "O2")],
        [pred("p1", 10.4, "object_moved", region, "O1"), pred("p2", 59.8, "object_added", region, "O2")],
    )
    m = result.metrics()
    assert m["change_recall"] == 1.0
    assert m["change_precision"] == 1.0
    assert m["duplicate_event_rate"] == 0.0
    assert m["identity_association_accuracy"] == 1.0
    assert m["tp"] == 2 and m["fp"] == 0 and m["fn"] == 0
    # latencies are +0.4 s and -0.2 s -> median 0.1 s, mean 0.1 s
    assert m["event_latency_median_s"] == pytest.approx(0.1, abs=0.01)
    assert m["event_latency_mean_s"] == pytest.approx(0.1, abs=0.01)


def test_second_prediction_for_same_gt_is_duplicate_not_tp():
    region = [[0.1, 0.2, 0.3, 0.4]]
    result = match_events(
        [gt("g1", 10.0, "object_moved", region, "O1")],
        [pred("p1", 10.2, "object_moved", region, "O1"), pred("p2", 11.5, "object_moved", region, "O1")],
    )
    m = result.metrics()
    assert m["tp"] == 1
    assert m["duplicates"] == 1
    assert m["duplicate_event_rate"] == 0.5
    assert m["change_precision"] == 1.0  # duplicates are not FP, they are DER


def test_late_prediction_outside_window_is_fp_and_gt_is_fn():
    region = [[0.1, 0.2, 0.3, 0.4]]
    result = match_events(
        [gt("g1", 10.0, "object_removed", region)],
        [pred("p1", 40.0, "object_removed", region)],
        t_match=5.0,
    )
    m = result.metrics()
    assert m["change_recall"] == 0.0
    assert m["change_precision"] == 0.0
    assert m["fp"] == 1 and m["fn"] == 1


def test_region_iou_below_threshold_does_not_match():
    far_away = [[0.7, 0.7, 0.9, 0.9]]
    region = [[0.1, 0.2, 0.3, 0.4]]
    result = match_events(
        [gt("g1", 10.0, "object_moved", region)],
        [pred("p1", 10.1, "object_moved", far_away)],
        iou_threshold=0.3,
    )
    assert result.metrics()["tp"] == 0
    assert result.metrics()["fp"] == 1


def test_missing_regions_are_accepted_but_counted():
    result = match_events(
        [gt("g1", 10.0, "object_moved")],
        [pred("p1", 10.2, "object_moved")],
    )
    assert result.metrics()["tp"] == 1
    assert result.metrics()["region_missing"] == 1


def test_negative_events_ignored_by_default_and_strict_mode_counts_fp():
    base = [gt("g1", 100.0, "no_change")]
    p = [pred("p1", 100.5, "object_moved")]
    assert match_events(base, p).tp == 0  # sanity: a negative control never yields TP
    ignored = match_events(base, p, negative_policy="ignore")
    assert ignored.metrics()["fp"] == 1  # unmatched prediction is still an FP
    strict = match_events(base, p, negative_policy="strict")
    assert strict.metrics()["fp"] == 0  # explained by the negative control window


def test_identity_accuracy_only_counts_pairs_with_both_ids():
    region = [[0.1, 0.2, 0.3, 0.4]]
    result = match_events(
        [
            gt("g1", 1.0, "object_moved", region, "O1"),
            gt("g2", 2.0, "object_moved", region, "O2"),
            gt("g3", 3.0, "object_moved", region, "O3"),
        ],
        [
            pred("p1", 1.0, "object_moved", region, "O1"),
            pred("p2", 2.0, "object_moved", region, "O2"),
            pred("p3", 3.0, "object_moved", region, None),
        ],
    )
    m = result.metrics()
    assert m["tp"] == 3
    assert m["identity_association_accuracy"] == 1.0  # the null id pair is excluded


def test_occlusion_recovery_counts_matched_reappearances():
    region = [[0.2, 0.2, 0.5, 0.5]]
    result = match_events(
        [
            gt("g1", 5.0, "object_occluded", region, "O1"),
            gt("g2", 30.0, "object_reappeared", region, "O1"),
        ],
        [
            pred("p1", 5.1, "object_occluded", region, "O1"),
            pred("p2", 30.2, "object_reappeared", region, "O1"),
        ],
    )
    m = result.metrics()
    assert m["occlusion_recovery_accuracy"] == 1.0


def test_compatible_type_mapping_allows_moved_vs_replaced():
    region = [[0.1, 0.1, 0.4, 0.4]]
    result = match_events(
        [gt("g1", 10.0, "object_replaced", region)],
        [pred("p1", 10.0, "object_moved", region)],
        compatible={"object_replaced": {"object_moved"}},
    )
    assert result.metrics()["tp"] == 1


def test_cli_refuses_empty_gt(tmp_path):
    gt_file = tmp_path / "gt.json"
    pred_file = tmp_path / "pred.json"
    gt_file.write_text(json.dumps({"session_id": "s1", "events": []}), encoding="utf-8")
    pred_file.write_text(json.dumps({"session_id": "s1", "events": []}), encoding="utf-8")
    code = main(["--gt", str(gt_file), "--pred", str(pred_file)])
    assert code == 2  # must not report metrics on a BLOCKED / empty dataset


def test_cli_writes_report(tmp_path):
    gt_file = tmp_path / "gt.json"
    pred_file = tmp_path / "pred.json"
    out = tmp_path / "report.json"
    region = [[0.1, 0.1, 0.4, 0.4]]
    gt_file.write_text(
        json.dumps({"session_id": "s1", "events": [gt("g1", 10.0, "object_moved", region, "O1")]}),
        encoding="utf-8",
    )
    pred_file.write_text(
        json.dumps({"session_id": "s1", "events": [pred("p1", 10.3, "object_moved", region, "O1")]}),
        encoding="utf-8",
    )
    code = main(["--gt", str(gt_file), "--pred", str(pred_file), "--out", str(out)])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["metrics"]["change_recall"] == 1.0
    assert report["params"]["t_match_s"] == 5.0