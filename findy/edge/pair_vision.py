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

from ..vlm.providers import VLM_PAIR_PROMPT, VlmRequest
from ..vlm.chain import build_provider, call_with_fallback, enabled_providers

__all__ = ["analyze_pair"]


def _pick_provider(cfg: Config):
    """取首个可用线路（保留该函数名：单测用它注入假 provider）。"""
    chain = enabled_providers(cfg)
    return chain[0] if chain else None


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
    """对 before/after 两张已打码图发起一次双图识别（支持多线路回落）。

    返回结构与 v8 单图链路保持"同样的诚实"：失败时绝不填默认值，
    只有 ``ok=True`` 且 ``schema_valid=True`` 才带 ``payload``。
    线路顺序由 ``findy/vlm/chain.py`` 决定：免费模型可排在前面，失败自动落到下一线路。
    """
    from ..vlm.providers import validate_vlm_payload

    base_meta = {"event_uid": event_uid, "capture_id": capture_id, "pair": True,
                 "prompt_version": prompt or "pair-v1"}

    def _attempt(name: str, entry: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            provider = build_provider(name, entry, cfg, provider_factory)
        except Exception as exc:  # noqa: BLE001
            return {**base_meta, "ok": False, "schema_valid": False,
                    "stage": "provider_init", "provider": name,
                    "error": f"{type(exc).__name__}: {exc}"}

        request = VlmRequest(
            image_bytes=before_jpeg,
            image_bytes_b=after_jpeg,
            prompt=prompt or VLM_PAIR_PROMPT,
            schema_mode="legacy",
        )
        try:
            result = provider.generate(request)
        except Exception as exc:  # noqa: BLE001
            return {**base_meta, "ok": False, "schema_valid": False, "stage": "provider",
                    "provider": name, "error": f"{type(exc).__name__}: {exc}",
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
        finally:
            try:
                provider.close()
            except Exception:  # noqa: BLE001
                pass

        latency_ms = round(float(getattr(result, "latency_ms", 0.0) or 0.0), 1)
        base = {
            **base_meta,
            "provider": name,
            "model_id": getattr(result, "model_id", None) or entry.get("model_id"),
            "latency_ms": latency_ms,
            "usage": getattr(result, "usage", {}) or {},
            "cost_cny": getattr(result, "cost_cny", None),
            "raw_text": (getattr(result, "raw_text", "") or "")[:20000],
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

    if provider_override is not None:
        name, entry, provider = provider_override

        def _fixed(_name: str, _entry: dict[str, Any]) -> dict[str, Any]:
            started = time.perf_counter()
            request = VlmRequest(
                image_bytes=before_jpeg, image_bytes_b=after_jpeg,
                prompt=prompt or VLM_PAIR_PROMPT, schema_mode="legacy",
            )
            try:
                result = provider.generate(request)
            except Exception as exc:  # noqa: BLE001
                return {**base_meta, "ok": False, "schema_valid": False,
                        "stage": "provider", "provider": name,
                        "error": f"{type(exc).__name__}: {exc}"}
            latency_ms = round(float(getattr(result, "latency_ms", 0.0) or 0.0), 1)
            base = {**base_meta, "provider": name,
                    "model_id": getattr(result, "model_id", None) or entry.get("model_id"),
                    "latency_ms": latency_ms,
                    "usage": getattr(result, "usage", {}) or {},
                    "cost_cny": getattr(result, "cost_cny", None),
                    "raw_text": (getattr(result, "raw_text", "") or "")[:20000]}
            if not getattr(result, "ok", False):
                return {**base, "ok": False, "schema_valid": False, "stage": "response",
                        "error": getattr(result, "error", None) or "双图请求失败"}
            payload = getattr(result, "payload", None)
            errors = validate_vlm_payload(payload)
            if errors:
                return {**base, "ok": False, "schema_valid": False, "stage": "schema",
                        "error": "双图响应不符合 pair schema",
                        "validation_errors": errors[:20]}
            return {
                **base, "ok": True, "schema_valid": True,
                "detections": payload.get("detections") or [],
                "candidate_matches": payload.get("candidate_matches") or [],
                "event_hypothesis": payload.get("event_hypothesis"),
                "same_object": payload.get("same_object"),
                "position_changed": payload.get("position_changed"),
                "uncertainty": payload.get("uncertainty"),
                "evidence_level": payload.get("evidence_level"),
                "error": None,
            }

        return _fixed(name, entry)

    picked = _pick_provider(cfg)
    if picked is None:
        return {**base_meta, "ok": False, "schema_valid": False, "stage": "config",
                "error": "没有已启用的云端 VLM Provider；无法执行双图识别",
                "attempts": []}
    others = [item for item in enabled_providers(cfg) if item[0] != picked[0]]
    return call_with_fallback(cfg, _attempt, providers=[picked, *others])
