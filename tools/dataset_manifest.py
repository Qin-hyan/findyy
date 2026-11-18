"""Findy 数据集清单与防泄漏划分工具。

职责（纯标准库 + PyYAML + Pillow，不依赖检测模型）：
  * 扫描原始图像目录，计算 sha256 / 尺寸 / 采集时间；
  * 读取并严格校验标注 JSON（类别、实例、身份、bbox、条件）；
  * 按 burst（同一 session 内相邻抓拍间隔 <= 90s）分组；
  * 按 burst 稳定哈希做 train/val/test 划分（默认 70/15/15，小样本时确定性补齐非空）；
  * 生成 temporal re-ID 划分（同一 identity 早期观测 -> gallery，后期观测 -> query）；
  * 生成 manifest.jsonl / splits.json / cardinality.json；
  * `--check` 重新计算并与已提交清单对比，检测原始图像/标注/清单漂移。

隐私约束：manifest 与标注里只允许相对 dataset 的路径，禁止绝对路径、禁止图像内容。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "1.0"
BURST_GAP_SECONDS = 90
SPLIT_LABELS = ("train", "val", "test")
DEFAULT_SPLIT_PCT = {"train": 70, "val": 15, "test": 15}
SPLIT_SALT = "findy-dataset-v1"
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
ALLOWED_SOURCES = {"esp32", "replay", "upload", "unknown"}
ALLOWED_LICENSE = {"local_only", "user_approved"}
CONDITION_VALUES = {
    "lighting": {"bright", "normal", "dim", "backlit", "unknown"},
    "occlusion": {"none", "partial", "heavy", "unknown"},
    "distance": {"near", "mid", "far", "unknown"},
}
CONDITION_KEYS = tuple(CONDITION_VALUES)
INSTANCE_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+){1,7}$")
IMAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")
# 字符串中间出现的盘符路径 / UNC 路径也禁止（但不要误伤 http:// 这类 URL）
ABS_PATH_ANYWHERE_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]|\\\\")
FORBIDDEN_LABEL_KEYS = {"image_data", "image_bytes", "image_base64", "jpeg_bytes", "thumbnail_bytes"}

_TS_COMPACT_RE = re.compile(r"(\d{8})T(\d{6})Z")
_TS_DASH_RE = re.compile(r"(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})")


class DatasetError(RuntimeError):
    """数据集构建/校验失败。CLI 会把该异常转成非 0 退出码。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def display_path(path: Path) -> str:
    """日志/报告里优先用相对仓库根的路径，避免把本机绝对路径写进文档。"""
    try:
        return path.resolve().relative_to(Path(__file__).resolve().parent.parent).as_posix()
    except (ValueError, OSError):
        return path.name


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_captured_at(filename: str) -> str | None:
    """从文件名解析采集时间；支持 `20261029T042541Z` 与 `2026-10-28T10-00-00`。"""
    m = _TS_COMPACT_RE.search(filename)
    if m:
        dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        return iso_utc(dt)
    m = _TS_DASH_RE.search(filename)
    if m:
        dt = datetime.strptime(
            f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}", "%Y-%m-%dT%H:%M:%S"
        ).replace(tzinfo=timezone.utc)
        return iso_utc(dt)
    return None


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug or "class"


def is_valid_instance_id(value: str) -> bool:
    return isinstance(value, str) and bool(INSTANCE_ID_RE.match(value))


def load_class_catalog(path: Path) -> dict[str, dict[str, Any]]:
    """读取 config/objects.yaml，返回 {中文类别: {en, context_only}}。"""
    try:
        import yaml  # 局部导入，避免工具在无 PyYAML 时无法给出友好错误
    except ImportError as exc:  # pragma: no cover
        raise DatasetError("需要 PyYAML 才能读取类别词表（pip install pyyaml）") from exc
    if not path.exists():
        raise DatasetError(f"类别词表不存在: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    catalog: dict[str, dict[str, Any]] = {}
    for item in raw.get("classes") or []:
        zh = str(item.get("zh") or "").strip()
        en = str(item.get("en") or "").strip()
        if not zh or not en:
            raise DatasetError(f"类别词表条目缺少 zh/en: {item!r}")
        if zh in catalog:
            raise DatasetError(f"类别词表重复类别: {zh}")
        catalog[zh] = {"en": en, "context_only": bool(item.get("context_only", False))}
    if not catalog:
        raise DatasetError(f"类别词表为空: {path}")
    return catalog


def assert_no_absolute_paths(obj: Any, where: str) -> None:
    """递归检查标注/元数据里不出现绝对路径（隐私与可移植性红线）。"""
    if isinstance(obj, str):
        if ABS_PATH_RE.match(obj) or ABS_PATH_ANYWHERE_RE.search(obj):
            raise DatasetError(f"{where} 含绝对路径，禁止: {obj[:80]!r}")
        if len(obj) > 8192:
            raise DatasetError(f"{where} 含超长字符串字段（疑似图像内容），禁止")
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if key in FORBIDDEN_LABEL_KEYS:
                raise DatasetError(f"{where} 含禁止字段 {key!r}（不得把图像内容写进标注）")
            assert_no_absolute_paths(value, f"{where}.{key}")
    elif isinstance(obj, (list, tuple)):
        for i, value in enumerate(obj):
            assert_no_absolute_paths(value, f"{where}[{i}]")


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, canonical_json(obj))


