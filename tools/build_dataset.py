"""把真实 ESP32 抓拍落地为数据集原始图像，并从验收数据库导出少量 AI 辅助初标。

设计约束（见 docs/DATASET_SPEC.md）：
  * 原始图像复制到 `data/datasets/<dataset_id>/raw/`，逐字节保留，不做任何转码；
    该目录被 .gitignore 的 `/data/datasets/` 忽略，绝不进 git。
  * 仓库内只提交 `datasets/<dataset_id>/source_meta.json` 与 `labels/*.json`（文本）。
  * 从验收 SQLite 导出的初标标记为 annotator="ai_assisted"、verified=false，
    并在 notes 里写明待人工复核；绝不伪造人工确认。

用法：
  python tools/build_dataset.py \
    --source data/acceptance_workbench/real_20261029_122456/images \
    --raw data/datasets/real_esp32_m1/raw \
    --dataset-dir datasets/real_esp32_m1 \
    --seed-db data/acceptance_workbench/real_20261029_122456/findy.sqlite \
    --seed-captures 1,2,7,10
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Any

try:  # 同时支持脚本运行与包导入
    from . import dataset_manifest as dm
except ImportError:  # pragma: no cover - 脚本直接运行
    import dataset_manifest as dm  # type: ignore[no-redef]

DEFAULT_SOURCE = Path("data/acceptance_workbench/real_20261029_122456/images")
DEFAULT_SEED_DB = Path("data/acceptance_workbench/real_20261029_122456/findy.sqlite")
DEFAULT_RAW = Path("data/datasets/real_esp32_m1/raw")
DEFAULT_DATASET_DIR = Path("datasets/real_esp32_m1")
DEFAULT_META = DEFAULT_DATASET_DIR / "source_meta.json"
DEFAULT_CATALOG = Path("config/objects.yaml")


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _resolve(path: Path) -> Path:
    return path if path.is_absolute() else (_repo_root() / path)


def _copy_preserving_bytes(source: Path, destination: Path) -> None:
    """逐字节复制；目标已存在时校验 sha，不一致直接报错（原始数据不可变）。"""
    data = source.read_bytes()
    digest = dm.sha256_bytes(data)
    if destination.exists():
        if dm.sha256_file(destination) != digest:
            raise dm.DatasetError(
                f"目标原始图像已存在但内容不同（原始图像必须不可变）: {destination}；"
                "如确需替换，请先人工删除该文件并说明原因"
            )
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(destination.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(destination)


def copy_raw(source_root: Path, raw_root: Path) -> list[dict[str, Any]]:
    scanned = dm.scan_images(source_root)
    records: list[dict[str, Any]] = []
    for image in scanned:
        destination = raw_root / image.rel_path
        _copy_preserving_bytes(image.abs_path, destination)
        if dm.sha256_file(destination) != image.sha256:
            raise dm.DatasetError(f"复制后 sha256 不一致: {destination}")
        records.append(
            {
                "rel_path": image.rel_path,
                "sha256": image.sha256,
                "width": image.width,
                "height": image.height,
                "bytes": image.bytes,
                "captured_at": image.captured_at,
            }
        )
    return records


def make_source_meta(
    dataset_id: str,
    session_id: str,
    source: str,
    license_status: str,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": dm.SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "dataset_version": "v0.1.0",
        "privacy_note": (
            "原始图像仅保存在 data/datasets/（.gitignore 忽略），不提交 git；"
            "本文件只含文本元数据，不含图像内容或绝对路径。"
        ),
        "source_description": (
            "Findy ESP32-S3-EYE M1 真机抓拍（800x600 OV2640），同一桌面、同一 session "
            "不同时刻，共 {} 张。图像由验收工作台的 captures 目录复制而来，逐字节保留。".format(len(records))
        ),
        "defaults": {
            "source": source,
            "session_id": session_id,
            "license_status": license_status,
            "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
        },
        "images": {
            record["rel_path"]: {"captured_at": record["captured_at"]} for record in records
        },
    }


def _load_seed_detections(db_path: Path, capture_ids: list[int]) -> list[dict[str, Any]]:
    """只读打开验收 SQLite，导出指定 capture 的 OWLv2 检测（含 track 身份线索）。"""
    if not db_path.exists():
        raise dm.DatasetError(f"验收数据库不存在: {db_path}")
    uri = f"file:{db_path.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" for _ in capture_ids)
        rows = con.execute(
            f"""
            SELECT d.id AS detection_id, d.capture_id, d.bbox_px, d.conf, d.track_id,
                   c.name_zh, c.name_en, cap.file_path, cap.captured_at_utc
            FROM detections d
            JOIN captures cap ON cap.id = d.capture_id
            JOIN object_classes c ON c.id = d.class_id
            WHERE d.capture_id IN ({placeholders})
            ORDER BY d.capture_id, d.id
            """,
            capture_ids,
        ).fetchall()
    finally:
        con.close()
    if not rows:
        raise dm.DatasetError(f"验收数据库里 capture {capture_ids} 没有检测结果，无法导出 AI 初标")
    return [dict(row) for row in rows]


def _clamp_bbox(bbox: list[float], width: int, height: int) -> list[float] | None:
    x1, y1, x2, y2 = (float(v) for v in bbox)
    x1, y1 = max(0.0, x1), max(0.0, y1)
    x2, y2 = min(float(width), x2), min(float(height), y2)
    if x2 - x1 < 1.0 or y2 - y1 < 1.0:
        return None
    return [round(x1, 2), round(y1, 2), round(x2, 2), round(y2, 2)]


def seed_ai_labels(
    db_path: Path,
    capture_ids: list[int],
    raw_root: Path,
    labels_dir: Path,
    *,
    overwrite: bool = False,
) -> list[Path]:
    classes = dm.load_class_catalog(_resolve(DEFAULT_CATALOG))
    scanned = {image.rel_path: image for image in dm.scan_images(raw_root)}
    by_filename = {Path(rel).name: (rel, image) for rel, image in scanned.items()}

    rows = _load_seed_detections(db_path, capture_ids)
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["capture_id"]), []).append(row)

    written: list[Path] = []
    for capture_id in sorted(grouped):
        capture_rows = grouped[capture_id]
        filename = Path(str(capture_rows[0]["file_path"]).replace("\\", "/")).name
        if filename not in by_filename:
            raise dm.DatasetError(f"验收数据库 capture {capture_id} 的图像 {filename} 不在原始图像目录中")
        rel_path, image = by_filename[filename]
        if image.width <= 0 or image.height <= 0:  # pragma: no cover - scan 已校验
            raise dm.DatasetError(f"图像尺寸非法: {rel_path}")

        instances: list[dict[str, Any]] = []
        for row in capture_rows:
            class_zh = str(row["name_zh"])
            if class_zh not in classes:
                raise dm.DatasetError(f"数据库类别 {class_zh!r} 不在 config/objects.yaml 中")
            if classes[class_zh]["context_only"]:
                continue
            bbox = _clamp_bbox([float(v) for v in str(row["bbox_px"]).split(",")], image.width, image.height)
            if bbox is None:
                continue
            track_id = row["track_id"]
            class_slug = dm.slugify(classes[class_zh]["en"])
            if track_id is not None:
                instance_id = f"{class_slug}_track_{int(track_id):02d}"
                identity_id = f"identity_track_{int(track_id):02d}"
            else:  # pragma: no cover - 当前真实数据每条检测都有 track_id
                detection_id = int(row["detection_id"])
                instance_id = f"{class_slug}_det_{detection_id:03d}"
                identity_id = f"identity_{class_slug}_{detection_id:03d}"
            instances.append(
                {
                    "class_zh": class_zh,
                    "class_en": classes[class_zh]["en"],
                    "instance_id": instance_id,
                    "identity_id": identity_id,
                    "bbox_px": bbox,
                    "occlusion": "unknown",
                    "truncated": False,
                    "score": round(float(row["conf"]), 6),
                    "source": "owlv2",
                }
            )

        if not instances:
            continue
        label = {
            "schema_version": dm.SCHEMA_VERSION,
            "image_id": image.image_id,
            "image_sha256": image.sha256,
            "width": image.width,
            "height": image.height,
            "captured_at": image.captured_at,
            "label_version": 1,
            "annotator": "ai_assisted",
            "verified": False,
            "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
            "instances": instances,
            "notes": (
                "AI 辅助初标：由 Findy 验收数据库中的 OWLv2 检测结果（capture_id="
                f"{capture_id}）导出，bbox 已裁剪到图像边界；待人工复核，"
                "尚未人工复核前禁止当作已验证 ground truth 使用。"
            ),
        }
        # 校验后再写盘
        fake_record = {
            "image_id": image.image_id,
            "sha256": image.sha256,
            "width": image.width,
            "height": image.height,
        }
        dm.validate_label(label, fake_record, classes, source=f"seed:{image.image_id}")
        destination = labels_dir / f"{image.image_id}.json"
        if destination.exists() and not overwrite:
            print(f"[seed] 跳过已有标注: {destination.name}")
            continue
        labels_dir.mkdir(parents=True, exist_ok=True)
        dm.write_json(destination, label)
        written.append(destination)
        print(f"[seed] 写入 AI 初标 {destination.name}（{len(instances)} 个实例, verified=false）")
    return written


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="复制真实 ESP32 抓拍并导出 AI 辅助初标（原始图像不提交 git）")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="真机抓拍 images 根目录")
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW, help="目标原始图像根目录（应为 data/datasets/...）")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR, help="仓库内数据集元数据目录")
    parser.add_argument("--dataset-id", default="real_esp32_m1", help="数据集 ID")
    parser.add_argument("--session-id", default=None, help="session_id（默认由抓拍目录名推导）")
    parser.add_argument("--source-kind", default="esp32", choices=sorted(dm.ALLOWED_SOURCES), help="source 字段")
    parser.add_argument("--license-status", default="local_only", choices=sorted(dm.ALLOWED_LICENSE))
    parser.add_argument("--seed-db", type=Path, default=DEFAULT_SEED_DB, help="验收 SQLite（只读）")
    parser.add_argument("--seed-captures", default="1,2,7,10", help="导出为 AI 初标的 capture id，逗号分隔；空串表示不导出")
    parser.add_argument("--overwrite-labels", action="store_true", help="允许覆盖已有初标（默认跳过，保护人工复核结果）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    source = _resolve(args.source)
    raw_root = _resolve(args.raw)
    dataset_dir = _resolve(args.dataset_dir)
    labels_dir = dataset_dir / "labels"
    meta_path = dataset_dir / "source_meta.json"
    session_id = args.session_id or "esp32m1_" + source.parent.name.removeprefix("real_")

    try:
        if not source.exists():
            raise dm.DatasetError(f"真机抓拍目录不存在: {source}")
        records = copy_raw(source, raw_root)
        meta = make_source_meta(args.dataset_id, session_id, args.source_kind, args.license_status, records)
        dm.assert_no_absolute_paths(meta, "source_meta")
        dm.write_json(meta_path, meta)
        print(f"[raw] 已复制 {len(records)} 张原始图像 -> {raw_root}（逐字节保留，位于 .gitignore 的 /data/datasets/）")
        print(f"[meta] 已写入 {meta_path}（session_id={session_id}）")

        capture_ids = [int(item) for item in args.seed_captures.split(",") if item.strip()]
        if capture_ids:
            db_path = _resolve(args.seed_db)
            written = seed_ai_labels(
                db_path,
                capture_ids,
                raw_root,
                labels_dir,
                overwrite=args.overwrite_labels,
            )
            print(f"[seed] 本次写入 {len(written)} 个 AI 辅助初标文件 -> {labels_dir}")
        else:
            print("[seed] 未指定 --seed-captures，跳过 AI 初标导出")
    except dm.DatasetError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
