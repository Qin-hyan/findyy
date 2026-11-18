"""网页“立即抓拍”触发的云端 VLM 单帧识别（手动、非自动采集）。

只调用用户已在本机配置并启用的 Provider；默认优先 DeepSeek。上传的是抓拍后
已做隐私遮罩的本地图像（不是原始未遮罩帧），不上传相册/文件。失败只返回错误，
不影响本地抓拍/身份链路。
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image

from . import vlm_ui
from .config import Config
from .db import Database
from .vlm.providers import VlmRequest


def _store_path(cfg: Config) -> Path:
    return Path(cfg.data_dir) / "vlm_providers.json"


def _pick(cfg: Config) -> tuple[str, dict[str, Any]] | None:
    data = vlm_ui.load_store(_store_path(cfg))
    providers = data.get("providers") or {}
    names = ["deepseek", *vlm_ui.PROVIDER_SPECS]
    seen: set[str] = set()
    for name in names:
        if name in seen or name not in vlm_ui.PROVIDER_CLASSES:
            continue
        seen.add(name)
        entry = providers.get(name) or {}
        if entry.get("enabled") and entry.get("api_key") and entry.get("model_id"):
            return name, entry
    return None


def _jpeg(img: Image.Image, max_edge: int = 1600) -> bytes:
    img = img.convert("RGB")
    w, h = img.size
    scale = min(1.0, max_edge / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def analyze_capture(db: Database, cfg: Config, capture_id: int) -> dict[str, Any]:
    picked = _pick(cfg)
    if picked is None:
        return {
            "ok": False,
            "stage": "config",
            "error": "没有已启用的云端 VLM Provider；请到 /vlm-config 填 Key、模型 ID 并启用",
        }
    name, entry = picked
    capture = db.get_capture(int(capture_id))
    if not capture:
        return {"ok": False, "stage": "capture", "error": "抓拍记录不存在"}
    raw_path = capture.get("file_path")
    if not raw_path:
        return {"ok": False, "stage": "capture", "error": "抓拍没有图像路径"}
    path = Path(str(raw_path))
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.exists():
        return {"ok": False, "stage": "capture", "error": f"图像不存在: {path.name}"}
    try:
        with Image.open(path) as img:
            image_bytes = _jpeg(img)
    except Exception as exc:
        return {"ok": False, "stage": "image", "error": f"读取图像失败: {exc}"}

    provider_cls = vlm_ui.PROVIDER_CLASSES[name]
    provider = provider_cls(
        model_id=str(entry.get("model_id")),
        base_url=str(entry.get("base_url") or vlm_ui.PROVIDER_SPECS[name]["base_url"]),
        api_key=str(entry.get("api_key")),
        timeout_seconds=float(entry.get("timeout_seconds") or 90),
        max_retries=0,
    )
    try:
        result = provider.generate(VlmRequest(image_bytes=image_bytes))
    finally:
        provider.close()
    payload = result.payload if result.schema_valid else None
    detections = []
    if isinstance(payload, dict) and isinstance(payload.get("detections"), list):
        for d in payload["detections"]:
            if not isinstance(d, dict):
                continue
            detections.append(
                {
                    "category": d.get("category"),
                    "bbox_norm": d.get("bbox"),
                    "attributes": d.get("attributes"),
                    "description": d.get("description"),
                }
            )
    return {
        "ok": bool(result.ok and result.schema_valid),
        "stage": "response",
        "provider": name,
        "model_id": result.model_id or entry.get("model_id"),
        "schema_valid": bool(result.schema_valid),
        "status_code": result.status_code,
        "latency_ms": round(result.latency_ms or 0.0, 1),
        "error": result.error,
        "validation_errors": result.validation_errors[:8],
        "detections": detections,
        "detections_count": len(detections),
        "raw_text": (result.raw_text or "")[:2000],
        "usage": result.usage,
        "cost_cny": result.cost_cny,
    }
