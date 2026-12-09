"""Cloud Vision Engine v8.

Only this module talks to the configured VLM.  It receives one already
privacy-processed, enhanced image and returns a *Vision Result*: background
understanding plus open-vocabulary observation candidates.  It never creates
an Object, a Track, or an identity relation.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .models import VISION_PROMPT_VERSION, validate_vision_payload
from ..config import Config
from ..vlm.providers import VlmRequest
from ..vlm_ui import PROVIDER_CLASSES, PROVIDER_SPECS, load_store

VISION_PROMPT = """你是 Findy 的桌面视觉观察器。只输出一个 JSON 对象，不要 Markdown，不要解释，不要思考过程。

任务顺序（必须在内部严格执行）：
1. 先理解整张图的桌面背景：主体颜色、材质、纹理、光照和视觉特征。
2. 以桌面背景为参照，找出所有与背景明显不同、可以独立识别的物体。
3. 不要只找常见类别；小物体、画面边缘物体、只露出一角的物体、被遮挡物体也要尽量保留。
4. 无法确定具体类别时，仍要保留该物体，category 写“未知物品-可见外观”，identification_status 写 "unknown" 或 "uncertain"，不要丢弃。
5. 每个物体单独输出一个 bbox；不要把一堆书/纸/盒子合并成一个，也不要对同一物体输出重复框。
6. 你只能描述“这张图里看到了什么”。不要判断两个观察是否属于现实中的同一个物品，不要输出 Object ID、Track ID 或身份结论。

7. 最多输出 15 个 detection，只选最显著、最可能被用户寻找的物品；同一物体的不同部分不要拆成多个框；不要按网格切分桌面、纸张、键盘或包装。

JSON 必须严格包含：
{
  "background": {
    "description": "桌面背景的可见描述",
    "color": "主体颜色",
    "material": "可见材质，不确定写 unknown",
    "texture": "纹理，不确定写 unknown",
    "confidence": 0.0
  },
  "detections": [
    {
      "observation_candidate_id": "d1",
      "category": "具体物品名称；不确定写 未知物品-外观描述",
      "description": "只描述可见外观，20字以内",
      "appearance_features": {
        "color": "颜色",
        "material": "材质，不确定写 unknown",
        "shape": "形状",
        "state": "状态",
        "visible_parts": "可见部分"
      },
      "bbox": [x1, y1, x2, y2],
      "confidence": 0.0,
      "identification_status": "identified|unknown|uncertain",
      "uncertainty_reason": "看不清/被遮挡/类别不确定等；没有写空字符串"
    }
  ],
  "uncertainty": "low|medium|high",
  "evidence_level": "direct_visual|weak_inference|unknown"
}

