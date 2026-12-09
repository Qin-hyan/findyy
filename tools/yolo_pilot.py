"""YOLO 桌面物品离线对照实验（不接入 Findy 主链路）。

用途：用预训练 YOLO（COCO 80 类）对新照片出框/标注，供人工 GT 与 OWLv2 对比。
限制：
- 闭集模型，只认 COCO 80 类；词表外物品不会出框；
- 不写 Findy 数据库、不改 pipeline、不做身份关联；
- 输出带 YOLO_PILOT 标记，不能当作 Findy 真实检测 PASS。

示例：
  .\.venv-yolo\Scripts\python.exe tools\yolo_pilot.py --images .tmp_store\yolo_photos --out .tmp_store\yolo_out
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def main() -> int:
    parser = argparse.ArgumentParser(description="YOLO 桌面物品离线对照（COCO 预训练）")
    parser.add_argument("--images", required=True, help="输入图片目录")
    parser.add_argument("--out", required=True, help="输出目录（标注图 + JSON）")
    parser.add_argument("--model", default="yolo26s.pt", help="YOLO 权重，默认 yolo26s.pt")
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--iou", type=float, default=0.7)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    from ultralytics import YOLO

    src = Path(args.images)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    images = sorted(p for p in src.rglob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if args.limit > 0:
        images = images[: args.limit]
    if not images:
        print(f"ERROR: 没有图片: {src}")
        return 2

    model = YOLO(args.model)
    report = {
        "tool": "yolo_pilot",
        "status": "PILOT_ONLY / closed-set COCO",
        "model": args.model,
        "conf": args.conf,
        "iou": args.iou,
        "images": [],
    }
    for path in images:
        started = time.perf_counter()
        result = model.predict(str(path), conf=args.conf, iou=args.iou, verbose=False)[0]
        latency_ms = int((time.perf_counter() - started) * 1000)
        names = result.names
        boxes = []
        draw = ImageDraw.Draw(Image.open(path).convert("RGB"))
        image = Image.open(path).convert("RGB")
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
        for box in result.boxes:
            xyxy = [float(v) for v in box.xyxy[0].tolist()]
            cls_id = int(box.cls[0].item())
            conf = float(box.conf[0].item())
            label = names.get(cls_id, str(cls_id))
            boxes.append(
                {
                    "class": label,
                    "class_id": cls_id,
                    "confidence": round(conf, 4),
                    "bbox_px": [round(v, 1) for v in xyxy],
                }
            )
            draw.rectangle(xyxy, outline=(255, 80, 40), width=3)
            text = f"{label} {conf:.2f}"
            draw.text((xyxy[0] + 4, max(0, xyxy[1] - 14)), text, fill=(255, 230, 120), font=font)
        draw.text((8, 8), "YOLO PILOT / COCO closed-set", fill=(255, 230, 120), font=font)
        out_img = out / f"{path.stem}_yolo.jpg"
        image.save(out_img, quality=92)
        report["images"].append(
            {
                "image": str(path),
                "annotated": str(out_img),
                "width": image.width,
                "height": image.height,
                "latency_ms": latency_ms,
                "boxes": boxes,
            }
        )
        print(f"{path.name}: {len(boxes)} boxes, {latency_ms} ms -> {out_img}")

    (out / "yolo_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"report: {out / 'yolo_report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