def write_jsonl(path: Path, records: Iterable[dict[str, Any]]) -> None:
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in records]
    atomic_write_text(path, "\n".join(lines) + "\n")


def load_manifest_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise DatasetError(f"manifest 不存在: {path}")
    records: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"{path}:{line_no} 不是合法 JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise DatasetError(f"{path}:{line_no} manifest 记录必须是 JSON 对象")
        records.append(record)
    return records


def normalize_conditions(raw: Any, where: str) -> dict[str, str]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise DatasetError(f"{where}: conditions 必须是对象")
    extra = set(raw) - set(CONDITION_VALUES)
    if extra:
        raise DatasetError(f"{where}: conditions 含未知键 {sorted(extra)}")
    out: dict[str, str] = {}
    for key in CONDITION_KEYS:
        value = str(raw.get(key, "unknown") or "unknown")
        if value not in CONDITION_VALUES[key]:
            raise DatasetError(f"{where}: conditions.{key}={value!r} 非法（允许 {sorted(CONDITION_VALUES[key])}）")
        out[key] = value
    return out


# ---------------------------------------------------------------------------
# 扫描与标注校验
# ---------------------------------------------------------------------------


@dataclass
class ScannedImage:
    rel_path: str
    abs_path: Path
    sha256: str
    bytes: int
    width: int
    height: int
    image_id: str
    captured_at: str
    captured_at_source: str


def _open_image_size(path: Path) -> tuple[int, int]:
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover
        raise DatasetError("需要 Pillow 才能读取图像尺寸（pip install pillow）") from exc
    try:
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception as exc:  # noqa: BLE001 - 统一转成数据集错误
        raise DatasetError(f"无法读取图像 {path.name}: {exc}") from exc


def scan_images(raw_root: Path) -> list[ScannedImage]:
    """扫描原始图像根目录（只读），返回按 rel_path 排序的结果。"""
    if not raw_root.exists() or not raw_root.is_dir():
        raise DatasetError(f"原始图像目录不存在: {raw_root}")
    files = sorted(
        (p for p in raw_root.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS),
        key=lambda p: p.relative_to(raw_root).as_posix(),
    )
    if not files:
        raise DatasetError(f"原始图像目录里没有图像: {raw_root}")

    seen_sha: dict[str, str] = {}
    seen_id: dict[str, str] = {}
    scanned: list[ScannedImage] = []
    for path in files:
        rel = path.relative_to(raw_root).as_posix()
        image_id = path.stem
        if not IMAGE_ID_RE.match(image_id):
            raise DatasetError(f"image_id 不合法（来自文件名）: {rel}")
        if image_id in seen_id:
            raise DatasetError(f"image_id 重复: {rel} 与 {seen_id[image_id]}")
        seen_id[image_id] = rel

        digest = sha256_file(path)
        if digest in seen_sha:
            raise DatasetError(f"重复图像（sha256 相同）: {rel} 与 {seen_sha[digest]}")
        seen_sha[digest] = rel

        width, height = _open_image_size(path)
        captured = parse_captured_at(path.name)
        source = "filename"
        if captured is None:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            captured = iso_utc(mtime)
            source = "file_mtime"
        scanned.append(
            ScannedImage(
                rel_path=rel,
                abs_path=path,
                sha256=digest,
                bytes=path.stat().st_size,
                width=width,
                height=height,
                image_id=image_id,
                captured_at=captured,
                captured_at_source=source,
            )
        )
    return scanned


