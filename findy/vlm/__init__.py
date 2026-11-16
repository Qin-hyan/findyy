"""Findy 视觉大模型（VLM）Provider 适配层。

本包只负责“把一张物品局部图发给定厂商的视觉模型，并严格校验返回 JSON”，
不负责物品身份判定。身份仍由 ``findy.pipeline`` 的本地多帧/候选逻辑决定。

默认不联网：只有显式构造 provider 并调用 :meth:`VlmProvider.generate` 才会发请求。
"""

from .config import (
    DEFAULT_VLM_CONFIG_PATH,
    ProviderConfig,
    VlmConfig,
    create_provider,
    load_vlm_config,
)
from .providers import (
    SCHEMA_REQUIRED_FIELDS,
    VLM_PROMPT,
    BudgetExceededError,
    DoubaoVlm,
    ErnieVlm,
    GlmVlm,
    JsonExtractionError,
    MissingApiKeyError,
    QwenVlm,
    VlmConfigError,
    VlmError,
    VlmProvider,
    VlmRequest,
    VlmRequestError,
    VlmResponseError,
    VlmResult,
    extract_json_object,
    validate_vlm_payload,
)

__all__ = [
    "DEFAULT_VLM_CONFIG_PATH",
    "ProviderConfig",
    "VlmConfig",
    "create_provider",
    "load_vlm_config",
    "SCHEMA_REQUIRED_FIELDS",
    "VLM_PROMPT",
    "BudgetExceededError",
    "DoubaoVlm",
    "ErnieVlm",
    "GlmVlm",
    "JsonExtractionError",
    "MissingApiKeyError",
    "QwenVlm",
    "VlmConfigError",
    "VlmError",
    "VlmProvider",
    "VlmRequest",
    "VlmRequestError",
    "VlmResponseError",
    "VlmResult",
    "extract_json_object",
    "validate_vlm_payload",
]
