"""ROI/分块检测对照实验（阶段 2 问题 A 的小规模真实图像实验）。

目标：在**真实 ESP32 抓拍**上对比
  1) 整图检测（基线）
  2) 2×2 重叠分块检测（tile 放大局部，检测结果映射回全图后逐类 NMS）
输出：检出数量、类别分布、小目标（bbox 面积<1%）检出代理指标、耗时对比。

诚实边界：
- 没有 ground truth（人工只标了部分被检出框），因此**不能计算召回率/mAP**；
  本实验只报告“检出了什么/数量/耗时”的差异，结论必须标注 NOT VERIFIED for accuracy。
- 不宣称超分辨率/增强有效（未做对照）；本实验只测分块。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from findy.classes import load_catalog  # noqa: E402
from findy.config import load_config  # noqa: E402
from findy.detector import Owlv2Detector  # noqa: E402
from findy.imaging import load_image, nms  # noqa: E402

DEFAULT_IMAGES = REPO_ROOT / "data" / "acceptance_workbench" / "real_20261029_122456" / "images"
DEFAULT_OUT = REPO_ROOT / ".tmp_store" / "roi_experiment"


def tiles_2x2(width: int, height: int, overlap: float = 0.15):
    """返回 4 个带重叠的 tile 像素框（x1,y1,x2,y2）。"""
    half_w, half_h = width / 2, height / 2
    ox, oy = width * overlap / 2, height * overlap / 2
    boxes = []
    for row in range(2):
        for col in range(2):
            x1 = max(0.0, col * half_w - ox)
            y1 = max(0.0, row * half_h - oy)
            x2 = min(float(width), (col + 1) * half_w + ox)
            y2 = min(float(height), (row + 1) * half_h + oy)
            boxes.append((x1, y1, x2, y2))
    return boxes


def detect_full(detector, image):
    started = time.perf_counter()
    dets = detector.detect(image)
    elapsed = (time.perf_counter() - started) * 1000
    return dets, elapsed


def detect_tiled(detector, image, overlap: float = 0.15):
    started = time.perf_counter()
    width, height = image.size
    mapped = []
    for (x1, y1, x2, y2) in tiles_2x2(width, height, overlap):
        tile = image.crop((int(x1), int(y1), int(x2), int(y2)))
        for det in detector.detect(tile):
            bx1, by1, bx2, by2 = det.bbox_px
            mapped_det = type(det)(
                class_zh=det.class_zh,
                class_en=det.class_en,
                confidence=det.confidence,
                bbox_px=(bx1 + x1, by1 + y1, bx2 + x1, by2 + y1),
                raw_label=det.raw_label,
            )
            mapped.append(mapped_det)
    # 分块重叠会重复检出同一物体：逐类 NMS 去重
    kept = []
    by_class: dict[str, list] = {}
    for det in mapped:
        by_class.setdefault(det.class_zh, []).append(det)
    for _, items in by_class.items():
        idxs = nms(
            [d.bbox_px for d in items],
            [d.confidence for d in items],
            iou_threshold=0.4,
        )
        kept.extend(items[i] for i in idxs)
    kept.sort(key=lambda d: d.confidence, reverse=True)
    elapsed = (time.perf_counter() - started) * 1000
    return kept[:30], elapsed


def summarize(dets, width: int, height: int) -> dict:
    counts: dict[str, int] = {}
    small = 0
    for det in dets:
        counts[det.class_zh] = counts.get(det.class_zh, 0) + 1
        x1, y1, x2, y2 = det.bbox_px
        ratio = max(0.0, x2 - x1) * max(0.0, y2 - y1) / float(width * height)
        if ratio < 0.01:
            small += 1
    return {
        "count": len(dets),
        "classes": counts,
        "small_count": small,
        "conf_min": min((d.confidence for d in dets), default=None),
        "conf_median": statistics.median([d.confidence for d in dets]) if dets else None,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ROI/分块检测对照实验（真实抓拍）")
    parser.add_argument("--images-dir", type=Path, default=DEFAULT_IMAGES)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 张（0=全部）")
    args = parser.parse_args(argv)

    cfg = load_config()
    catalog = load_catalog(cfg.objects_file)
    detector = Owlv2Detector(cfg.detector, catalog, REPO_ROOT)
    detector.load()

    images = sorted(
        p for p in args.images_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg"}
    )
    if args.limit:
        images = images[: args.limit]
    if not images:
        print(f"[roi] 没有图片: {args.images_dir}")
        return 1

    rows = []
    for path in images:
        image = load_image(path.read_bytes())
        width, height = image.size
        full_dets, full_ms = detect_full(detector, image)
        tiled_dets, tiled_ms = detect_tiled(detector, image)
        rows.append(
            {
                "file": path.name,
                "width": width,
                "height": height,
                "full": {**summarize(full_dets, width, height), "latency_ms": round(full_ms)},
                "tiled_2x2": {**summarize(tiled_dets, width, height), "latency_ms": round(tiled_ms)},
            }
        )
        print(
            f"[roi] {path.name}: full={len(full_dets)} ({full_ms:.0f}ms) "
            f"tiled={len(tiled_dets)} ({tiled_ms:.0f}ms)"
        )

    def agg(key: str):
        vals = [r[key]["count"] for r in rows]
        small = [r[key]["small_count"] for r in rows]
        lat = [r[key]["latency_ms"] for r in rows]
        return {
            "detections_total": sum(vals),
            "frames_with_detection": sum(1 for v in vals if v > 0),
            "small_object_detections": sum(small),
            "latency_ms_median": statistics.median(lat),
            "latency_ms_total": sum(lat),
        }

    summary = {
        "generated_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
        "images_dir": str(args.images_dir),
        "image_count": len(rows),
        "full_image": agg("full"),
        "tiled_2x2": agg("tiled_2x2"),
        "delta": {
            "detections": agg("tiled_2x2")["detections_total"] - agg("full")["detections_total"],
            "small_object_detections": agg("tiled_2x2")["small_object_detections"]
            - agg("full")["small_object_detections"],
            "latency_ms_median": agg("tiled_2x2")["latency_ms_median"]
            - agg("full")["latency_ms_median"],
        },
        "honesty": (
            "无 ground truth：本实验只报告检出数量/小目标代理指标/耗时差异，"
            "不能据此计算或宣称 Recall/mAP 提升；accuracy=NOT VERIFIED"
        ),
        "rows": rows,
    }
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "roi_multiscale.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n[diroi] 汇总（全图 vs 2×2 分块）")
    for key in ("detections_total", "frames_with_detection", "small_object_detections", "latency_ms_median"):
        print(f"  {key}: full={summary['full_image'][key]} tiled={summary['tiled_2x2'][key]}")
    print(f"  delta: {summary['delta']}")
    print(f"[roi] JSON: {out / 'roi_multiscale.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