def validate_label(
    label: dict[str, Any],
    image: dict[str, Any],
    classes: dict[str, dict[str, Any]],
    source: str = "label",
) -> None:
    """严格校验单个标注文件；不合法直接抛 DatasetError。"""
    if not isinstance(label, dict):
        raise DatasetError(f"{source}: 标注必须是 JSON 对象")
    assert_no_absolute_paths(label, source)

    for key in ("image_id", "image_sha256", "label_version", "annotator", "verified", "instances", "conditions"):
        if key not in label:
            raise DatasetError(f"{source}: 缺少字段 {key}")

    if label["image_id"] != image["image_id"]:
        raise DatasetError(f"{source}: image_id={label['image_id']!r} 与图像 {image['image_id']!r} 不一致")
    if label["image_sha256"] != image["sha256"]:
        raise DatasetError(
            f"{source}: image_sha256 与磁盘不一致（标注过期或图像被替换）"
            f" 期望 {image['sha256'][:12]}... 实际 {str(label['image_sha256'])[:12]}..."
        )
    if not isinstance(label["label_version"], int) or label["label_version"] < 1:
        raise DatasetError(f"{source}: label_version 必须是 >=1 的整数")
    if not isinstance(label["annotator"], str) or not label["annotator"].strip():
        raise DatasetError(f"{source}: annotator 必须是非空字符串")
    if not isinstance(label["verified"], bool):
        raise DatasetError(f"{source}: verified 必须是布尔值")
    normalize_conditions(label["conditions"], source)

    if "width" in label and int(label["width"]) != int(image["width"]):
        raise DatasetError(f"{source}: width={label['width']} 与图像宽度 {image['width']} 不一致")
    if "height" in label and int(label["height"]) != int(image["height"]):
        raise DatasetError(f"{source}: height={label['height']} 与图像高度 {image['height']} 不一致")

    instances = label["instances"]
    if not isinstance(instances, list):
        raise DatasetError(f"{source}: instances 必须是数组")
    seen_instance_ids: set[str] = set()
    width, height = int(image["width"]), int(image["height"])
    for idx, inst in enumerate(instances):
        where = f"{source}.instances[{idx}]"
        if not isinstance(inst, dict):
            raise DatasetError(f"{where}: 必须是对象")
        class_zh = inst.get("class_zh")
        custom_class = bool(inst.get("custom_class"))
        if class_zh in classes:
            if classes[class_zh]["context_only"]:
                raise DatasetError(f"{where}: 类别 {class_zh!r} 是 context_only，不能作为物品实例标注")
            if "class_en" in inst and str(inst["class_en"]) != classes[class_zh]["en"]:
                raise DatasetError(f"{where}: class_en={inst['class_en']!r} 与词表不一致")
        elif custom_class:
            if not str(class_zh or "").strip():
                raise DatasetError(f"{where}: 自定义类别 class_zh 不能为空")
            if not str(inst.get("class_en") or "").strip():
                raise DatasetError(f"{where}: 自定义类别必须提供 class_en")
        else:
            raise DatasetError(f"{where}: 未知类别 {class_zh!r}（不在 config/objects.yaml；自定义类别需 custom_class=true）")
        bbox = inst.get("bbox_px")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox
        ):
            raise DatasetError(f"{where}: bbox_px 必须是 4 个有限数值 [x1,y1,x2,y2]")
        x1, y1, x2, y2 = (float(v) for v in bbox)
        if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            raise DatasetError(
                f"{where}: bbox_px 越界或宽高非正: {bbox!r}（图像 {width}x{height}）"
            )
        instance_id = inst.get("instance_id")
        identity_id = inst.get("identity_id")
        if not is_valid_instance_id(instance_id):
            raise DatasetError(
                f"{where}: instance_id={instance_id!r} 不合法，应形如 keyboard_desk_01（小写字母/数字/下划线）"
            )
        if not is_valid_instance_id(identity_id):
            raise DatasetError(
                f"{where}: identity_id={identity_id!r} 不合法，应形如 identity_keyboard_desk_01"
            )
        if instance_id in seen_instance_ids:
            raise DatasetError(f"{where}: 同一图像内 instance_id 重复: {instance_id}")
        seen_instance_ids.add(instance_id)

        occlusion = str(inst.get("occlusion", "unknown") or "unknown")
        if occlusion not in CONDITION_VALUES["occlusion"]:
            raise DatasetError(f"{where}: occlusion={occlusion!r} 非法")
        if "truncated" in inst and not isinstance(inst["truncated"], bool):
            raise DatasetError(f"{where}: truncated 必须是布尔值")
        if "score" in inst and inst["score"] is not None:
            score = inst["score"]
            if not isinstance(score, (int, float)) or not (0.0 <= float(score) <= 1.0):
                raise DatasetError(f"{where}: score 必须在 [0,1]")


