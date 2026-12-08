"""VLM Provider 本地配置/连通性测试（只做本地开发 UI，不改主检测链路）。

配置写到 ``data/vlm_providers.json``（已被 .gitignore 忽略）；API Key 只在本机文件，
不提交、不在 GET 响应里返回。默认只允许本机访问（服务绑定 127.0.0.1）。
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from .vlm.providers import (
    DeepSeekVlm,
    DoubaoVlm,
    ErnieVlm,
    GlmVlm,
    QwenVlm,
    VlmRequest,
    VlmResult,
)

PROVIDER_CLASSES = {
    "qwen": QwenVlm,
    "doubao": DoubaoVlm,
    "glm": GlmVlm,
    "ernie": ErnieVlm,
    "deepseek": DeepSeekVlm,
}

PROVIDER_SPECS: dict[str, dict[str, str]] = {
    "qwen": {
        "label": "阿里云百炼 Qwen",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_hint": "控制台里的 Qwen3-VL-Plus 等完整模型 ID",
    },
    "doubao": {
        "label": "火山方舟 Doubao",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model_hint": "方舟接入点/模型 ID",
    },
    "glm": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model_hint": "GLM-4.6V / GLM-4.6V-Flash 等完整模型 ID",
    },
    "ernie": {
        "label": "百度千帆 ERNIE",
        "base_url": "https://qianfan.baidubce.com/v2",
        "model_hint": "ERNIE 视觉模型 ID",
    },
    "deepseek": {
        "label": "DeepSeek V4.1 Flash",
        "base_url": "https://api.deepseek.com",
        "model_hint": "当前视觉模型 ID 为 deepseek-flash（旧别名 deepseek-v4-flash 仍可解析）",
        "default_model_id": "deepseek-flash",
    },
}


def default_store(path: Path) -> dict[str, Any]:
    return {"providers": {}, "updated_at": None}


def load_store(path: Path) -> dict[str, Any]:
    if not path.exists():
        return default_store(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("配置不是对象")
    except (OSError, ValueError, json.JSONDecodeError):
        return default_store(path)
    data.setdefault("providers", {})
    return data


def save_store(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    try:
        path.chmod(0o600)  # 密钥文件只允许本人读写
    except OSError:
        pass


def public_provider(name: str, entry: dict[str, Any] | None) -> dict[str, Any]:
    spec = PROVIDER_SPECS[name]
    entry = entry or {}
    return {
        "name": name,
        "label": spec["label"],
        "default_base_url": spec["base_url"],
        "model_hint": spec["model_hint"],
        "base_url": entry.get("base_url") or spec["base_url"],
        "model_id": entry.get("model_id") or spec.get("default_model_id", ""),
        "enabled": bool(entry.get("enabled", False)),
        "key_set": bool(str(entry.get("api_key") or "").strip()),
        "api_style": entry.get("api_style") or "openai-compatible",
        "timeout_seconds": float(entry.get("timeout_seconds") or 45),
    }


def public_store(data: dict[str, Any]) -> dict[str, Any]:
    providers = data.get("providers") or {}
    return {
        "providers": [public_provider(name, providers.get(name)) for name in PROVIDER_SPECS],
        "updated_at": data.get("updated_at"),
        "store": "data/vlm_providers.json (local, gitignored)",
    }


def update_provider(
    data: dict[str, Any],
    name: str,
    *,
    base_url: str | None,
    model_id: str | None,
    api_key: str | None,
    enabled: bool | None,
    api_style: str | None,
    timeout_seconds: float | None,
) -> dict[str, Any]:
    if name not in PROVIDER_SPECS:
        raise KeyError(name)
    providers = data.setdefault("providers", {})
    entry = providers.get(name) or {}
    if base_url is not None:
        entry["base_url"] = base_url.strip()
    if model_id is not None:
        entry["model_id"] = model_id.strip()
    if api_key is not None and api_key.strip():
        entry["api_key"] = api_key.strip()
    if enabled is not None:
        entry["enabled"] = bool(enabled)
    if api_style is not None:
        entry["api_style"] = api_style.strip() or "openai-compatible"
    if timeout_seconds is not None:
        entry["timeout_seconds"] = max(5.0, min(float(timeout_seconds), 120.0))
    providers[name] = entry
    return entry


def _test_jpeg() -> bytes:
    img = Image.new("RGB", (96, 96), (245, 245, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((28, 26, 68, 58), outline=(40, 90, 180), width=4)
    draw.text((30, 66), "Findy VLM ping", fill=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_provider(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    if name not in PROVIDER_CLASSES:
        raise KeyError(name)
    model_id = str(entry.get("model_id") or "").strip()
    api_key = str(entry.get("api_key") or "").strip()
    if not model_id:
        return {"ok": False, "stage": "config", "error": "model_id 未填写", "latency_ms": 0}
    if not api_key:
        return {"ok": False, "stage": "config", "error": "api_key 未填写", "latency_ms": 0}
    base_url = str(entry.get("base_url") or PROVIDER_SPECS[name]["base_url"]).strip()
    timeout = float(entry.get("timeout_seconds") or 45)
    started = time.perf_counter()
    try:
        provider = PROVIDER_CLASSES[name](
            model_id=model_id,
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=timeout,
            max_retries=0,
        )
        try:
            result: VlmResult = provider.generate(VlmRequest(image_bytes=_test_jpeg()))
        finally:
            provider.close()
    except Exception as exc:  # 配置/网络/鉴权错误：如实返回，不伪造成功
        return {
            "ok": False,
            "stage": "request",
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    return {
        "ok": bool(result.ok),
        "stage": "response",
        "schema_valid": bool(result.schema_valid),
        "status_code": result.status_code,
        "latency_ms": round(result.latency_ms or (time.perf_counter() - started) * 1000, 1),
        "error": result.error,
        "validation_errors": result.validation_errors[:8],
        "raw_text": (result.raw_text or "")[:800],
        "payload": result.payload,
        "usage": result.usage,
        "cost_cny": result.cost_cny,
        "attempts": result.attempts,
    }
