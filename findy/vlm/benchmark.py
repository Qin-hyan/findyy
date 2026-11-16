"""统一 VLM Benchmark CLI。

默认输入目录：``data/acceptance_workbench/real_20261029_122456/images``（只读）。
默认 **不上传完整桌面图**：必须通过 ``--roi`` 提供物品区域，或显式传
``--allow-full-frame`` 确认接受隐私风险。

示例：:

    python -m findy.vlm.benchmark --dry-run
    python -m findy.vlm.benchmark --provider qwen --limit 5 --roi roi.json
    python -m findy.vlm.benchmark --provider qwen,glm --allow-full-frame

无 API Key 的 provider 会标记 ``NOT_VERIFIED`` 并跳过，不产生费用、不伪造结果。
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import httpx
from PIL import Image

from .config import (
    DEFAULT_VLM_CONFIG_PATH,
    ProviderConfig,
    VlmConfig,
    create_provider,
    load_vlm_config,
)
from .providers import (
    BudgetExceededError,
    MissingApiKeyError,
    VlmConfigError,
    VlmError,
    VlmRequest,
    VlmResult,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_IMAGES_DIR = (
    REPO_ROOT / "data" / "acceptance_workbench" / "real_20261029_122456" / "images"
)
SUPPORTED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_LIMIT = 5


# ---------------------------------------------------------------------------
# 图像 / ROI
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RoiSpec:
    """ROI 配置：默认 bbox，加上按文件名/相对路径覆盖的 bbox（像素坐标）。"""

    default: tuple[float, float, float, float] | None = None
    by_name: dict[str, tuple[float, float, float, float]] | None = None

    def for_image(self, path: Path, root: Path) -> tuple[float, float, float, float] | None:
        by_name = self.by_name or {}
        relative = path.relative_to(root).as_posix()
        for key in (relative, path.name, "*"):
            if key in by_name:
                return by_name[key]
        return self.default


def _coerce_bbox(value: Any, *, where: str) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError(f"{where}: bbox 必须是 [x1, y1, x2, y2]")
    numbers: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"{where}: bbox 坐标必须是数字")
        number = float(item)
        if not math.isfinite(number):
            raise ValueError(f"{where}: bbox 坐标必须是有限数字")
        numbers.append(number)
    x1, y1, x2, y2 = numbers
    if not (x2 > x1 and y2 > y1):
        raise ValueError(f"{where}: bbox 必须满足 x2>x1 且 y2>y1")
    return (x1, y1, x2, y2)


def load_roi_spec(path: str | os.PathLike) -> RoiSpec:
    """读取 ROI JSON。

    支持三种形状：

    * ``[x1, y1, x2, y2]``：所有图片共用；
    * ``{"bbox": [x1, y1, x2, y2]}``：所有图片共用；
    * ``{"图片名或相对路径": [x1, y1, x2, y2], "*": [...]}``：按图片映射。
    """

    roi_path = Path(path)
    if not roi_path.exists():
        raise FileNotFoundError(f"ROI 文件不存在: {roi_path}")
    data = json.loads(roi_path.read_text(encoding="utf-8"))
    if isinstance(data, (list, tuple)):
        return RoiSpec(default=_coerce_bbox(data, where=str(roi_path)))
    if isinstance(data, dict):
        if "bbox" in data:
            return RoiSpec(
                default=_coerce_bbox(data["bbox"], where=f"{roi_path}: bbox")
            )
        by_name: dict[str, tuple[float, float, float, float]] = {}
        for key, value in data.items():
            by_name[str(key)] = _coerce_bbox(value, where=f"{roi_path}: {key}")
        if not by_name:
            raise ValueError(f"{roi_path}: ROI 映射不能为空")
        return RoiSpec(by_name=by_name)
    raise ValueError(f"{roi_path}: ROI 必须是数组或对象")


def _check_bbox_bounds(
    bbox: tuple[float, float, float, float],
    width: int,
    height: int,
    *,
    where: str,
) -> None:
    x1, y1, x2, y2 = bbox
    if x1 < 0 or y1 < 0 or x2 > width or y2 > height:
        raise ValueError(
            f"{where}: ROI 超出图像范围（图像 {width}x{height}，bbox={list(bbox)}）"
        )


def _inspect_image(path: Path, roi: tuple[float, float, float, float] | None) -> dict[str, Any]:
    with Image.open(path) as image:
        width, height = image.size
        mode = image.mode
    if width <= 0 or height <= 0:
        raise ValueError(f"{path}: 图像尺寸非法")
    if roi is not None:
        _check_bbox_bounds(roi, width, height, where=str(path))
    return {"width": width, "height": height, "mode": mode}


def _prepare_image(
    path: Path,
    roi: tuple[float, float, float, float] | None,
) -> bytes:
    """读取图像；有 ROI 时裁剪，统一转成 JPEG 字节。"""

    with Image.open(path) as opened:
        width, height = opened.size
        if roi is not None:
            _check_bbox_bounds(roi, width, height, where=str(path))
        image = opened.convert("RGB")
        if roi is not None:
            image = image.crop(tuple(int(round(v)) for v in roi))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=92)
        return buffer.getvalue()


def discover_images(root: Path, limit: int | None) -> list[Path]:
    if not root.exists():
        raise FileNotFoundError(f"图片目录不存在: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"图片路径不是目录: {root}")
    images = sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )
    if limit is not None and limit > 0:
        images = images[:limit]
    return images


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------


def percentile(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (len(ordered) - 1) * (p / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        result = ordered[low]
    else:
        weight = rank - low
        result = ordered[low] * (1.0 - weight) + ordered[high] * weight
    return round(result, 2)


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _merge_usage(total: Counter[str], usage: Mapping[str, int]) -> None:
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            total[key] += value


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def _provider_base_report(
    cfg: ProviderConfig,
    *,
    environ: Mapping[str, str],
) -> dict[str, Any]:
    return {
        "name": cfg.name,
        "provider": cfg.provider,
        "model_id": cfg.model_id,
        "enabled": cfg.enabled,
        "api_key_configured": cfg.has_api_key(environ),
        "base_url": cfg.base_url,
        "status": "UNKNOWN",
        "request_count": 0,
        "success_count": 0,
        "schema_valid_count": 0,
        "success_rate": None,
        "json_compliance_rate": None,
        "http_attempts": 0,
        "latency_ms": {"p50": None, "p95": None},
        "usage": None,
        "usage_complete": True,
        "estimated_cost_cny": None,
        "cost_complete": cfg.input_price_per_mtok is not None
        and cfg.output_price_per_mtok is not None,
        "not_verified_reason": None,
        "errors": [],
    }


def _not_verified_entry(cfg: ProviderConfig, reason: str) -> dict[str, str]:
    return {"provider": cfg.name, "provider_type": cfg.provider, "reason": reason}


def _new_report(*, dry_run: bool, config: VlmConfig, images_dir: Path) -> dict[str, Any]:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "dry_run" if dry_run else "real",
        "dry_run": dry_run,
        "config_path": str(config.source_path) if config.source_path else None,
        "images_dir": str(images_dir),
        "image_count": 0,
        "images": [],
        "privacy": {},
        "providers": [],
        "requests": 0,
        "success_count": 0,
        "schema_valid_count": 0,
        "success_rate": None,
        "json_compliance_rate": None,
        "http_attempts": 0,
        "latency_ms": {"p50": None, "p95": None},
        "usage": None,
        "usage_complete": True,
        "estimated_cost_cny": None,
        "cost_complete": True,
        "errors": [],
        "not_verified": [],
    }


def _select_configs(config: VlmConfig, requested: list[str] | None) -> list[ProviderConfig]:
    return config.selected(requested)


def _dry_run(
    *,
    config: VlmConfig,
    images: list[Path],
    images_dir: Path,
    roi: RoiSpec | None,
    allow_full_frame: bool,
    environ: Mapping[str, str],
) -> dict[str, Any]:
    report = _new_report(dry_run=True, config=config, images_dir=images_dir)
    inspected: list[dict[str, Any]] = []
    for path in images:
        bbox = roi.for_image(path, images_dir) if roi else None
        info = _inspect_image(path, bbox)
        inspected.append(
            {
                "path": path.relative_to(images_dir).as_posix(),
                "width": info["width"],
                "height": info["height"],
                "roi": list(bbox) if bbox else None,
            }
        )
    report["images"] = inspected
    report["image_count"] = len(inspected)
    report["privacy"] = {
        "roi_configured": roi is not None,
        "allow_full_frame": allow_full_frame,
        "default_action": (
            "crop_roi"
            if roi is not None
            else ("allow_full_frame" if allow_full_frame else "refuse_full_frame")
        ),
        "note": "dry-run 不读取图像内容上传，只做尺寸/ROI 校验。",
    }

    for cfg in config.providers.values():
        entry = _provider_base_report(cfg, environ=environ)
        if not cfg.enabled:
            entry["status"] = "DISABLED"
            reason = "provider 未启用（enabled=false）"
        elif not cfg.model_id:
            entry["status"] = "MISSING_MODEL_ID"
            reason = "model_id 未配置"
        elif not cfg.has_api_key(environ):
            entry["status"] = "MISSING_API_KEY"
            reason = f"未配置 API Key（环境变量 {cfg.key_env_name}）"
        else:
            entry["status"] = "READY_NOT_CALLED"
            reason = "dry-run 不发送网络请求；真实调用结果仍为 NOT_VERIFIED"
        entry["not_verified_reason"] = reason
        entry["not_verified"] = True
        report["providers"].append(entry)
        report["not_verified"].append(_not_verified_entry(cfg, reason))

    report["usage_complete"] = False
    report["cost_complete"] = False
    return report


def _run_one_provider(
    *,
    cfg: ProviderConfig,
    images: list[Path],
    images_dir: Path,
    roi: RoiSpec | None,
    allow_full_frame: bool,
    environ: Mapping[str, str],
) -> dict[str, Any]:
    entry = _provider_base_report(cfg, environ=environ)
    latencies: list[float] = []
    usage_total: Counter[str] = Counter()
    usage_complete = True
    cost_total = 0.0
    cost_complete = cfg.input_price_per_mtok is not None and cfg.output_price_per_mtok is not None
    result_count = 0
    costed_result_count = 0

    if roi is None and not allow_full_frame:
        entry["status"] = "REFUSED_FULL_FRAME"
        reason = (
            "默认拒绝上传完整桌面图；请用 --roi 提供物品 bbox，"
            "或显式 --allow-full-frame 确认隐私风险"
        )
        entry["not_verified_reason"] = reason
        entry["errors"].append({"image": None, "error": reason, "status_code": None})
        entry["success_rate"] = None
        return entry

    try:
        provider = create_provider(cfg, environ=environ)
    except Exception as exc:
        entry["status"] = "CONFIG_ERROR"
        entry["not_verified_reason"] = f"构造 provider 失败: {exc}"
        entry["errors"].append(
            {"image": None, "error": f"构造 provider 失败: {exc}", "status_code": None}
        )
        return entry
    try:
        for path in images:
            relative = path.relative_to(images_dir).as_posix()
            bbox = roi.for_image(path, images_dir) if roi else None
            if bbox is None and not allow_full_frame:
                entry["errors"].append(
                    {
                        "image": relative,
                        "error": "该图无 ROI，默认拒绝上传完整桌面图（需 --allow-full-frame）",
                        "status_code": None,
                    }
                )
                continue
            try:
                image_bytes = _prepare_image(path, bbox)
            except Exception as exc:  # 图像损坏/ROI 越界：记录并跳过
                entry["errors"].append(
                    {"image": relative, "error": f"图像读取失败: {exc}", "status_code": None}
                )
                continue

            try:
                result: VlmResult = provider.generate(VlmRequest(image_bytes=image_bytes))
            except MissingApiKeyError as exc:
                entry["status"] = "MISSING_API_KEY"
                entry["not_verified_reason"] = str(exc)
                break
            except BudgetExceededError as exc:
                entry["status"] = "BUDGET_REJECTED"
                entry["not_verified_reason"] = "预算拒绝调用，未产生真实结果"
                entry["errors"].append(
                    {"image": relative, "error": str(exc), "status_code": None}
                )
                break
            except VlmConfigError as exc:
                entry["status"] = "CONFIG_ERROR"
                entry["not_verified_reason"] = "配置错误，未产生真实结果"
                entry["errors"].append(
                    {"image": relative, "error": str(exc), "status_code": None}
                )
                break
            except VlmError as exc:
                entry["errors"].append(
                    {"image": relative, "error": str(exc), "status_code": None}
                )
                continue

            entry["request_count"] += 1
            result_count += 1
            entry["http_attempts"] += result.attempts
            latencies.append(result.latency_ms)
            if result.ok:
                entry["success_count"] += 1
            if result.schema_valid:
                entry["schema_valid_count"] += 1
            if result.usage:
                _merge_usage(usage_total, result.usage)
            else:
                usage_complete = False
            if result.cost_cny is None:
                cost_complete = False
            else:
                cost_total += result.cost_cny
                costed_result_count += 1
            if result.error or result.validation_errors:
                entry["errors"].append(
                    {
                        "image": relative,
                        "error": result.error
                        or "; ".join(result.validation_errors[:5]),
                        "status_code": result.status_code,
                        "attempts": result.attempts,
                        "schema_valid": result.schema_valid,
                    }
                )
    finally:
        provider.close()

    if entry["status"] in {"UNKNOWN", "MISSING_API_KEY", "CONFIG_ERROR"}:
        if entry["request_count"] == 0:
            entry["status"] = "MISSING_API_KEY" if not cfg.has_api_key(environ) else "NO_REQUEST"
        elif entry["status"] == "UNKNOWN":
            entry["status"] = "COMPLETED"
    if entry["status"] == "UNKNOWN":
        entry["status"] = "COMPLETED"
    if entry["status"] == "COMPLETED" and entry["request_count"] and not entry["success_count"]:
        entry["status"] = "ALL_FAILED"
        entry["not_verified_reason"] = "所有请求均失败，未获得真实结果"

    if entry["request_count"] > result_count:
        usage_complete = False
        cost_complete = False
    if entry["request_count"] and not usage_total:
        usage_complete = False
    if result_count and costed_result_count != result_count:
        cost_complete = False

    entry["success_rate"] = _rate(entry["success_count"], entry["request_count"])
    entry["json_compliance_rate"] = _rate(
        entry["schema_valid_count"], entry["request_count"]
    )
    entry["latency_ms"] = {
        "p50": percentile(latencies, 50),
        "p95": percentile(latencies, 95),
    }
    entry["usage"] = dict(usage_total) if usage_total else None
    entry["usage_complete"] = usage_complete
    entry["estimated_cost_cny"] = (
        round(cost_total, 6) if cost_complete and entry["request_count"] else None
    )
    entry["cost_complete"] = cost_complete
    entry["_latencies"] = latencies
    return entry


def _aggregate(report: dict[str, Any]) -> None:
    providers = report["providers"]
    report["requests"] = sum(item["request_count"] for item in providers)
    report["success_count"] = sum(item["success_count"] for item in providers)
    report["schema_valid_count"] = sum(item["schema_valid_count"] for item in providers)
    report["http_attempts"] = sum(item["http_attempts"] for item in providers)
    report["success_rate"] = _rate(report["success_count"], report["requests"])
    report["json_compliance_rate"] = _rate(
        report["schema_valid_count"], report["requests"]
    )

    latencies = [
        float(value)
        for item in providers
        for value in item.pop("_latencies", [])
    ]
    report["latency_ms"] = {
        "p50": percentile(latencies, 50),
        "p95": percentile(latencies, 95),
    }

    usage: Counter[str] = Counter()
    usage_complete = report["requests"] > 0
    for item in providers:
        if item["usage"]:
            _merge_usage(usage, item["usage"])
        elif item["request_count"]:
            usage_complete = False
    report["usage"] = dict(usage) if usage else None
    report["usage_complete"] = usage_complete

    cost_complete = report["requests"] > 0
    cost_total = 0.0
    for item in providers:
        if item["request_count"] == 0:
            continue
        if item["estimated_cost_cny"] is None:
            cost_complete = False
        else:
            cost_total += item["estimated_cost_cny"]
    report["estimated_cost_cny"] = round(cost_total, 6) if cost_complete else None
    report["cost_complete"] = cost_complete

    report["errors"] = [
        {"provider": item["name"], **error}
        for item in providers
        for error in item["errors"]
    ]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_provider_args(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    names: list[str] = []
    for value in values:
        names.extend(part.strip() for part in value.split(",") if part.strip())
    return names or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m findy.vlm.benchmark",
        description="Findy VLM 统一 Benchmark（默认不上传完整桌面图）",
    )
    parser.add_argument(
        "--config",
        default=None,
        help=f"VLM 配置文件（默认 {DEFAULT_VLM_CONFIG_PATH}）",
    )
    parser.add_argument(
        "--images-dir",
        default=str(DEFAULT_IMAGES_DIR),
        help="输入图片目录（默认 data/acceptance_workbench/real_20261029_122456/images）",
    )
    parser.add_argument(
        "--provider",
        action="append",
        default=None,
        help="只测指定 provider，可重复或逗号分隔：qwen,doubao,ernie,glm",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"每个 provider 最多测试的图片数（默认 {DEFAULT_LIMIT}；0 表示全部）",
    )
    parser.add_argument("--out", default=None, help="报告 JSON 输出路径；'-' 只打印")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只校验配置与图片，不发送任何网络请求",
    )
    parser.add_argument(
        "--roi",
        default=None,
        help="ROI bbox JSON（像素坐标）；默认不上传完整桌面图",
    )
    parser.add_argument(
        "--allow-full-frame",
        action="store_true",
        help="显式确认上传完整桌面图（隐私风险自负）",
    )
    return parser


def _default_out_path() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return REPO_ROOT / "data" / "vlm_benchmark" / f"vlm_benchmark_{stamp}.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("--limit 不能为负数")

    environ = os.environ
    images_dir = Path(args.images_dir).expanduser().resolve()
    try:
        config = load_vlm_config(args.config, environ=environ)
        configs = _select_configs(config, _parse_provider_args(args.provider))
        images = discover_images(images_dir, args.limit)
        roi = load_roi_spec(args.roi) if args.roi else None
    except (FileNotFoundError, NotADirectoryError, ValueError, KeyError) as exc:
        print(f"配置/输入错误: {exc}", file=sys.stderr)
        return 2

    if not images:
        print(f"图片目录为空（无 jpg/jpeg/png/webp）: {images_dir}", file=sys.stderr)
        return 2

    if args.dry_run:
        try:
            report = _dry_run(
                config=config,
                images=images,
                images_dir=images_dir,
                roi=roi,
                allow_full_frame=args.allow_full_frame,
                environ=environ,
            )
        except Exception as exc:
            print(f"dry-run 校验失败: {exc}", file=sys.stderr)
            return 2
        report["providers"] = [
            item for item in report["providers"] if item["name"] in {c.name for c in configs}
        ]
        report["not_verified"] = [
            item for item in report["not_verified"] if item["provider"] in {c.name for c in configs}
        ]
    else:
        report = _new_report(dry_run=False, config=config, images_dir=images_dir)
        report["images"] = [
            {"path": path.relative_to(images_dir).as_posix()} for path in images
        ]
        report["image_count"] = len(images)
        report["privacy"] = {
            "roi_configured": roi is not None,
            "allow_full_frame": args.allow_full_frame,
            "default_action": (
                "crop_roi"
                if roi is not None
                else ("allow_full_frame" if args.allow_full_frame else "refuse_full_frame")
            ),
        }
        for cfg in configs:
            if not cfg.enabled:
                entry = _provider_base_report(cfg, environ=environ)
                entry["status"] = "DISABLED"
                reason = "provider 未启用（enabled=false）"
                entry["not_verified_reason"] = reason
                report["providers"].append(entry)
                report["not_verified"].append(_not_verified_entry(cfg, reason))
                continue
            if not cfg.model_id:
                entry = _provider_base_report(cfg, environ=environ)
                entry["status"] = "MISSING_MODEL_ID"
                reason = "model_id 未配置"
                entry["not_verified_reason"] = reason
                report["providers"].append(entry)
                report["not_verified"].append(_not_verified_entry(cfg, reason))
                continue
            if not cfg.has_api_key(environ):
                entry = _provider_base_report(cfg, environ=environ)
                entry["status"] = "MISSING_API_KEY"
                reason = f"未配置 API Key（环境变量 {cfg.key_env_name}）"
                entry["not_verified_reason"] = reason
                report["providers"].append(entry)
                report["not_verified"].append(_not_verified_entry(cfg, reason))
                continue

            entry = _run_one_provider(
                cfg=cfg,
                images=images,
                images_dir=images_dir,
                roi=roi,
                allow_full_frame=args.allow_full_frame,
                environ=environ,
            )
            report["providers"].append(entry)
            if entry.get("not_verified_reason"):
                report["not_verified"].append(
                    _not_verified_entry(cfg, entry["not_verified_reason"])
                )
            if entry["request_count"] == 0 and not entry.get("not_verified_reason"):
                report["not_verified"].append(
                    _not_verified_entry(cfg, "未产生任何真实请求")
                )

        _aggregate(report)

    # 安全：报告里不得出现 key。
    output = json.dumps(report, ensure_ascii=False, indent=2)
    print(output)
    if args.out != "-":
        out_path = Path(args.out).expanduser() if args.out else _default_out_path()
        if not out_path.is_absolute():
            out_path = REPO_ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output + "\n", encoding="utf-8")
        print(f"报告已写入: {out_path}", file=sys.stderr)

    not_verified = report["not_verified"]
    if not_verified:
        for item in not_verified:
            print(f"NOT_VERIFIED: {item['provider']} ({item['reason']})", file=sys.stderr)
    if report["requests"] == 0:
        print("NOT_VERIFIED: 未发生任何真实厂商 API 调用", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