def load_annotations(
    labels_dir: Path,
    images_by_id: dict[str, dict[str, Any]],
    classes: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """读取 labels_dir/*.json，校验后返回 {image_id: label}。"""
    if not labels_dir.exists():
        return {}
    if not labels_dir.is_dir():
        raise DatasetError(f"标注目录不是目录: {labels_dir}")
    labels: dict[str, dict[str, Any]] = {}
    for path in sorted(labels_dir.glob("*.json")):
        label_id = path.stem
        if label_id not in images_by_id:
            raise DatasetError(f"标注文件 {path.name} 引用了不存在的图像 image_id={label_id}")
        if label_id in labels:
            raise DatasetError(f"标注文件重复: {path}")
        try:
            label = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DatasetError(f"标注 {path.name} 不是合法 JSON: {exc}") from exc
        validate_label(label, images_by_id[label_id], classes, source=f"labels/{path.name}")
        labels[label_id] = label
    return labels


# ---------------------------------------------------------------------------
# 划分算法
# ---------------------------------------------------------------------------


def _split_from_hash(burst_id: str, salt: str) -> str:
    digest = hashlib.sha256(f"{salt}|{burst_id}".encode("utf-8")).hexdigest()
    pct = int(digest[:8], 16) % 100
    if pct < DEFAULT_SPLIT_PCT["train"]:
        return "train"
    if pct < DEFAULT_SPLIT_PCT["train"] + DEFAULT_SPLIT_PCT["val"]:
        return "val"
    return "test"


def assign_burst_splits(burst_ids: list[str], salt: str = SPLIT_SALT) -> dict[str, str]:
    """按 burst 稳定哈希分 split；burst 数 >=3 且某 split 为空时做确定性再平衡。

    再平衡只在小样本时触发，且按 burst_id 排序取“最大 split 的最后一个 burst”
    移给空 split，结果仍可重复。相邻帧/同一 burst 永不跨 split。
    """
    order = sorted(set(burst_ids))
    assignment = {burst_id: _split_from_hash(burst_id, salt) for burst_id in order}
    if len(order) >= 3:
        for target in ("test", "val", "train"):
            counts = Counter(assignment.values())
            if counts[target] == 0:
                donors = [s for s in ("train", "val", "test") if counts[s] > 1]
                if not donors:
                    continue
                donor = max(donors, key=lambda s: (counts[s], -SPLIT_LABELS.index(s)))
                candidates = [b for b in order if assignment[b] == donor]
                assignment[candidates[-1]] = target
    return assignment


def compute_bursts(records: list[dict[str, Any]], gap_seconds: int = BURST_GAP_SECONDS) -> list[dict[str, Any]]:
    """同一 session 内按采集时间排序，相邻间隔 <= gap_seconds 的连续抓拍归为一个 burst。"""
    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_session[record["session_id"]].append(record)

    bursts: list[dict[str, Any]] = []
    for session_id in sorted(by_session):
        items = sorted(by_session[session_id], key=lambda r: (r["captured_at"], r["image_id"]))
        groups: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        previous_dt: datetime | None = None
        for record in items:
            dt = parse_iso(record["captured_at"])
            if dt is None:
                raise DatasetError(f"captured_at 无法解析: {record['image_id']}")
            if current and previous_dt is not None and (dt - previous_dt).total_seconds() > gap_seconds:
                groups.append(current)
                current = []
            current.append(record)
            previous_dt = dt
        if current:
            groups.append(current)

        for group in groups:
            first_id = group[0]["image_id"]
            burst_id = "b_" + hashlib.sha256(f"{session_id}|{first_id}".encode("utf-8")).hexdigest()[:10]
            bursts.append(
                {
                    "burst_id": burst_id,
                    "session_id": session_id,
                    "image_ids": [r["image_id"] for r in group],
                    "started_at": group[0]["captured_at"],
                    "ended_at": group[-1]["captured_at"],
                    "image_count": len(group),
                }
            )
    bursts.sort(key=lambda b: (b["started_at"], b["burst_id"]))
    return bursts


def compute_temporal_reid_split(
    records: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """同一 identity 的早期观测进 gallery、后期观测进 query（跨时段 re-ID 评估）。"""
    observations: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for record in records:
        label = labels.get(record["image_id"])
        if not label:
            continue
        for inst in label["instances"]:
            observations[inst["identity_id"]].append((record["captured_at"], record["image_id"]))

    gallery: set[str] = set()
    query: set[str] = set()
    identities: dict[str, dict[str, Any]] = {}
    for identity_id in sorted(observations):
        # 同一身份在同一图像里可能有多条实例，按图像去重
        per_image: dict[str, str] = {}
        for captured_at, image_id in observations[identity_id]:
            if image_id not in per_image or captured_at < per_image[image_id]:
                per_image[image_id] = captured_at
        items = sorted(per_image.items(), key=lambda kv: (kv[1], kv[0]))
        if len(items) < 2:
            identities[identity_id] = {
                "observations": len(items),
                "status": "INSUFFICIENT_OBSERVATIONS",
                "gallery": [items[0][0]] if items else [],
                "query": [],
            }
            continue
        cut = (len(items) + 1) // 2  # 早期一半 -> gallery
        early = [item[0] for item in items[:cut]]
        late = [item[0] for item in items[cut:]]
        if not late:  # pragma: no cover - cut 保证 n>=2 时 late 非空
            early, late = items[:-1], items[-1:]
            early = [item[0] for item in early]
            late = [item[0] for item in late]
        gallery.update(early)
        query.update(late)
        identities[identity_id] = {
            "observations": len(items),
            "status": "OK",
            "gallery": early,
            "query": late,
        }

    status = "OK" if gallery and query else "INSUFFICIENT_IDENTITY_OBSERVATIONS"
    return {
        "status": status,
        "description": "同一 identity 早期观测为 gallery，后期观测为 query；用于跨时段 re-ID 评估，不是检测划分",
        "gallery": sorted(gallery),
        "query": sorted(query),
        "identities": identities,
    }


# ---------------------------------------------------------------------------
# 构建
# ---------------------------------------------------------------------------


@dataclass
class BuildResult:
    dataset_id: str
    raw_root: Path
    manifest: list[dict[str, Any]]
    splits: dict[str, Any]
    cardinality: dict[str, Any]
    labels: dict[str, dict[str, Any]]


def _load_source_meta(path: Path | None, dataset_id: str) -> dict[str, Any]:
    if path is None or not path.exists():
        return {
            "dataset_id": dataset_id,
            "defaults": {
                "source": "unknown",
                "session_id": dataset_id,
                "license_status": "local_only",
                "conditions": {key: "unknown" for key in CONDITION_KEYS},
            },
            "images": {},
        }
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DatasetError(f"source_meta 不是合法 JSON: {path}: {exc}") from exc
    assert_no_absolute_paths(meta, f"source_meta({path.name})")
    if not isinstance(meta, dict):
        raise DatasetError(f"source_meta 必须是 JSON 对象: {path}")
    defaults = meta.setdefault("defaults", {})
    defaults.setdefault("source", "unknown")
    defaults.setdefault("session_id", dataset_id)
    defaults.setdefault("license_status", "local_only")
    defaults.setdefault("conditions", {key: "unknown" for key in CONDITION_KEYS})
    meta.setdefault("images", {})
    return meta


def build_dataset(
    raw_root: Path,
    labels_dir: Path,
    dataset_id: str,
    *,
    catalog_path: Path,
    source_meta_path: Path | None = None,
    source_override: str | None = None,
    session_override: str | None = None,
    split_salt: str = SPLIT_SALT,
    burst_gap_seconds: int = BURST_GAP_SECONDS,
) -> BuildResult:
    """扫描 + 校验 + 划分，返回内存中的完整结果（不写盘）。"""
    classes = load_class_catalog(catalog_path)
    meta = _load_source_meta(source_meta_path, dataset_id)
    defaults = meta["defaults"]
    overrides = meta.get("images") or {}
    if not isinstance(overrides, dict):
        raise DatasetError("source_meta.images 必须是对象（rel_path -> 覆盖字段）")

    scanned = scan_images(raw_root)
    manifest: list[dict[str, Any]] = []
    for image in scanned:
        override = overrides.get(image.rel_path) or {}
        if not isinstance(override, dict):
            raise DatasetError(f"source_meta.images[{image.rel_path}] 必须是对象")
        source = source_override or override.get("source") or defaults.get("source") or "unknown"
        session_id = session_override or override.get("session_id") or defaults.get("session_id") or dataset_id
        license_status = override.get("license_status") or defaults.get("license_status") or "local_only"
        conditions = normalize_conditions(
            override.get("conditions", defaults.get("conditions")), f"source_meta[{image.rel_path}]"
        )
        captured_at = override.get("captured_at") or image.captured_at
        if parse_iso(captured_at) is None:
            raise DatasetError(f"source_meta[{image.rel_path}] captured_at 无法解析: {captured_at!r}")
        if source not in ALLOWED_SOURCES:
            raise DatasetError(f"source_meta[{image.rel_path}] source={source!r} 非法（允许 {sorted(ALLOWED_SOURCES)}）")
        if license_status not in ALLOWED_LICENSE:
            raise DatasetError(
                f"source_meta[{image.rel_path}] license_status={license_status!r} 非法（允许 {sorted(ALLOWED_LICENSE)}）"
            )
        if not isinstance(session_id, str) or not session_id.strip():
            raise DatasetError(f"source_meta[{image.rel_path}] session_id 必须是非空字符串")
        manifest.append(
            {
                "image_id": image.image_id,
                "rel_path": image.rel_path,
                "sha256": image.sha256,
                "bytes": image.bytes,
                "width": image.width,
                "height": image.height,
                "captured_at": captured_at,
                "captured_at_source": override.get("captured_at_source", image.captured_at_source),
                "source": source,
                "session_id": session_id,
                "license_status": license_status,
                "conditions": conditions,
            }
        )

    images_by_id = {record["image_id"]: record for record in manifest}

    # 标注：这里先算出 labels，用于填充 manifest 与 temporal split
    if labels_dir.exists():
        # 提前把原始磁盘文件里的 sha 放进 image dict 供 validate_label 使用
        labels = load_annotations(labels_dir, images_by_id, classes)
    else:
        labels = {}

    bursts = compute_bursts(manifest, gap_seconds=burst_gap_seconds)
    burst_split = assign_burst_splits([b["burst_id"] for b in bursts], salt=split_salt)
    for burst in bursts:
        burst["split"] = burst_split[burst["burst_id"]]
    for record in manifest:
        record["burst_id"] = next(b["burst_id"] for b in bursts if record["image_id"] in b["image_ids"])
        record["split"] = burst_split[record["burst_id"]]

    # 标注摘要写入 manifest
    for record in manifest:
        label = labels.get(record["image_id"])
        if not label:
            record.update(
                {
                    "labeled": False,
                    "label_file": None,
                    "label_sha256": None,
                    "label_version": None,
                    "annotator": None,
                    "verified": False,
                    "instance_count": 0,
                    "class_counts": {},
                }
            )
            continue
        label_path = labels_dir / f"{record['image_id']}.json"
        class_counts = Counter(inst["class_zh"] for inst in label["instances"])
        record.update(
            {
                "labeled": True,
                "label_file": f"labels/{record['image_id']}.json",
                "label_sha256": sha256_file(label_path),
                "label_version": label["label_version"],
                "annotator": label["annotator"],
                "verified": bool(label["verified"]),
                "instance_count": len(label["instances"]),
                "class_counts": dict(sorted(class_counts.items())),
            }
        )

    splits = {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "algorithm": {
            "standard": {
                "name": "burst_hash_v1",
                "description": "同一 session 内相邻抓拍间隔 <=90s 聚为 burst；按 burst 稳定哈希分 train/val/test（目标 70/15/15），保证相邻帧不跨 split",
                "burst_gap_seconds": burst_gap_seconds,
                "salt": split_salt,
                "target_ratio": DEFAULT_SPLIT_PCT,
                "rebalance": "burst 数 >=3 且某 split 为空时，按 burst_id 排序确定性补齐；只影响小样本",
            },
            "temporal_reid": {
                "name": "identity_temporal_v1",
                "description": "同一 identity 的早期观测进 gallery、后期观测进 query（按采集时间排序，前一半 gallery）",
            },
        },
        "standard": {
            split: sorted(r["image_id"] for r in manifest if r["split"] == split) for split in SPLIT_LABELS
        },
        "bursts": bursts,
        "temporal_reid": compute_temporal_reid_split(manifest, labels),
    }

    cardinality = build_cardinality(manifest, labels, bursts, classes, dataset_id)
    return BuildResult(
        dataset_id=dataset_id,
        raw_root=raw_root,
        manifest=manifest,
        splits=splits,
        cardinality=cardinality,
        labels=labels,
    )


def build_cardinality(
    manifest: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
    bursts: list[dict[str, Any]],
    classes: dict[str, dict[str, Any]],
    dataset_id: str,
) -> dict[str, Any]:
    labeled_records = [r for r in manifest if r["labeled"]]
    instances = [inst for label in labels.values() for inst in label["instances"]]
    by_class: Counter[str] = Counter(inst["class_zh"] for inst in instances)
    images_by_class: Counter[str] = Counter()
    for label in labels.values():
        images_by_class.update({inst["class_zh"] for inst in label["instances"]})
    conditions: dict[str, Counter[str]] = {
        key: Counter(r["conditions"][key] for r in manifest) for key in CONDITION_KEYS
    }
    sources = Counter(r["source"] for r in manifest)
    license_status = Counter(r["license_status"] for r in manifest)
    sessions = Counter(r["session_id"] for r in manifest)

    split_stats: dict[str, dict[str, Any]] = {}
    for split in SPLIT_LABELS:
        split_records = [r for r in manifest if r["split"] == split]
        split_stats[split] = {
            "images": len(split_records),
            "labeled_images": sum(1 for r in split_records if r["labeled"]),
            "bursts": len({r["burst_id"] for r in split_records}),
            "instances": sum(r["instance_count"] for r in split_records),
            "sessions": sorted({r["session_id"] for r in split_records}),
        }

    identity_obs: Counter[str] = Counter()
    for label in labels.values():
        for inst in label["instances"]:
            identity_obs[inst["identity_id"]] += 1
    temporal = compute_temporal_reid_split(manifest, labels)

    annotators: Counter[str] = Counter(label["annotator"] for label in labels.values())
    versions: Counter[str] = Counter(str(label["label_version"]) for label in labels.values())
    total = len(manifest)
    labeled = len(labeled_records)
    total_instances = len(instances)
    unknown_conditions = sum(
        1 for r in manifest if any(r["conditions"][key] == "unknown" for key in CONDITION_KEYS)
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "images": {
            "total": total,
            "labeled": labeled,
            "unlabeled": total - labeled,
            "labeled_ratio": round(labeled / total, 4) if total else 0.0,
            "unlabeled_ratio": round((total - labeled) / total, 4) if total else 0.0,
            "with_unknown_conditions": unknown_conditions,
        },
        "instances": {
            "total": total_instances,
            "verified": sum(len(l["instances"]) for l in labels.values() if l["verified"]),
            "unverified": sum(len(l["instances"]) for l in labels.values() if not l["verified"]),
            "by_class": dict(sorted(by_class.items())),
            "images_by_class": dict(sorted(images_by_class.items())),
        },
        "conditions": {key: dict(sorted(counter.items())) for key, counter in conditions.items()},
        "sources": dict(sorted(sources.items())),
        "license_status": dict(sorted(license_status.items())),
        "sessions": dict(sorted(sessions.items())),
        "bursts": {
            "count": len(bursts),
            "multi_image": sum(1 for b in bursts if b["image_count"] > 1),
            "max_images_per_burst": max((b["image_count"] for b in bursts), default=0),
        },
        "splits": split_stats,
        "identities": {
            "count": len(identity_obs),
            "with_multiple_observations": sum(1 for n in identity_obs.values() if n >= 2),
            "observations_by_identity": dict(sorted(identity_obs.items())),
        },
        "labels": {
            "annotators": dict(sorted(annotators.items())),
            "label_versions": dict(sorted(versions.items())),
            "verified_images": sum(1 for label in labels.values() if label["verified"]),
        },
        "temporal_reid": {
            "status": temporal["status"],
            "gallery_images": len(temporal["gallery"]),
            "query_images": len(temporal["query"]),
            "identities_with_gallery_and_query": sum(
                1 for info in temporal["identities"].values() if info["status"] == "OK"
            ),
        },
        "catalog": {
            "classes_total": len(classes),
            "detectable_classes": sum(1 for c in classes.values() if not c["context_only"]),
        },
    }


# ---------------------------------------------------------------------------
# 输出与 --check
# ---------------------------------------------------------------------------


def write_outputs(result: BuildResult, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(out_dir / "manifest.jsonl", result.manifest)
    write_json(out_dir / "splits.json", result.splits)
    write_json(out_dir / "cardinality.json", result.cardinality)


def _compare_value(path: str, expected: Any, actual: Any, issues: list[str]) -> None:
    if expected != actual:
        issues.append(f"{path} 不一致（期望 {expected!r}，实际 {actual!r}）")


def check_outputs(result: BuildResult, out_dir: Path) -> list[str]:
    """把当前磁盘重建结果与已提交清单对比，返回漂移问题列表（空 = 一致）。"""
    issues: list[str] = []
    manifest_path = out_dir / "manifest.jsonl"
    splits_path = out_dir / "splits.json"
    cardinality_path = out_dir / "cardinality.json"
    for path in (manifest_path, splits_path, cardinality_path):
        if not path.exists():
            issues.append(f"缺少输出文件: {path}")
    if issues:
        return issues

    try:
        actual_manifest = load_manifest_jsonl(manifest_path)
        actual_splits = json.loads(splits_path.read_text(encoding="utf-8"))
        actual_cardinality = json.loads(cardinality_path.read_text(encoding="utf-8"))
    except (DatasetError, json.JSONDecodeError) as exc:
        return [f"已提交清单无法解析: {exc}"]

    expected_by_id = {record["image_id"]: record for record in result.manifest}
    actual_by_id = {record.get("image_id"): record for record in actual_manifest}
    for image_id in sorted(set(expected_by_id) - set(actual_by_id)):
        issues.append(f"manifest 缺少图像 {image_id}（磁盘上存在）")
    for image_id in sorted(set(actual_by_id) - set(expected_by_id)):
        issues.append(f"manifest 多出图像 {image_id}（磁盘上不存在或已删除）")
    for image_id in sorted(set(expected_by_id) & set(actual_by_id)):
        expected, actual = expected_by_id[image_id], actual_by_id[image_id]
        for key in sorted(expected):
            _compare_value(f"manifest[{image_id}].{key}", expected[key], actual.get(key), issues)

    _compare_value("splits.json", result.splits, actual_splits, issues)
    _compare_value("cardinality.json", result.cardinality, actual_cardinality, issues)
    return issues


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _default_paths() -> dict[str, Path]:
    repo_root = Path(__file__).resolve().parent.parent
    dataset_dir = repo_root / "datasets" / "real_esp32_m1"
    return {
        "repo_root": repo_root,
        "raw": repo_root / "data" / "datasets" / "real_esp32_m1" / "raw",
        "labels": dataset_dir / "labels",
        "out": dataset_dir,
        "meta": dataset_dir / "source_meta.json",
        "catalog": repo_root / "config" / "objects.yaml",
    }


def build_arg_parser() -> argparse.ArgumentParser:
    defaults = _default_paths()
    parser = argparse.ArgumentParser(
        description="生成/校验 Findy 数据集 manifest.jsonl、splits.json、cardinality.json"
    )
    parser.add_argument("--raw", type=Path, default=defaults["raw"], help="原始图像根目录（默认 data/datasets/real_esp32_m1/raw）")
    parser.add_argument("--labels", type=Path, default=defaults["labels"], help="标注 JSON 目录")
    parser.add_argument("--out", type=Path, default=defaults["out"], help="输出目录（datasets/<id>）")
    parser.add_argument("--meta", type=Path, default=defaults["meta"], help="source_meta.json（session/来源/条件/授权）")
    parser.add_argument("--catalog", type=Path, default=defaults["catalog"], help="config/objects.yaml")
    parser.add_argument("--dataset-id", default="real_esp32_m1", help="数据集 ID（也用于默认 session_id）")
    parser.add_argument("--source", default=None, choices=sorted(ALLOWED_SOURCES), help="覆盖 source 字段")
    parser.add_argument("--session-id", default=None, help="覆盖 session_id 字段")
    parser.add_argument("--split-salt", default=SPLIT_SALT, help="划分哈希盐（默认 findy-dataset-v1）")
    parser.add_argument("--burst-gap", type=int, default=BURST_GAP_SECONDS, help="burst 聚合最大间隔秒数（默认 90）")
    parser.add_argument("--check", action="store_true", help="只校验：重新计算并与已提交清单对比，漂移时退出码 1")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        result = build_dataset(
            args.raw,
            args.labels,
            args.dataset_id,
            catalog_path=args.catalog,
            source_meta_path=args.meta,
            source_override=args.source,
            session_override=args.session_id,
            split_salt=args.split_salt,
            burst_gap_seconds=args.burst_gap,
        )
    except DatasetError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    images = result.cardinality["images"]
    instances = result.cardinality["instances"]
    print(
        f"[dataset] {args.dataset_id}: images={images['total']} labeled={images['labeled']} "
        f"unlabeled={images['unlabeled']} instances={instances['total']} bursts={result.cardinality['bursts']['count']}"
    )
    print(
        "[dataset] splits: "
        + ", ".join(f"{split}={len(result.splits['standard'][split])}" for split in SPLIT_LABELS)
        + f"; temporal_reid={result.splits['temporal_reid']['status']}"
    )

    if args.check:
        issues = check_outputs(result, args.out)
        if issues:
            print(f"[check] DRIFT: 发现 {len(issues)} 处与磁盘/标注不一致", file=sys.stderr)
            for issue in issues:
                print(f"  - {issue}", file=sys.stderr)
            return 1
        print(f"[check] OK: manifest/splits/cardinality 与磁盘一致（{display_path(args.out)}）")
        return 0

    write_outputs(result, args.out)
    print(f"[dataset] 已写入 {display_path(args.out / 'manifest.jsonl')}")
    print(f"[dataset] 已写入 {display_path(args.out / 'splits.json')}")
    print(f"[dataset] 已写入 {display_path(args.out / 'cardinality.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
