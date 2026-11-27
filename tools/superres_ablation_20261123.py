"""A/B/C 超分对照实验（真实本地 OWLv2 + FSRCNN + DINOv2）。

A: 原图直接检测
B: 整图 2x FSRCNN 后检测
C: 按标注 ROI 裁剪、2x FSRCNN 后检测

数据仅使用 datasets/real_esp32_m1 中已标注、本地可读的 3 张真实 ESP32 图像。
样本很小，结论只作为工程 pilot，不冒充大规模精度结论。
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import numpy as np
from PIL import Image

from findy.classes import load_catalog
from findy.config import load_config
from findy.detector import Owlv2Detector
from findy.embedder import create_embedder
from findy.superres import enhance_if_needed

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "datasets" / "real_esp32_m1" / "raw"
LABELS = ROOT / "datasets" / "real_esp32_m1" / "labels"
MANIFEST = ROOT / "datasets" / "real_esp32_m1" / "manifest.jsonl"
OUT = ROOT / "docs" / "evidence" / "superres_ablation_20261123.json"


def iou(a, b) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    x1, y1 = max(ax1, bx1), max(ay1, by1)
    x2, y2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    return inter / max(1e-9, area_a + area_b - inter)


def jpeg(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def enhance(image: Image.Image):
    started = time.perf_counter()
    data, meta = enhance_if_needed(
        jpeg(image), enabled=True, min_edge=1000, quality_flags=[], max_scale=2
    )
    with Image.open(io.BytesIO(data)) as im:
        return im.convert("RGB"), meta, (time.perf_counter() - started) * 1000


def eval_full(gt, detections, scale: float = 1.0):
    matched = set()
    hits = 0
    small_total = small_hits = 0
    for inst in gt:
        box = inst["bbox_px"]
        area_ratio = (box[2] - box[0]) * (box[3] - box[1]) / (800 * 600)
        best = (0.0, None)
        for i, det in enumerate(detections):
            if det.class_zh != inst["class_zh"]:
                continue
            b = [v / scale for v in det.bbox_px]
            value = iou(box, b)
            if value > best[0]:
                best = (value, i)
        if best[0] >= 0.3:
            hits += 1
            matched.add(best[1])
        if area_ratio < 0.02:
            small_total += 1
            if best[0] >= 0.3:
                small_hits += 1
    fp = sum(1 for i in range(len(detections)) if i not in matched)
    return {
        "gt": len(gt),
        "hits": hits,
        "recall": round(hits / len(gt), 4) if gt else None,
        "fp": fp,
        "precision": round(hits / max(1, hits + fp), 4),
        "small_total": small_total,
        "small_hits": small_hits,
        "small_recall": round(small_hits / small_total, 4) if small_total else None,
    }


def crop_gt(image: Image.Image, box, margin=0.03):
    w, h = image.size
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    left = max(0, int(x1 - bw * margin))
    top = max(0, int(y1 - bh * margin))
    right = min(w, int(x2 + bw * margin))
    bottom = min(h, int(y2 + bh * margin))
    return image.crop((left, top, right, bottom)), (left, top)


def eval_roi(detector, image: Image.Image, gt):
    hits = 0
    fp = 0
    timings = []
    for inst in gt:
        crop, (left, top) = crop_gt(image, inst["bbox_px"])
        enhanced, _, ms = enhance(crop)
        timings.append(ms)
        dets = detector.detect(enhanced)
        target = [
            (inst["bbox_px"][0] - left) * 2,
            (inst["bbox_px"][1] - top) * 2,
            (inst["bbox_px"][2] - left) * 2,
            (inst["bbox_px"][3] - top) * 2,
        ]
        best = max(
            (
                iou(target, d.bbox_px)
                for d in dets
                if d.class_zh == inst["class_zh"]
            ),
            default=0.0,
        )
        if best >= 0.3:
            hits += 1
        fp += sum(
            1
            for d in dets
            if d.class_zh != inst["class_zh"] or iou(target, d.bbox_px) < 0.3
        )
    return {
        "gt": len(gt),
        "hits": hits,
        "recall": round(hits / len(gt), 4) if gt else None,
        "fp": fp,
        "precision": round(hits / max(1, hits + fp), 4),
        "avg_enhance_ms": round(sum(timings) / max(1, len(timings)), 1),
    }


def identity_accuracy(crops_by_image, identities):
    """留一图像：用另外两张图的同 identity 质心做最近邻。"""
    by_image = {}
    for image_id, rows in crops_by_image.items():
        vectors = {}
        for identity, crop in rows:
            vectors.setdefault(identity, []).append(crop)
        by_image[image_id] = vectors
    correct = total = 0
    image_ids = list(by_image)
    embedder = create_embedder(
        load_config(ROOT / "config" / "findy.yaml").embedder, ROOT
    )
    all_vectors = {}
    for image_id, rows in crops_by_image.items():
        ims = [crop for _, crop in rows]
        vectors = embedder.embed(ims)
        for (identity, _), vector in zip(rows, vectors):
            all_vectors.setdefault(image_id, []).append((identity, vector))
    for held in image_ids:
        known = [v for image_id in image_ids if image_id != held for v in all_vectors[image_id]]
        if not known:
            continue
        for identity, vector in all_vectors[held]:
            scored = {}
            for other_id, other_vec in known:
                scored.setdefault(other_id, []).append(other_vec)
            best = (-1.0, None)
            for candidate_id, vecs in scored.items():
                centroid = np.mean(np.stack(vecs), axis=0)
                norm = np.linalg.norm(centroid)
                if norm == 0:
                    continue
                score = float(np.dot(vector, centroid / norm))
                if score > best[0]:
                    best = (score, candidate_id)
            correct += int(best[1] == identity)
            total += 1
    return {"correct": correct, "total": total, "accuracy": round(correct / total, 4) if total else None}


def main() -> None:
    cfg = load_config(ROOT / "config" / "findy.yaml")
    catalog = load_catalog(ROOT / cfg.files.objects)
    detector = Owlv2Detector(cfg.detector, catalog, ROOT)
    print("loading OWLv2...", flush=True)
    detector.load()

    manifest = [
        json.loads(line)
        for line in MANIFEST.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    selected = []
    for row in manifest:
        if not row.get("labeled"):
            continue
        label_path = ROOT / "datasets" / "real_esp32_m1" / row["label_file"]
        if not label_path.exists():
            continue
        labels = json.loads(label_path.read_text(encoding="utf-8"))
        if not labels.get("instances"):
            continue
        image_path = RAW / row["rel_path"]
        if image_path.exists():
            selected.append((row, labels, image_path))
    print("labeled images with files:", len(selected), flush=True)

    result = {"a_original": [], "b_full_2x": [], "c_roi_2x": [], "images": []}
    crops_a, crops_b, crops_c = {}, {}, {}
    for row, labels, path in selected:
        with Image.open(path) as im:
            original = im.convert("RGB")
        label = labels["image_id"]
        a0 = time.perf_counter()
        dets_a = detector.detect(original)
        ms_a = (time.perf_counter() - a0) * 1000
        enhanced_b, meta_b, ms_b_sr = enhance(original)
        b0 = time.perf_counter()
        dets_b = detector.detect(enhanced_b)
        ms_b = (time.perf_counter() - b0) * 1000
        c0 = time.perf_counter()
        roi = eval_roi(detector, original, labels["instances"])
        ms_c = (time.perf_counter() - c0) * 1000
        a_eval = eval_full(labels["instances"], dets_a, 1.0)
        b_eval = eval_full(labels["instances"], dets_b, 2.0)
        result["a_original"].append({"image": label, "detect_ms": round(ms_a, 1), **a_eval})
        result["b_full_2x"].append({
            "image": label, "sr_ms": round(ms_b_sr, 1), "detect_ms": round(ms_b, 1),
            "total_ms": round(ms_b_sr + ms_b, 1), **b_eval,
        })
        result["c_roi_2x"].append({"image": label, "total_ms": round(ms_c, 1), **roi})
        result["images"].append({
            "image": label, "gt_instances": len(labels["instances"]),
            "a_detections": len(dets_a), "b_detections": len(dets_b),
            "b_method": meta_b.get("method"), "b_used": meta_b.get("used"),
            "b_output": [meta_b.get("output_width"), meta_b.get("output_height")],
        })
        crops_a[label] = []
        crops_b[label] = []
        crops_c[label] = []
        for inst in labels["instances"]:
            identity = inst.get("identity_id")
            if not identity:
                continue
            box = inst["bbox_px"]
            crops_a[label].append((identity, original.crop(tuple(int(v) for v in box))))
            b2 = tuple(int(v * 2) for v in box)
            crops_b[label].append((identity, enhanced_b.crop(b2)))
            crop, offset = crop_gt(original, box)
            ecrop, _, _ = enhance(crop)
            crops_c[label].append((identity, ecrop))
        print("done", label, flush=True)

    for key in ("a_original", "b_full_2x", "c_roi_2x"):
        rows = result[key]
        total_gt = sum(r["gt"] for r in rows)
        hits = sum(r["hits"] for r in rows)
        fp = sum(r["fp"] for r in rows)
        result[key + "_summary"] = {
            "images": len(rows),
            "gt": total_gt,
            "hits": hits,
            "recall": round(hits / total_gt, 4) if total_gt else None,
            "fp": fp,
            "precision": round(hits / max(1, hits + fp), 4),
        }

    result["identity_accuracy"] = {
        "a_original": identity_accuracy(crops_a, {}),
        "b_full_2x": identity_accuracy(crops_b, {}),
        "c_roi_2x": identity_accuracy(crops_c, {}),
    }
    result["limitations"] = [
        "只有 3 张已标注、本地可读的真实 ESP32 图片，28 个实例；不代表总体精度",
        "标注 verified=false（AI 辅助初标），不能视作人工终审 ground truth",
        "身份准确率是 DINOv2 留一图像最近质心 pilot，不覆盖真实长时序",
        "OWLv2/FSRCNN/DINOv2 均在 CPU 本地运行，云端 VLM 不参与",
    ]
    result["generated_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: result[k] for k in result if k.endswith("_summary")}, ensure_ascii=False, indent=2))
    print(json.dumps(result["identity_accuracy"], ensure_ascii=False, indent=2))
    print("saved", OUT, flush=True)


if __name__ == "__main__":
    main()
