"""VLM 多线路选择与回落。

产品背景
--------
视觉识别是持续成本项。把"免费但可能限流"的模型（如智谱 ``glm-4.6v-flash``）
放在前面、把稳定但收费的模型放在后面，可以在不牺牲可用性的前提下省钱：
**主线路失败（429/5xx/超时）→ 自动落到下一线路**。

配置（``data/vlm_providers.json``，由设置页/API 写入）
------------------------------------------------------
每个 provider 条目除 ``enabled/api_key/model_id/base_url`` 外，支持两个可选字段：

* ``role``：``primary`` 或 ``fallback``（primary 排在前面）；
* ``priority``：整数，越小越靠前（同 role 内排序）。

未配置时保持历史行为：deepseek 优先，其余按 PROVIDER_SPECS 顺序。

安全
----
本模块只做"选择/排序/回落"，**不读日志、不打印 Key**；错误信息里也只带 provider 名。
"""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from .providers import PROVIDER_CLASSES

# 保持与历史一致的默认顺序（deepseek 在前）
DEFAULT_ORDER: tuple[str, ...] = ("deepseek",)

_RETRYABLE_ERROR_HINTS = (
    "429", "rate limit", "too many requests", "quota",
    "500", "502", "503", "504", "timeout", "timed out",
    "connection", "temporarily",
)


def load_provider_entries(cfg: Config) -> dict[str, dict[str, Any]]:
    """读取运行时 provider 配置；``cfg`` 缺少 data_dir 时返回空（便于单测注入假 provider）。"""
    from pathlib import Path

    from ..vlm_ui import load_store

    data_dir = getattr(cfg, "data_dir", None)
    if data_dir is None:
        return {}
    data = load_store(Path(str(data_dir)) / "vlm_providers.json")
    return data.get("providers") or {}


def enabled_providers(cfg: Config) -> list[tuple[str, dict[str, Any]]]:
    """按优先级返回"已启用且配置完整"的 provider 列表。"""
    from ..vlm_ui import PROVIDER_SPECS

    entries = load_provider_entries(cfg)
    default_rank = {name: i for i, name in enumerate([*DEFAULT_ORDER, *PROVIDER_SPECS])}

    ready: list[tuple[str, dict[str, Any]]] = []
    for name in PROVIDER_CLASSES:
        entry = entries.get(name) or {}
        if not (entry.get("enabled") and entry.get("api_key") and entry.get("model_id")):
            continue
        ready.append((name, entry))

    def sort_key(item: tuple[str, dict[str, Any]]):
        name, entry = item
        role = str(entry.get("role") or "").lower()
        role_rank = 0 if role == "primary" else (1 if role == "fallback" else 0)
        try:
            priority = int(entry.get("priority"))
        except (TypeError, ValueError):
            priority = 100
        return (role_rank, priority, default_rank.get(name, 99))

    return sorted(ready, key=sort_key)


def build_provider(name: str, entry: dict[str, Any], cfg: Config, factory: Callable | None = None):
    from ..vlm_ui import PROVIDER_SPECS

    if factory is not None:
        return factory(name, entry, cfg)
    provider_cls = PROVIDER_CLASSES[name]
    return provider_cls(
        model_id=str(entry.get("model_id")),
        base_url=str(entry.get("base_url") or PROVIDER_SPECS[name]["base_url"]),
        api_key=str(entry.get("api_key")),
        timeout_seconds=float(entry.get("timeout_seconds") or cfg.vision.vlm_timeout_seconds),
        max_retries=0,
    )


def is_retryable(result: dict[str, Any]) -> bool:
    """判断一次失败是否值得换线路重试（限流/服务端/网络）。"""
    if result.get("ok"):
        return False
    stage = str(result.get("stage") or "")
    if stage in {"schema", "config"}:
        # schema 不合规说明模型能力不足，换线路可能有用，但不算"重试"；
        # config 是本地配置问题，换线路也没用。
        return stage == "schema"
    text = f"{result.get('error') or ''} {result.get('status_code') or ''}".lower()
    return any(hint in text for hint in _RETRYABLE_ERROR_HINTS)


def call_with_fallback(
    cfg: Config,
    try_one: Callable[[str, dict[str, Any]], dict[str, Any]],
    *,
    providers: list[tuple[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """依次尝试各线路，返回第一个成功结果；全失败时返回最后一个失败结果（附 attempts）。"""
    chain = providers if providers is not None else enabled_providers(cfg)
    if not chain:
        return {
            "ok": False, "stage": "config",
            "error": "没有已启用的云端 VLM Provider；无法执行识别",
            "attempts": [],
        }

    attempts: list[dict[str, Any]] = []
    last: dict[str, Any] | None = None
    for index, (name, entry) in enumerate(chain):
        result = try_one(name, entry)
        attempts.append({
            "provider": name,
            "ok": bool(result.get("ok")),
            "stage": result.get("stage"),
            "error": result.get("error"),
        })
        if result.get("ok"):
            if index > 0:
                result["fallback_from"] = chain[0][0]
            result["attempts"] = attempts
            return result
        last = result
        if not is_retryable(result):
            break

    payload = dict(last or {"ok": False, "stage": "config", "error": "所有线路均失败"})
    payload["attempts"] = attempts
    return payload