规则：
- bbox 使用相对本次上传整图的归一化坐标，范围 0–1，x2>x1，y2>y1。
- confidence 是你对该物体“确实存在且类别描述合理”的置信度，0–1，必须填写数字；不要因为类别常见就虚高。
- 不要输出预设类别表之外的限制；允许任何可见物体。
- 不要列桌面、墙面、置物架、灯、阴影等固定背景；但如果一个物体与桌面背景不同，即使你不知道它叫什么，也要保留。
- 画面中没有人/手/身体部位时不要虚构；如果出现，不要把它们当作物品，除非它们本身是被观察的目标物品。
- candidate id 从 d1 开始，只在本图内有效。
- 没有物体时 detections 为空数组。
"""


def _pick_provider(cfg: Config):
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
    provider_cls = PROVIDER_CLASSES[name]
    return provider_cls(
        model_id=str(entry.get("model_id")),
        base_url=str(entry.get("base_url") or PROVIDER_SPECS[name]["base_url"]),
        api_key=str(entry.get("api_key")),
        timeout_seconds=float(entry.get("timeout_seconds") or cfg.vision.vlm_timeout_seconds),
        max_retries=0,
    )


def analyze_vision(
    jpeg: bytes,
    cfg: Config,
    *,
    capture_id: int | None = None,
    provider_override=None,
    provider_factory: Callable[[str, dict[str, Any], Config], Any] | None = None,
) -> dict[str, Any]:
    """Return a dict with the validated Vision Result and call metadata."""

    from ..vlm.chain import build_provider, call_with_fallback, enabled_providers

    base_meta = {"prompt_version": VISION_PROMPT_VERSION, "capture_id": capture_id}
    prebuilt: dict[str, Any] = {}

    def _attempt(name: str, entry: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            provider = prebuilt.get("provider") or (provider_factory or build_provider)(
                name, entry, cfg
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "schema_valid": False, "stage": "provider_init",
                "provider": name, "model_id": entry.get("model_id"),
                "error": f"{type(exc).__name__}: {exc}", **base_meta,
            }
        try:
            result = provider.generate(
                VlmRequest(image_bytes=jpeg, prompt=VISION_PROMPT, schema_mode="raw")
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "schema_valid": False, "stage": "provider",
                "provider": name, "model_id": entry.get("model_id"),
                "error": f"{type(exc).__name__}: {exc}",
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                **base_meta,
            }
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
                    "error": getattr(result, "error", None) or "VLM 请求失败"}

        payload = getattr(result, "payload", None)
        validated, errors = validate_vision_payload(payload)
        if validated is None:
            return {**base, "ok": False, "schema_valid": False, "stage": "schema",
                    "error": "VLM 响应不符合 VisionResultV2 schema",
                    "validation_errors": errors[:20]}
        detections = [item.model_dump() for item in validated.detections]
        limit = max(1, int(getattr(cfg.vision, "vlm_max_detections", 40)))
        dropped = max(0, len(detections) - limit)
        detections = detections[:limit]
        return {
            **base,
            "ok": True,
            "schema_valid": True,
            "background": validated.background.model_dump(),
            "detections": detections,
            "uncertainty": validated.uncertainty,
            "evidence_level": validated.evidence_level,
            "dropped_by_limit": dropped,
            "error": None,
        }

    if provider_override is not None:
        name, entry, provider_obj = provider_override
        prebuilt["provider"] = provider_obj
        return _attempt(name, entry)

    picked = _pick_provider(cfg)
    if picked is None:
        return {
            "ok": False, "schema_valid": False, "stage": "config",
            "error": "没有已启用的云端 VLM Provider；请到 /vlm-config 配置并启用",
            **base_meta,
        }
    others = [item for item in enabled_providers(cfg) if item[0] != picked[0]]
    return call_with_fallback(cfg, _attempt, providers=[picked, *others])


def analyze_detail(crop_jpeg: bytes, cfg: Config, *, capture_id: int | None = None) -> dict[str, Any]:
    """对"变化区域裁剪图"单独发一次识别（detail pass）。

    与单图 `analyze_vision` 的区别：用 detail 专用提示词、返回原始文本由
    `findy.refactor.detail_pass.DetailPass` 解析（不套 VisionResultV2 schema）。
    仍然复用多线路回落，失败时不填默认值。
    """
    from ..vlm.chain import call_with_fallback, enabled_providers, is_retryable  # noqa: F401
    from ..vlm.providers import VlmRequest
    from .detail_pass import DETAIL_PROMPT

    def _attempt(name: str, entry: dict[str, Any]) -> dict[str, Any]:
        from ..vlm.chain import build_provider

        try:
            provider = build_provider(name, entry, cfg)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "stage": "provider_init", "provider": name,
                    "error": f"{type(exc).__name__}: {exc}"}
        try:
            result = provider.generate(
                VlmRequest(image_bytes=crop_jpeg, prompt=DETAIL_PROMPT, schema_mode="raw")
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "stage": "provider", "provider": name,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            try:
                provider.close()
            except Exception:  # noqa: BLE001
                pass
        if not getattr(result, "ok", False):
            return {"ok": False, "stage": "response", "provider": name,
                    "error": getattr(result, "error", None) or "detail 请求失败"}
        return {
            "ok": True,
            "provider": name,
            "model_id": getattr(result, "model_id", None) or entry.get("model_id"),
            "raw_text": (getattr(result, "raw_text", "") or "")[:20000],
            "latency_ms": getattr(result, "latency_ms", None),
            "capture_id": capture_id,
        }

    return call_with_fallback(cfg, _attempt)