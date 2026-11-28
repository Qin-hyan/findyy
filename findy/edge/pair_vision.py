"""双图（before/after）云端识别（R3）。

为什么单独一个模块
------------------
v8 的 ``findy/refactor/vision.py::analyze_vision`` 是**单图**链路，输出
``VisionResultV2``（background + detections），并被 Observation 直接消费。
本次 R3 需要「变化前后两张图」的对照结论（same_object / position_changed /
event_hypothesis），它的 schema 与单图不同——**不改动 v8 单图链路**，
在这里新增一条并列的 pair 通路。

能力来源（已存在，只是从未接线）
--------------------------------
* ``VlmRequest.image_bytes_b``：provider 已支持第二张图并会拼两个
  ``image_url``（``findy/vlm/providers.py``）；
* ``VLM_PAIR_PROMPT``：双图专用提示词；
* ``validate_vlm_payload``：已支持 ``same_object`` / ``position_changed`` /
  ``candidate_matches`` 等字段。

本模块只负责"发请求 + 校验 + 归一化"，不写库、不建 Object；
结果由 Event Manager 落库、由 Identity 作为**弱证据**参考。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from ..config import Config
from ..vlm.providers import VLM_PAIR_PROMPT, VlmRequest
from ..vlm_ui import PROVIDER_CLASSES


def _pick_provider(cfg: Config):
    """与 v8 单图链路一致的 provider 选择逻辑（允许未配置时安全失败）。"""
    from ..vlm_ui import PROVIDER_SPECS, load_store

    data = load_store(cfg.data_dir / "vlm_providers.json")
    providers = data.get("providers") or {}
    for name in ["deepseek", *PROVIDER_SPECS]:
        if name not in PROVIDER_CLASSES:
            continue
        entry = providers.get(name) or {}
        if entry.get("enabled") and entry.get("api_key") and entry.get("model_id"):
            return name, entry
    return None


def _build_provider(name: str, entry: dict[str, Any], cfg: Config):
    from ..vlm_ui import PROVIDER_SPECS

    provider_cls = PROVIDER_CLASSES[name]
    return provider_cls(
        model_id=str(entry.get("model_id")),
        base_url=str(entry.get("base_url") or PROVIDER_SPECS[name]["base_url"]),
        api_key=str(entry.get("api_key")),
        timeout_seconds=float(entry.get("timeout_seconds") or cfg.vision.vlm_timeout_seconds),
        max_retries=0,
    )


def analyze_pair(
    before_jpeg: bytes,
    after_jpeg: bytes,
    cfg: Config,
    *,
    capture_id: int | None = None,
    event_uid: str | None = None,
    prompt: str | None = None,
    provider_override: tuple[str, dict[str, Any], Any] | None = None,
    provider_factory: Callable[[str, dict[str, Any], Config], Any] | None = None,
) -> dict[str, Any]:
    """对 before/after 两张已打码图发起一次双图识别。

    返回结构与 v8 单图链路保持"同样的诚实"：失败时绝不填默认值，
    只有 ``ok=True`` 且 ``schema_valid=True`` 才带 ``payload``。
    """
    from ..vlm.providers import validate_vlm_payload

    started = time.perf_counter()
    picked = _pick_provider(cfg)
    if provider_override is not None:
        name, entry, provider = provider_override
    elif picked is None:
        return {
            "ok": False,
            "schema_valid": False,
            "stage": "config",
            "error": "没有已启用的云端 VLM Provider；无法执行双图识别",
            "event_uid": event_uid,
            "capture_id": capture_id,
        }
    else:
        name, entry = picked
        try:
            provider = (provider_factory or _build_provider)(name, entry, cfg)
        except Exception as exc:
            return {
                "ok": False, "schema_valid": False, "stage": "provider_init",
                "provider": name, "error": f"{type(exc).__name__}: {exc}",
                "event_uid": event_uid, "capture_id": capture_id,
            }

    request = VlmRequest(
        image_bytes=before_jpeg,
        image_bytes_b=after_jpeg,
        prompt=prompt or VLM_PAIR_PROMPT,
        schema_mode="legacy",   # pair schema 用 validate_vlm_payload 校验
    )
    try:
        result = provider.generate(request)
    except Exception as exc:
        return {
            "ok": False, "schema_valid": False, "stage": "provider",
            "provider": name,
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "event_uid": event_uid, "capture_id": capture_id,
        }
    finally:
        try:
            provider.close()
        except Exception:
            pass

    latency_ms = round(float(getattr(result, "latency_ms", 0.0) or 0.0), 1)
    base = {
        "provider": name,
        "model_id": getattr(result, "model_id", None) or entry.get("model_id"),
        "latency_ms": latency_ms,
        "usage": getattr(result, "usage", {}) or {},
        "cost_cny": getattr(result, "cost_cny", None),
        "raw_text": (getattr(result, "raw_text", "") or "")[:20000],
        "event_uid": event_uid,
        "capture_id": capture_id,
        "pair": True,
    }
    if not getattr(result, "ok", False):
        return {**base, "ok": False, "schema_valid": False, "stage": "response",
                "error": getattr(result, "error", None) or "双图请求失败"}

    payload = getattr(result, "payload", None)
    errors = validate_vlm_payload(payload)
    if errors:
        return {**base, "ok": False, "schema_valid": False, "stage": "schema",
                "error": "双图响应不符合 pair schema", "validation_errors": errors[:20]}

    detections = payload.get("detections") or []
    return {
        **base,
        "ok": True,
        "schema_valid": True,
        "detections": detections,
        "candidate_matches": payload.get("candidate_matches") or [],
        "event_hypothesis": payload.get("event_hypothesis"),
        "same_object": payload.get("same_object"),
        "position_changed": payload.get("position_changed"),
        "uncertainty": payload.get("uncertainty"),
        "evidence_level": payload.get("evidence_level"),
        "error": None,
    }