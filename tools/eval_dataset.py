"""Findy 数据集评估：无模型统计 + 防泄漏检查 + 外部检测结果指标。

两种用法：
  1) 纯数据评估（不需要模型）：读取 manifest.jsonl / labels / splits.json，
     统计类别/实例/条件覆盖，检查 burst、identity 是否跨 split，输出可评估性结论；
  2) 提供 `--detections` 时计算检测指标：Precision/Recall/mAP@0.5、
     小目标（面积 <1%）Recall、逐类指标。指标用纯 Python 实现，不引入新依赖。

诚实性约束：没有标注 / 没有检测结果时明确写 NOT VERIFIED，绝不编造数字。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # 同时支持脚本运行与包导入
    from . import dataset_manifest as dm
except ImportError:  # pragma: no cover - 脚本直接运行
    import dataset_manifest as dm  # type: ignore[no-redef]

SMALL_OBJECT_AREA_RATIO = 0.01
DEFAULT_IOU_THRESHOLD = 0.5
DEFAULT_SCORE_THRESHOLD = 0.5


# ---------------------------------------------------------------------------
# 读取输入
# ---------------------------------------------------------------------------


def _display_path(path: Path | None) -> str | None:
    if path is None:
        return None
    repo_root = Path(__file__).resolve().parent.parent
    try:
        return path.resolve().relative_to(repo_root).as_posix()
    except ValueError:
        return path.name


def load_manifest(path: Path) -> list[dict[str, Any]]:
    records = dm.load_manifest_jsonl(path)
    if not records:
        raise dm.DatasetError(f"manifest 为空: {path}")
    required = {"image_id", "rel_path", "sha256", "width", "height", "captured_at", "session_id", "split", "burst_id"}
    for record in records:
        missing = required - set(record)
        if missing:
            raise dm.DatasetError(f"manifest 记录 {record.get('image_id')!r} 缺少字段: {sorted(missing)}")
        rel_path = str(record["rel_path"])
        if dm.ABS_PATH_RE.match(rel_path) or ".." in Path(rel_path).parts:
            raise dm.DatasetError(f"manifest 记录 {record['image_id']} 的 rel_path 非法: {rel_path!r}")
    return records


def load_splits(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise dm.DatasetError(f"splits 不存在: {path}")
    try:
        splits = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise dm.DatasetError(f"splits 不是合法 JSON: {exc}") from exc
    if not isinstance(splits, dict) or "standard" not in splits:
        raise dm.DatasetError(f"splits 缺少 standard 划分: {path}")
    return splits


def load_labels(
    labels_dir: Path,
    manifest: list[dict[str, Any]],
    classes: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    images_by_id = {record["image_id"]: record for record in manifest}
    return dm.load_annotations(labels_dir, images_by_id, classes)


# ---------------------------------------------------------------------------
# 统计 / 泄漏 / 可评估性
# ---------------------------------------------------------------------------


def dataset_statistics(
    manifest: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    splits: dict[str, Any],
    classes: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    instances = [inst for label in labels.values() for inst in label["instances"]]
    class_counts = Counter(inst["class_zh"] for inst in instances)
    class_images = Counter()
    for label in labels.values():
        class_images.update({inst["class_zh"] for inst in label["instances"]})
    condition_counts = {
        key: dict(sorted(Counter(record["conditions"][key] for record in manifest).items()))
        for key in dm.CONDITION_KEYS
    }
    split_counts: dict[str, dict[str, int]] = {}
    for split in dm.SPLIT_LABELS:
        split_records = [record for record in manifest if record["split"] == split]
        split_counts[split] = {
            "images": len(split_records),
            "labeled_images": sum(1 for record in split_records if record.get("labeled")),
            "instances": sum(int(record.get("instance_count") or 0) for record in split_records),
        }
    identities = Counter(inst["identity_id"] for inst in instances)
    total = len(manifest)
    labeled = len(labels)
    return {
        "images": {
            "total": total,
            "labeled": labeled,
            "unlabeled": total - labeled,
            "labeled_ratio": round(labeled / total, 4) if total else 0.0,
        },
        "instances": {
            "total": len(instances),
            "by_class": dict(sorted(class_counts.items())),
            "images_by_class": dict(sorted(class_images.items())),
            "classes_with_instances": len(class_counts),
        },
        "conditions": condition_counts,
        "sources": dict(sorted(Counter(record.get("source") or "unknown" for record in manifest).items())),
        "license_status": dict(sorted(Counter(record.get("license_status") or "unknown" for record in manifest).items())),
        "sessions": dict(sorted(Counter(record["session_id"] for record in manifest).items())),
        "splits": split_counts,
        "bursts": {
            "count": len({record["burst_id"] for record in manifest}),
            "from_splits_json": len(splits.get("bursts") or []),
        },
        "identities": {
            "count": len(identities),
            "with_multiple_observations": sum(1 for n in identities.values() if n >= 2),
        },
        "labels": {
            "annotators": dict(sorted(Counter(label["annotator"] for label in labels.values()).items())),
            "verified_images": sum(1 for label in labels.values() if label["verified"]),
            "versions": dict(sorted(Counter(str(label["label_version"]) for label in labels.values()).items())),
        },
        "catalog": {"classes_total": len(classes)},
    }


def check_leakage(
    manifest: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    splits: dict[str, Any],
) -> dict[str, Any]:
    split_of = {record["image_id"]: record["split"] for record in manifest}
    bursts = splits.get("bursts") or []
    burst_splits: dict[str, set[str]] = defaultdict(set)
    for burst in bursts:
        for image_id in burst.get("image_ids") or []:
            if image_id in split_of:
                burst_splits[burst["burst_id"]].add(split_of[image_id])
    burst_leaks = [
        {"burst_id": burst_id, "splits": sorted(values)}
        for burst_id, values in sorted(burst_splits.items())
        if len(values) > 1
    ]

    identity_splits: dict[str, set[str]] = defaultdict(set)
    for image_id, label in labels.items():
        for inst in label["instances"]:
            identity_splits[inst["identity_id"]].add(split_of.get(image_id, "unknown"))
    identity_leaks = [
        {"identity_id": identity_id, "splits": sorted(values)}
        for identity_id, values in sorted(identity_splits.items())
        if len(values) > 1
    ]

    temporal = splits.get("temporal_reid") or {}
    gallery = set(temporal.get("gallery") or [])
    query = set(temporal.get("query") or [])
    shared_between_roles = sorted(gallery & query)
    captured = {record["image_id"]: record["captured_at"] for record in manifest}
    future_leaks: list[dict[str, Any]] = []
    per_identity_overlap: dict[str, list[str]] = {}
    for identity_id, info in sorted((temporal.get("identities") or {}).items()):
        if info.get("status") != "OK":
            continue
        identity_gallery = set(info.get("gallery") or [])
        identity_query = set(info.get("query") or [])
        overlap = sorted(identity_gallery & identity_query)
        if overlap:
            per_identity_overlap[identity_id] = overlap
        gallery_times = [captured[image_id] for image_id in identity_gallery if image_id in captured]
        query_times = [captured[image_id] for image_id in identity_query if image_id in captured]
        if not gallery_times or not query_times:
            continue
        if max(gallery_times) >= min(query_times):
            future_leaks.append(
                {"identity_id": identity_id, "last_gallery": max(gallery_times), "first_query": min(query_times)}
            )

    standard_ok = not burst_leaks
    temporal_ok = not per_identity_overlap and not future_leaks
    return {
        "standard": {
            "status": "OK" if standard_ok else "LEAK",
            "bursts_across_splits": burst_leaks,
            "identities_across_splits": identity_leaks,
            "identity_leakage_count": len(identity_leaks),
            "notes": (
                "标准划分以 burst 为最小不可拆分单元，burst 不得跨 split；"
                "同一 identity 跨 split 属于物体级泄漏，仅供检测/分类参考，"
                "跨时段 re-ID 请使用 temporal_reid 划分。"
            ),
        },
        "temporal_reid": {
            "status": "OK" if temporal_ok else "LEAK",
            "gallery_query_overlap": shared_between_roles,
            "per_identity_overlap": per_identity_overlap,
            "future_leakage": future_leaks,
            "declared_status": temporal.get("status"),
            "notes": (
                "同一张图可以同时是 A 身份的 gallery 和 B 身份的 query（全局交集不是泄漏）；"
                "泄漏判定按 identity：同一身份的 gallery/query 不得重叠，且 gallery 时间必须早于 query。"
            ),
        },
    }


def compute_evaluability(
    manifest: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    splits: dict[str, Any],
    detections_supplied: bool,
) -> dict[str, Any]:
    instances = [inst for label in labels.values() for inst in label["instances"]]
    class_counts = Counter(inst["class_zh"] for inst in instances)
    verified_images = sum(1 for label in labels.values() if label["verified"])
    temporal_status = (splits.get("temporal_reid") or {}).get("status", "INSUFFICIENT_IDENTITY_OBSERVATIONS")
    conditions = {
        key: sum(1 for record in manifest if record["conditions"][key] != "unknown") for key in dm.CONDITION_KEYS
    }

    if not labels:
        detection_status = "NOT_VERIFIED"
        detection_reason = "没有任何标注文件；检测指标无法计算（没有 ground truth）"
    elif not instances:
        detection_status = "NOT_VERIFIED"
        detection_reason = "标注文件存在但没有实例；检测指标无法计算"
    elif not detections_supplied:
        detection_status = "NOT_VERIFIED"
        detection_reason = "未提供 --detections 外部检测结果；未计算检测指标"
    else:
        detection_status = "READY"
        detection_reason = "标注与检测结果均已提供"

    return {
        "detection": {
            "status": detection_status,
            "reason": detection_reason,
            "labeled_images": len(labels),
            "labeled_instances": len(instances),
            "classes_with_instances": dict(sorted(class_counts.items())),
            "verified_images": verified_images,
            "verified_note": (
                "verified=false 的标注只能作为 AI 辅助初标，不能当作人工确认的 ground truth；"
                "当前验证状态见 dataset_statistics.labels"
            ),
        },
        "temporal_reid": {
            "status": temporal_status,
            "gallery_images": len((splits.get("temporal_reid") or {}).get("gallery") or []),
            "query_images": len((splits.get("temporal_reid") or {}).get("query") or []),
        },
        "condition_coverage": {
            "non_unknown_counts": conditions,
            "total_images": len(manifest),
            "note": "unknown 表示未记录现场条件，不是伪造为 normal/bright",
        },
    }


# ---------------------------------------------------------------------------
# 检测指标
# ---------------------------------------------------------------------------


def iou_px(box_a: list[float], box_b: list[float]) -> float:
    ax1, ay1, ax2, ay2 = (float(v) for v in box_a)
    bx1, by1, bx2, by2 = (float(v) for v in box_b)
    inter_x1, inter_y1 = max(ax1, bx1), max(ay1, by1)
    inter_x2, inter_y2 = min(ax2, bx2), min(ay2, by2)
    inter_w, inter_h = max(0.0, inter_x2 - inter_x1), max(0.0, inter_y2 - inter_y1)
    intersection = inter_w * inter_h
    if intersection <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def average_precision(tp_flags: list[int], n_gt: int) -> float | None:
    """all-point 插值 AP：输入已按分数降序的 TP/FP 序列。

    只对实际达到的 recall 区间积分（不做 recall=1 的人为外推），
    这样“漏检一半 GT”不会被插值粉饰成高 AP。
    """
    if n_gt <= 0:
        return None
    precisions: list[float] = []
    recalls: list[float] = []
    cum_tp = 0
    for index, flag in enumerate(tp_flags, 1):
        cum_tp += int(flag)
        precisions.append(cum_tp / index)
        recalls.append(cum_tp / n_gt)
    mrec = [0.0, *recalls]
    mpre = [0.0, *precisions]
    for i in range(len(mpre) - 2, -1, -1):
        mpre[i] = max(mpre[i], mpre[i + 1])
    return sum((mrec[i] - mrec[i - 1]) * mpre[i] for i in range(1, len(mrec)))


def _clamp_bbox(bbox: list[float], width: int, height: int) -> list[float] | None:
    x1, y1, x2, y2 = (float(v) for v in bbox)
    x1, y1 = max(0.0, x1), max(0.0, y1)
    x2, y2 = min(float(width), x2), min(float(height), y2)
    if x2 - x1 < 1.0 or y2 - y1 < 1.0:
        return None
    return [x1, y1, x2, y2]


def normalize_detections(
    detections: dict[str, list[dict[str, Any]]],
    manifest_by_id: dict[str, dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    classes: dict[str, dict[str, Any]],
    *,
    score_threshold: float,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """校验/裁剪检测结果，排除未标注图像，返回 (image_id -> 有效检测, 统计信息)。"""
    normalized: dict[str, list[dict[str, Any]]] = {}
    stats = {
        "images_supplied": len(detections),
        "detections_supplied": sum(len(items) for items in detections.values()),
        "images_unknown": [],
        "images_excluded_unlabeled": [],
        "detections_excluded_unlabeled": 0,
        "detections_dropped_invalid": 0,
        "detections_ignored_out_of_scope": 0,
    }
    for image_id in sorted(detections):
        if image_id not in manifest_by_id:
            stats["images_unknown"].append(image_id)
            continue
        if image_id not in labels:
            stats["images_excluded_unlabeled"].append(image_id)
            stats["detections_excluded_unlabeled"] += len(detections[image_id])
            continue
        record = manifest_by_id[image_id]
        width, height = int(record["width"]), int(record["height"])
        valid: list[dict[str, Any]] = []
        for det in detections[image_id]:
            class_zh = det.get("class_zh")
            if class_zh not in classes:
                raise dm.DatasetError(f"检测结果 {image_id} 含未知类别 {class_zh!r}（不在 config/objects.yaml）")
            if classes[class_zh]["context_only"]:
                stats["detections_ignored_out_of_scope"] += 1
                continue
            score = det.get("score")
            if not isinstance(score, (int, float)) or not math.isfinite(score) or not (0.0 <= float(score) <= 1.0):
                stats["detections_dropped_invalid"] += 1
                continue
            bbox = det.get("bbox_px")
            if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and math.isfinite(v) for v in bbox
            ):
                raise dm.DatasetError(f"检测结果 {image_id} 的 bbox_px 必须是 4 个数值")
            clamped = _clamp_bbox([float(v) for v in bbox], width, height)
            if clamped is None:
                stats["detections_dropped_invalid"] += 1
                continue
            valid.append({"class_zh": class_zh, "score": float(score), "bbox_px": clamped})
        normalized[image_id] = valid
    return normalized, stats


def compute_detection_metrics(
    manifest: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    detections: dict[str, list[dict[str, Any]]],
    classes: dict[str, dict[str, Any]],
    *,
    iou_threshold: float = DEFAULT_IOU_THRESHOLD,
    score_threshold: float = DEFAULT_SCORE_THRESHOLD,
) -> dict[str, Any]:
    manifest_by_id = {record["image_id"]: record for record in manifest}
    normalized, det_stats = normalize_detections(
        detections, manifest_by_id, labels, classes, score_threshold=score_threshold
    )
    if det_stats["images_unknown"]:
        raise dm.DatasetError(
            f"检测结果引用了 manifest 中不存在的图像: {det_stats['images_unknown'][:5]}"
        )

    # ground truth：只使用已标注图像
    gt_by_class: dict[str, dict[str, list[list[float]]]] = defaultdict(lambda: defaultdict(list))
    gt_counts: Counter[str] = Counter()
    small_gt: list[tuple[str, str, int]] = []  # (class, image_id, 类内下标)
    for image_id, label in labels.items():
        record = manifest_by_id[image_id]
        width, height = int(record["width"]), int(record["height"])
        image_area = float(max(width * height, 1))
        for inst in label["instances"]:
            class_zh = inst["class_zh"]
            index = len(gt_by_class[class_zh][image_id])
            gt_by_class[class_zh][image_id].append([float(v) for v in inst["bbox_px"]])
            gt_counts[class_zh] += 1
            x1, y1, x2, y2 = (float(v) for v in inst["bbox_px"])
            if (x2 - x1) * (y2 - y1) / image_area < SMALL_OBJECT_AREA_RATIO:
                small_gt.append((class_zh, image_id, index))

    matchable_classes = sorted(gt_counts)
    scoped_dets = {
        image_id: [det for det in dets if det["class_zh"] in gt_counts]
        for image_id, dets in normalized.items()
    }
    det_stats["detections_ignored_out_of_scope"] += sum(
        len(dets) for dets in normalized.values()
    ) - sum(len(dets) for dets in scoped_dets.values())
    det_stats["detections_evaluated"] = sum(len(dets) for dets in scoped_dets.values())
    det_stats["images_evaluated"] = len([image_id for image_id in scoped_dets if image_id in labels])

    per_class: dict[str, Any] = {}
    det_records: list[tuple[str, str, float, bool]] = []  # class, image, score, tp
    matched_gt_at_threshold: set[tuple[str, str, int]] = set()
    for class_zh in matchable_classes:
        image_gt = gt_by_class[class_zh]
        dets: list[tuple[float, str, list[float]]] = []
        for image_id, items in scoped_dets.items():
            for det in items:
                if det["class_zh"] == class_zh:
                    dets.append((det["score"], image_id, det["bbox_px"]))
        dets.sort(key=lambda item: (-item[0], item[1], tuple(item[2])))
        matched: set[tuple[str, int]] = set()
        tp_flags: list[int] = []
        class_tp_at_threshold = 0
        for score, image_id, bbox in dets:
            best_iou, best_index = 0.0, -1
            for index, gt_box in enumerate(image_gt.get(image_id, [])):
                if (image_id, index) in matched:
                    continue
                overlap = iou_px(bbox, gt_box)
                if overlap > best_iou:
                    best_iou, best_index = overlap, index
            is_tp = best_iou >= iou_threshold
            if is_tp:
                matched.add((image_id, best_index))
                if score >= score_threshold:
                    matched_gt_at_threshold.add((class_zh, image_id, best_index))
                    class_tp_at_threshold += 1
            tp_flags.append(1 if is_tp else 0)
            det_records.append((class_zh, image_id, score, is_tp))
        n_gt = gt_counts[class_zh]
        ap = average_precision(tp_flags, n_gt)
        class_fp_at_threshold = sum(
            1 for score, _image_id, _bbox in dets if score >= score_threshold
        ) - class_tp_at_threshold
        per_class[class_zh] = {
            "gt": n_gt,
            "detections": len(dets),
            "detections_at_threshold": sum(1 for score, _i, _b in dets if score >= score_threshold),
            "tp_at_threshold": class_tp_at_threshold,
            "fp_at_threshold": class_fp_at_threshold,
            "fn_at_threshold": n_gt - class_tp_at_threshold,
            "precision_at_threshold": round(class_tp_at_threshold / max(class_tp_at_threshold + class_fp_at_threshold, 1), 6),
            "recall_at_threshold": round(class_tp_at_threshold / max(n_gt, 1), 6),
            "ap50": round(ap, 6) if ap is not None else None,
        }

    tp_all = sum(1 for _c, _i, score, is_tp in det_records if score >= score_threshold and is_tp)
    fp_all = sum(1 for _c, _i, score, is_tp in det_records if score >= score_threshold and not is_tp)
    n_gt_all = sum(gt_counts.values())
    fn_all = n_gt_all - tp_all
    aps = [entry["ap50"] for entry in per_class.values() if entry["ap50"] is not None]
    small_matched = sum(1 for key in small_gt if key in matched_gt_at_threshold)

    return {
        "status": "VERIFIED" if n_gt_all else "NOT_VERIFIED",
        "reason": None if n_gt_all else "没有可评估的 ground truth 实例",
        "iou_threshold": iou_threshold,
        "score_threshold": score_threshold,
        "images": det_stats,
        "ground_truth": {
            "instances": n_gt_all,
            "classes": len(gt_counts),
            "by_class": dict(sorted(gt_counts.items())),
            "small_instances": len(small_gt),
            "small_object_area_ratio_threshold": SMALL_OBJECT_AREA_RATIO,
        },
        "mAP@0.5": round(sum(aps) / len(aps), 6) if aps else None,
        "macro": {
            "classes_evaluated": len(matchable_classes),
            "mean_ap50": round(sum(aps) / len(aps), 6) if aps else None,
        },
        "micro_at_threshold": {
            "tp": tp_all,
            "fp": fp_all,
            "fn": fn_all,
            "precision": round(tp_all / max(tp_all + fp_all, 1), 6),
            "recall": round(tp_all / max(n_gt_all, 1), 6),
        },
        "small_object_recall": {
            "gt": len(small_gt),
            "matched_at_threshold": small_matched,
            "recall": round(small_matched / len(small_gt), 6) if small_gt else None,
        },
        "per_class": per_class,
        "notes": [
            "只评估有标注的图像；未标注图像的检测结果不参与指标计算。",
            "检测目标类不在标注 ground truth 中时，该图/类的检测被忽略并计数（images/detections_ignored_out_of_scope）。",
            "micro P/R 使用 score>=0.5 的检测；AP@0.5 使用全部分数（all-point 插值）。",
            "小目标定义为 GT bbox 面积 / 图像面积 < 1%，Recall 使用 score>=0.5 且 IoU>=0.5 的匹配。",
        ],
    }


# ---------------------------------------------------------------------------
# 检测结果文件解析
# ---------------------------------------------------------------------------


def _normalize_detection_entry(entry: Any, where: str) -> tuple[str, list[dict[str, Any]]]:
    if not isinstance(entry, dict):
        raise dm.DatasetError(f"{where}: 每条检测记录必须是对象")
    image_id = entry.get("image_id")
    if not isinstance(image_id, str) or not image_id:
        raise dm.DatasetError(f"{where}: 缺少 image_id")
    raw_dets = entry.get("detections", entry.get("instances"))
    if raw_dets is None:
        if "detections" in entry:
            raw_dets = entry["detections"]
        else:
            raise dm.DatasetError(f"{where}: 缺少 detections 数组")
    if not isinstance(raw_dets, list):
        raise dm.DatasetError(f"{where}: detections 必须是数组")
    dets: list[dict[str, Any]] = []
    for index, det in enumerate(raw_dets):
        if not isinstance(det, dict):
            raise dm.DatasetError(f"{where}.detections[{index}] 必须是对象")
        class_zh = det.get("class_zh", det.get("class"))
        score = det.get("score", det.get("conf"))
        bbox = det.get("bbox_px", det.get("bbox"))
        if not isinstance(class_zh, str):
            raise dm.DatasetError(f"{where}.detections[{index}] 缺少 class/class_zh")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise dm.DatasetError(f"{where}.detections[{index}] 缺少 score")
        if not isinstance(bbox, list) or len(bbox) != 4:
            raise dm.DatasetError(f"{where}.detections[{index}] 的 bbox_px 必须是 4 元数组")
        dets.append({"class_zh": class_zh, "score": float(score), "bbox_px": bbox})
    return image_id, dets


def load_detections_file(path: Path) -> dict[str, list[dict[str, Any]]]:
    """支持标准 JSON（数组 / {images:[...]} / {image_id: [...] }）与 JSONL。"""
    if not path.exists():
        raise dm.DatasetError(f"检测结果文件不存在: {path}")
    text = path.read_text(encoding="utf-8")
    entries: list[Any] = []
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        for line_no, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise dm.DatasetError(f"{path}:{line_no} 不是合法 JSON: {exc}") from exc
        obj = None

    if obj is not None:
        if isinstance(obj, list):
            entries = obj
        elif isinstance(obj, dict) and isinstance(obj.get("images"), list):
            entries = obj["images"]
        elif isinstance(obj, dict) and isinstance(obj.get("detections"), list):
            entries = [{"image_id": obj.get("image_id"), "detections": obj["detections"]}]
        elif isinstance(obj, dict):
            # {image_id: [det...]} 形式
            entries = [{"image_id": key, "detections": value} for key, value in obj.items()]
        else:
            raise dm.DatasetError(f"无法识别的检测结果格式: {path}")

    detections: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        image_id, dets = _normalize_detection_entry(entry, str(path))
        if image_id in detections:
            detections[image_id].extend(dets)
        else:
            detections[image_id] = dets
    return detections


# ---------------------------------------------------------------------------
# 完整性检查
# ---------------------------------------------------------------------------


def check_integrity(
    *,
    manifest_path: Path,
    labels_dir: Path,
    raw_root: Path,
    catalog_path: Path,
    meta_path: Path | None,
    split_salt: str,
    burst_gap: int,
) -> dict[str, Any]:
    dataset_dir = manifest_path.parent
    if not raw_root.exists():
        return {
            "status": "NOT_VERIFIED",
            "reason": f"原始图像目录不存在（{_display_path(raw_root)}），无法重算 sha256 做漂移检测；"
            "原始图像按隐私要求只保存在本地 data/datasets/，不随 git 提交",
            "issues": [],
        }
    try:
        result = dm.build_dataset(
            raw_root,
            labels_dir,
            dataset_dir.name,
            catalog_path=catalog_path,
            source_meta_path=meta_path,
            split_salt=split_salt,
            burst_gap_seconds=burst_gap,
        )
        issues = dm.check_outputs(result, dataset_dir)
    except dm.DatasetError as exc:
        return {"status": "NOT_VERIFIED", "reason": str(exc), "issues": []}
    if issues:
        return {"status": "DRIFT", "reason": f"发现 {len(issues)} 处不一致", "issues": issues}
    return {"status": "VERIFIED", "reason": "manifest/splits/cardinality 与磁盘原始图像及标注一致", "issues": []}


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_markdown(report: dict[str, Any]) -> str:
    stats = report["dataset_statistics"]
    leakage = report["leakage"]
    evaluability = report["evaluability"]
    detection = report["detection"]
    integrity = report["integrity"]
    lines: list[str] = []
    lines.append("# Findy 数据集评估报告")
    lines.append("")
    lines.append(f"- 数据集: `{report['dataset_id']}`")
    lines.append(f"- 生成时间（UTC）: {report['generated_at_utc']}")
    lines.append(f"- 数据完整性: **{integrity['status']}**（{integrity['reason']}）")
    lines.append(f"- 检测指标: **{detection['status']}**")
    if detection["status"] == "NOT_VERIFIED":
        lines.append(f"  - 原因: {detection.get('reason')}")
    else:
        lines.append(f"  - mAP@0.5: {_fmt(detection.get('mAP@0.5'))}")
    lines.append("")
    lines.append("## 1. 数据集统计（无模型可验证）")
    lines.append("")
    images = stats["images"]
    lines.append(f"- 图像: {images['total']} 张（已标注 {images['labeled']}，未标注 {images['unlabeled']}，标注覆盖率 {images['labeled_ratio']:.1%}）")
    lines.append(f"- 实例: {stats['instances']['total']} 个，覆盖 {stats['instances']['classes_with_instances']} 类")
    lines.append(f"- burst: {stats['bursts']['count']} 个；identity: {stats['identities']['count']} 个（其中多次观测 {stats['identities']['with_multiple_observations']} 个）")
    lines.append("")
    lines.append("| split | 图像 | 已标注 | 实例 |")
    lines.append("|---|---:|---:|---:|")
    for split in dm.SPLIT_LABELS:
        entry = stats["splits"][split]
        lines.append(f"| {split} | {entry['images']} | {entry['labeled_images']} | {entry['instances']} |")
    lines.append("")
    lines.append("| 类别 | 实例数 | 图像数 |")
    lines.append("|---|---:|---:|")
    for class_zh, count in stats["instances"]["by_class"].items():
        lines.append(f"| {class_zh} | {count} | {stats['instances']['images_by_class'].get(class_zh, 0)} |")
    lines.append("")
    lines.append("### 条件覆盖")
    lines.append("")
    lines.append("| 维度 | 已记录（非 unknown） | 分布 |")
    lines.append("|---|---:|---|")
    for key in dm.CONDITION_KEYS:
        observed = evaluability["condition_coverage"]["non_unknown_counts"][key]
        lines.append(f"| {key} | {observed}/{images['total']} | {stats['conditions'][key]} |")
    lines.append("")
    lines.append("## 2. 防泄漏检查")
    lines.append("")
    standard = leakage["standard"]
    lines.append(f"- 标准划分（burst 分组）: **{standard['status']}**；跨 split 的 burst 数: {len(standard['bursts_across_splits'])}")
    lines.append(f"- 同一 identity 跨 split 数量（提示性）: {standard['identity_leakage_count']}")
    temporal = leakage["temporal_reid"]
    lines.append(
        f"- temporal re-ID 划分: **{temporal['status']}**；同一身份 gallery/query 重叠 "
        f"{len(temporal.get('per_identity_overlap') or {})}，未来泄漏 {len(temporal['future_leakage'])}；"
        f"全局角色交集（信息性，不计泄漏）{len(temporal['gallery_query_overlap'])}"
    )
    lines.append("")
    lines.append("## 3. 可评估性")
    lines.append("")
    lines.append(f"- 检测: **{evaluability['detection']['status']}** — {evaluability['detection']['reason']}")
    lines.append(f"- 已人工验证图像: {evaluability['detection']['verified_images']}/{images['labeled']}（verified=false 的初标不能当人工 ground truth）")
    lines.append(f"- 跨时段 re-ID: {evaluability['temporal_reid']['status']}（gallery {evaluability['temporal_reid']['gallery_images']} 张 / query {evaluability['temporal_reid']['query_images']} 张）")
    lines.append("")
    lines.append("## 4. 检测指标")
    lines.append("")
    if detection["status"] == "NOT_VERIFIED":
        lines.append(f"**NOT VERIFIED** — {detection.get('reason')}。本报告不编造任何指标数字。")
    else:
        micro = detection["micro_at_threshold"]
        lines.append(f"- mAP@0.5: {_fmt(detection['mAP@0.5'])}（{detection['macro']['classes_evaluated']} 类）")
        lines.append(f"- micro P/R @score>=0.5: {_fmt(micro['precision'])} / {_fmt(micro['recall'])}（TP {micro['tp']}, FP {micro['fp']}, FN {micro['fn']}）")
        small = detection["small_object_recall"]
        lines.append(f"- 小目标（面积<1%）Recall: {_fmt(small['recall'])}（{small['matched_at_threshold']}/{small['gt']}）")
        lines.append("")
        lines.append("| 类别 | GT | 检测数 | TP@0.5 | FP@0.5 | FN@0.5 | P@0.5 | R@0.5 | AP@0.5 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for class_zh, entry in detection["per_class"].items():
            lines.append(
                f"| {class_zh} | {entry['gt']} | {entry['detections']} | {entry['tp_at_threshold']} | "
                f"{entry['fp_at_threshold']} | {entry['fn_at_threshold']} | "
                f"{_fmt(entry['precision_at_threshold'])} | {_fmt(entry['recall_at_threshold'])} | {_fmt(entry['ap50'])} |"
            )
        lines.append("")
        lines.append("注：" + " ".join(detection["notes"]))
    lines.append("")
    return "\n".join(lines)


def evaluate(
    *,
    manifest_path: Path,
    labels_dir: Path,
    splits_path: Path,
    catalog_path: Path,
    raw_root: Path,
    meta_path: Path | None = None,
    detections_path: Path | None = None,
    check: bool = False,
    dataset_id: str | None = None,
    split_salt: str = dm.SPLIT_SALT,
    burst_gap: int = dm.BURST_GAP_SECONDS,
    detections: dict[str, list[dict[str, Any]]] | None = None,
    iou_threshold: float = DEFAULT_IOU_THRESHOLD,
    score_threshold: float = DEFAULT_SCORE_THRESHOLD,
) -> dict[str, Any]:
    classes = dm.load_class_catalog(catalog_path)
    manifest = load_manifest(manifest_path)
    if dataset_id is None:
        dataset_id = manifest_path.parent.name
    labels = load_labels(labels_dir, manifest, classes)
    splits = load_splits(splits_path)
    stats = dataset_statistics(manifest, labels, splits, classes)
    leakage = check_leakage(manifest, labels, splits)
    detections_supplied = detections is not None or detections_path is not None
    if detections is None and detections_path is not None:
        detections = load_detections_file(detections_path)
    evaluability = compute_evaluability(manifest, labels, splits, detections_supplied)

    integrity = (
        check_integrity(
            manifest_path=manifest_path,
            labels_dir=labels_dir,
            raw_root=raw_root,
            catalog_path=catalog_path,
            meta_path=meta_path,
            split_salt=split_salt,
            burst_gap=burst_gap,
        )
        if check
        else {"status": "NOT_CHECKED", "reason": "未启用 --check；本报告未与磁盘原始图像重新核对", "issues": []}
    )

    if detections is not None and integrity["status"] != "DRIFT":
        detection = compute_detection_metrics(
            manifest,
            labels,
            detections,
            classes,
            iou_threshold=iou_threshold,
            score_threshold=score_threshold,
        )
        if integrity["status"] != "VERIFIED":
            detection["integrity_caveat"] = (
                f"指标基于 manifest+labels 计算；数据集完整性状态为 {integrity['status']}，"
                "未与本地原始图像重新核对（原始图像受隐私策略只存本地，可能不存在）"
            )
    elif detections is not None:
        detection = {
            "status": "NOT_VERIFIED",
            "reason": f"数据集完整性检查发现漂移（{integrity['status']}）；拒绝在漂移数据上计算指标",
        }
    else:
        detection = {
            "status": "NOT_VERIFIED",
            "reason": "未提供 --detections；仅完成无模型数据统计与泄漏检查",
        }

    report = {
        "dataset_id": dataset_id,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inputs": {
            "manifest": _display_path(manifest_path),
            "labels": _display_path(labels_dir),
            "splits": _display_path(splits_path),
            "raw": _display_path(raw_root),
            "detections": _display_path(detections_path),
        },
        "integrity": integrity,
        "dataset_statistics": stats,
        "leakage": leakage,
        "evaluability": evaluability,
        "detection": detection,
    }
    return report


def write_report(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    dm.atomic_write_text(json_path, json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    dm.atomic_write_text(md_path, render_markdown(report))
    return json_path, md_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _default_paths() -> dict[str, Path]:
    repo_root = Path(__file__).resolve().parent.parent
    dataset_dir = repo_root / "datasets" / "real_esp32_m1"
    return {
        "repo_root": repo_root,
        "manifest": dataset_dir / "manifest.jsonl",
        "splits": dataset_dir / "splits.json",
        "labels": dataset_dir / "labels",
        "out": dataset_dir / "eval",
        "raw": repo_root / "data" / "datasets" / "real_esp32_m1" / "raw",
        "meta": dataset_dir / "source_meta.json",
        "catalog": repo_root / "config" / "objects.yaml",
    }


def build_arg_parser() -> argparse.ArgumentParser:
    defaults = _default_paths()
    parser = argparse.ArgumentParser(description="评估 Findy 数据集（无模型统计 / 泄漏检查 / 检测指标）")
    parser.add_argument("--manifest", type=Path, default=defaults["manifest"])
    parser.add_argument("--labels", type=Path, default=defaults["labels"])
    parser.add_argument("--splits", type=Path, default=defaults["splits"])
    parser.add_argument("--raw", type=Path, default=defaults["raw"], help="原始图像目录（用于 --check 重算 sha256）")
    parser.add_argument("--meta", type=Path, default=defaults["meta"], help="source_meta.json")
    parser.add_argument("--catalog", type=Path, default=defaults["catalog"])
    parser.add_argument("--detections", type=Path, default=None, help="外部检测结果 JSON/JSONL")
    parser.add_argument("--out", type=Path, default=defaults["out"], help="输出目录（report.json / report.md）")
    parser.add_argument("--dataset-id", default=None)
    parser.add_argument("--check", action="store_true", help="重算 manifest 并检测与已提交文件的漂移")
    parser.add_argument("--iou", type=float, default=DEFAULT_IOU_THRESHOLD)
    parser.add_argument("--score-threshold", type=float, default=DEFAULT_SCORE_THRESHOLD)
    parser.add_argument("--split-salt", default=dm.SPLIT_SALT)
    parser.add_argument("--burst-gap", type=int, default=dm.BURST_GAP_SECONDS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        report = evaluate(
            manifest_path=args.manifest,
            labels_dir=args.labels,
            splits_path=args.splits,
            catalog_path=args.catalog,
            raw_root=args.raw,
            meta_path=args.meta,
            detections_path=args.detections,
            check=args.check,
            dataset_id=args.dataset_id,
            split_salt=args.split_salt,
            burst_gap=args.burst_gap,
            iou_threshold=args.iou,
            score_threshold=args.score_threshold,
        )
        json_path, md_path = write_report(report, args.out)
    except dm.DatasetError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    stats = report["dataset_statistics"]
    print(
        f"[eval] images={stats['images']['total']} labeled={stats['images']['labeled']} "
        f"instances={stats['instances']['total']} integrity={report['integrity']['status']} "
        f"detection={report['detection']['status']}"
    )
    print(f"[eval] 报告: {_display_path(json_path)} / {_display_path(md_path)}")
    if args.check and report["integrity"]["status"] == "DRIFT":
        for issue in report["integrity"]["issues"]:
            print(f"  - {issue}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
