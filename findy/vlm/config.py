"""VLM 配置加载（``config/vlm.yaml``）。

安全约定
--------
* 配置文件只保存 ``api_key_env``（环境变量名），**绝不**保存或输出 API Key。
* :class:`ProviderConfig` 的 ``repr`` / :meth:`ProviderConfig.redacted_dict`
  都不包含 key 值。
* 环境变量覆盖：

  - ``FINDY_VLM_<PROVIDER>_API_KEY``：覆盖该 provider 的 key（优先级最高）；
  - ``FINDY_VLM_ENABLED``：全局开关。``true/1/on/all`` 启用全部，
    ``false/0/off/none`` 关闭全部，也可写逗号分隔的 provider 名单；
  - ``FINDY_VLM_<PROVIDER>_ENABLED``：单 provider 启停（额外便利，优先级高于全局）。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from .providers import PROVIDER_CLASSES, MissingApiKeyError, VlmProvider

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_VLM_CONFIG_PATH = REPO_ROOT / "config" / "vlm.yaml"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", "none", ""}


def _env_token(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()


def _as_bool(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _TRUE:
            return True
        if token in _FALSE:
            return False
    raise ValueError(f"无法解析布尔值: {value!r}")


def _optional_number(value: Any, field_name: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须是数字或 null") from exc
    if number < 0:
        raise ValueError(f"{field_name} 不能为负数")
    return number


@dataclass
class ProviderConfig:
    """一个 provider 的配置快照（不含 key 值）。"""

    name: str
    provider: str
    base_url: str
    model_id: str
    api_key_env: str
    timeout_seconds: float = 30.0
    max_retries: int = 2
    enabled: bool = False
    daily_budget_cny: float | None = None
    monthly_budget_cny: float | None = None
    input_price_per_mtok: float | None = None
    output_price_per_mtok: float | None = None

    @property
    def key_env_name(self) -> str:
        return self.api_key_env or f"FINDY_VLM_{_env_token(self.name)}_API_KEY"

    def resolved_api_key(self, environ: Mapping[str, str] | None = None) -> str:
        """读取 key；只返回值给构造器，不写日志、不放进 repr。"""

        env = os.environ if environ is None else environ
        specific = env.get(f"FINDY_VLM_{_env_token(self.name)}_API_KEY")
        if specific:
            return specific.strip()
        return (env.get(self.key_env_name) or "").strip()

    def has_api_key(self, environ: Mapping[str, str] | None = None) -> bool:
        return bool(self.resolved_api_key(environ))

    def redacted_dict(self, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
        """可安全写入 benchmark 报告/日志的配置快照。"""

        return {
            "name": self.name,
            "provider": self.provider,
            "enabled": self.enabled,
            "base_url": self.base_url,
            "model_id": self.model_id,
            "api_key_env": self.key_env_name,
            "api_key_configured": self.has_api_key(environ),
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
            "daily_budget_cny": self.daily_budget_cny,
            "monthly_budget_cny": self.monthly_budget_cny,
            "input_price_per_mtok": self.input_price_per_mtok,
            "output_price_per_mtok": self.output_price_per_mtok,
            "price_configured": (
                self.input_price_per_mtok is not None
                and self.output_price_per_mtok is not None
            ),
        }


@dataclass
class VlmConfig:
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    source_path: Path | None = None
    defaults: dict[str, Any] = field(default_factory=dict)

    def get(self, name: str) -> ProviderConfig:
        try:
            return self.providers[name]
        except KeyError as exc:
            raise KeyError(f"未知 VLM provider: {name}") from exc

    def enabled(self) -> list[ProviderConfig]:
        return [cfg for cfg in self.providers.values() if cfg.enabled]

    def selected(self, names: list[str] | None = None) -> list[ProviderConfig]:
        if not names:
            return list(self.providers.values())
        unknown = [name for name in names if name not in self.providers]
        if unknown:
            raise KeyError(f"未知 VLM provider: {', '.join(unknown)}")
        return [self.providers[name] for name in names]

    def redacted_dict(self, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
        return {
            "source_path": str(self.source_path) if self.source_path else None,
            "providers": [cfg.redacted_dict(environ) for cfg in self.providers.values()],
        }


def _merge_defaults(raw: Mapping[str, Any], data: Mapping[str, Any], key: str) -> Any:
    if key in data:
        return data[key]
    return raw.get(key)


def _parse_provider(
    name: str,
    data: Mapping[str, Any],
    *,
    defaults: Mapping[str, Any],
) -> ProviderConfig:
    if not isinstance(data, Mapping):
        raise ValueError(f"providers.{name} 必须是对象")

    provider = str(data.get("provider") or name).strip()
    if provider not in PROVIDER_CLASSES:
        raise ValueError(
            f"providers.{name}.provider={provider!r} 未知；"
            f"可选: {', '.join(sorted(PROVIDER_CLASSES))}"
        )
    adapter_cls = PROVIDER_CLASSES[provider]

    model_id = str(data.get("model_id") or "").strip()
    base_url = str(data.get("base_url") or adapter_cls.default_base_url).strip()
    api_key_env = str(
        data.get("api_key_env") or f"FINDY_VLM_{_env_token(name)}_API_KEY"
    ).strip()
    raw_timeout = _merge_defaults(defaults, data, "timeout_seconds")
    timeout_seconds = _optional_number(
        30.0 if raw_timeout is None else raw_timeout,
        "timeout_seconds",
    )
    if timeout_seconds is None or timeout_seconds <= 0:
        raise ValueError(f"providers.{name}.timeout_seconds 必须大于 0")
    raw_retries = _merge_defaults(defaults, data, "max_retries")
    try:
        max_retries = int(2 if raw_retries is None else raw_retries)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"providers.{name}.max_retries 必须是整数") from exc
    if max_retries < 0:
        raise ValueError(f"providers.{name}.max_retries 不能为负数")

    return ProviderConfig(
        name=name,
        provider=provider,
        base_url=base_url,
        model_id=model_id,
        api_key_env=api_key_env,
        timeout_seconds=float(timeout_seconds),
        max_retries=max_retries,
        enabled=_as_bool(data.get("enabled", False), default=False),
        daily_budget_cny=_optional_number(
            data.get("daily_budget_cny"), "daily_budget_cny"
        ),
        monthly_budget_cny=_optional_number(
            data.get("monthly_budget_cny"), "monthly_budget_cny"
        ),
        input_price_per_mtok=_optional_number(
            data.get("input_price_per_mtok"), "input_price_per_mtok"
        ),
        output_price_per_mtok=_optional_number(
            data.get("output_price_per_mtok"), "output_price_per_mtok"
        ),
    )


def _apply_env_overrides(
    providers: dict[str, ProviderConfig],
    environ: Mapping[str, str],
) -> None:
    global_switch = environ.get("FINDY_VLM_ENABLED")
    if global_switch is not None:
        token = global_switch.strip().lower()
        if token in _TRUE or token == "all":
            for cfg in providers.values():
                cfg.enabled = True
        elif token in _FALSE:
            for cfg in providers.values():
                cfg.enabled = False
        else:
            wanted = {
                item.strip().lower()
                for item in global_switch.split(",")
                if item.strip()
            }
            for name, cfg in providers.items():
                cfg.enabled = name.lower() in wanted or cfg.provider.lower() in wanted

    for name, cfg in providers.items():
        per_provider = environ.get(f"FINDY_VLM_{_env_token(name)}_ENABLED")
        if per_provider is not None:
            cfg.enabled = _as_bool(per_provider, default=cfg.enabled)


def load_vlm_config(
    path: str | os.PathLike | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> VlmConfig:
    """加载并校验 ``config/vlm.yaml``；文件不存在时明确报错。"""

    env = os.environ if environ is None else environ
    cfg_path = Path(path) if path else Path(
        env.get("FINDY_VLM_CONFIG", str(DEFAULT_VLM_CONFIG_PATH))
    )
    if not cfg_path.is_absolute():
        cfg_path = REPO_ROOT / cfg_path
    if not cfg_path.exists():
        raise FileNotFoundError(f"VLM 配置文件不存在: {cfg_path}")

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        raise ValueError("VLM 配置根节点必须是对象")

    raw_providers = raw.get("providers")
    if raw_providers is None:
        # 兼容省略 providers 层、直接把 provider 名写在顶层的写法。
        raw_providers = {
            key: value
            for key, value in raw.items()
            if key in PROVIDER_CLASSES and isinstance(value, Mapping)
        }
    if not isinstance(raw_providers, Mapping) or not raw_providers:
        raise ValueError("VLM 配置必须包含非空的 providers 映射")

    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, Mapping):
        raise ValueError("VLM 配置 defaults 必须是对象")

    providers: dict[str, ProviderConfig] = {}
    for name, data in raw_providers.items():
        key = str(name).strip()
        if not key:
            raise ValueError("provider 名称不能为空")
        providers[key] = _parse_provider(key, data, defaults=defaults)

    _apply_env_overrides(providers, env)
    return VlmConfig(providers=providers, source_path=cfg_path, defaults=dict(defaults))


def create_provider(
    config: ProviderConfig,
    *,
    http_client: Any | None = None,
    environ: Mapping[str, str] | None = None,
) -> VlmProvider:
    """按配置构造适配器。无 key 时仍可构造，但 ``generate()`` 会明确失败。"""

    adapter_cls = PROVIDER_CLASSES.get(config.provider)
    if adapter_cls is None:
        raise ValueError(f"未知 VLM provider 类型: {config.provider}")
    return adapter_cls(
        name=config.name,
        model_id=config.model_id,
        base_url=config.base_url,
        api_key=config.resolved_api_key(environ),
        api_key_env=config.key_env_name,
        timeout_seconds=config.timeout_seconds,
        max_retries=config.max_retries,
        daily_budget_cny=config.daily_budget_cny,
        monthly_budget_cny=config.monthly_budget_cny,
        input_price_per_mtok=config.input_price_per_mtok,
        output_price_per_mtok=config.output_price_per_mtok,
        http_client=http_client,
    )


__all__ = [
    "DEFAULT_VLM_CONFIG_PATH",
    "ProviderConfig",
    "VlmConfig",
    "create_provider",
    "load_vlm_config",
    "MissingApiKeyError",
]
