"""抓拍质量批量报告：对目录内 JPEG 逐张评估亮度/过曝/清晰度，输出表格与 JSON。

用途：
- 用真实 ESP32 抓拍验证质量门控阈值（不是检测真值）；
- 为数据集条件字段（lighting/blur）提供可复现的参考指标。

用法：
    python tools/image_quality_report.py --dir data/acceptance_workbench/real_20261029_122456/images
    python tools/image_quality_report.py --dir <dir> --json-out .tmp/quality.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from findy.imaging import assess_image_quality  # noqa: E402

IMG_SUFFIXES = {".jpg", ".jpeg"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抓拍质量批量报告")
    parser.add_argument("--dir", type=Path, required=True, help="JPEG 目录（递归）")
    parser.add_argument("--json-out", type=Path, default=None, help="JSON 输出路径（可选）")
    args = parser.parse_args(argv)

    files = sorted(
        p for p in args.dir.rglob("*") if p.is_file() and p.suffix.lower() in IMG_SUFFIXES
    )
    if not files:
        print(f"[quality] 目录中没有 JPEG: {args.dir}")
        return 1

    rows = []
    for path in files:
        with Image.open(path) as im:
            q = assess_image_quality(im.convert("RGB"))
        row = {"file": str(path.relative_to(args.dir)), **q.to_dict()}
        rows.append(row)

    header = f"{'file':52} {'bright':>7} {'over%':>6} {'lap':>9} {'usable':>7}  flags"
    print(header)
    print("-" * len(header))
    for r in rows:
        print(
            f"{r['file'][:52]:52} {r['brightness']:7.1f} {r['overexposure_ratio']*100:6.2f} "
            f"{r['laplacian_var']:9.1f} {str(r['usable']):>7}  {','.join(r['flags']) or '-'}"
        )

    usable = sum(1 for r in rows if r["usable"])
    print(
        f"\n[quality] 共 {len(rows)} 张：可用 {usable}，不可用 {len(rows)-usable}；"
        f"过曝 {sum(1 for r in rows if 'overexposed' in r['flags'])}，"
        f"模糊 {sum(1 for r in rows if 'blurry' in r['flags'])}，"
        f"疑似遮挡/黑帧 {sum(1 for r in rows if 'covered_or_black_frame' in r['flags'])}"
    )

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps({"dir": str(args.dir), "images": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[quality] JSON 已写入 {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
