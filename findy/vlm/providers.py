"""统一 VLM Provider 适配器。

契约
----
所有适配器共享同一套 HTTP 超时/重试/预算/JSON 校验逻辑，厂商差异只允许出现在：

* :meth:`VlmProvider.build_payload` —— 请求体构造；
* :meth:`VlmProvider.extract_text` —— 从厂商响应中取出模型文本；
* 默认 base URL / 内容片段顺序。

默认不联网。``generate()`` 在前置条件不满足时（缺 key、缺 model、超预算）
会抛出明确异常；HTTP 失败/JSON 不合规则返回 ``ok=False`` 或 ``schema_valid=False``
的 :class:`VlmResult`，绝不会用默认值伪造检测结果。
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping

import httpx

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 统一 prompt / schema
# ---------------------------------------------------------------------------

SCHEMA_REQUIRED_FIELDS = (
    "detections",
    "candidate_matches",
    "event_hypothesis",
    "uncertainty",
    "evidence_level",
)

VLM_PROMPT = """你是 Findy 的物品观察助手。只根据当前这张图像输出一个 JSON 对象，不要输出 JSON 以外的任何文字，也不要使用 Markdown。

JSON 必须严格包含以下字段：
{
  "detections": [
    {
      "bbox": [x1, y1, x2, y2],
      "category": "中文物品类别",
      "attributes": {"颜色": "unknown", "材质": "unknown"},
      "description": "只描述画面中可见的外观"
    }
  ],
  "candidate_matches": [
    {"candidate_id": "候选物品ID", "score": 0.0, "reason": "匹配/不匹配的可见依据"}
  ],
  "event_hypothesis": "对画面中可能发生事件的简短假设；没有则写 unknown",
  "uncertainty": "low|medium|high",
  "evidence_level": "direct_visual|weak_inference|unknown"
}

规则：
1. bbox 使用相对“本次上传图像”的归一化坐标 [x1, y1, x2, y2]，范围 0 到 1；没有检测到物品时 detections 为空数组 []。
2. attributes 必须是 JSON 对象。只描述画面中可见的内容；看不清的属性写 "unknown"，不要猜测。
3. candidate_matches 只能引用调用方提供的候选；没有候选时返回空数组 []。score 为 0 到 1 的数字。
4. 你不能独立决定物品实例身份（例如“这是不是用户上周丢失的那只杯子”）。身份必须由本地 Findy 身份模块结合多帧观测、候选和用户确认来决定；你只能提供可见属性与候选匹配建议。
5. 不确定时提高 uncertainty，不要编造不存在的物品、属性或事件。
6. 不要输出解释性前后缀，不要输出 ``` 代码块。
"""

VLM_PAIR_PROMPT = """你是 Findy 的物品观察助手。现在给你同一场景的两次观察（图 A、图 B）。只输出一个 JSON 对象，不要输出 JSON 以外的任何文字，不要使用 Markdown。

JSON 必须严格包含以下字段：
{
  "detections": [],
  "candidate_matches": [],
  "event_hypothesis": "对可能发生事件的简短假设；没有则写 unknown",
  "uncertainty": "low|medium|high",
  "evidence_level": "direct_visual|weak_inference|unknown",
  "same_object": true,
  "position_changed": false
}

规则：
1. same_object：两张图里要判断的物品是否是同一件实物；无法判断时写 null，不要猜。
2. position_changed：两次观察之间该物品的位置是否发生可见变化；无法判断时写 null。
3. detections/candidate_matches/event_hypothesis/uncertainty/evidence_level 仍按统一 schema 输出；没有检测到物品时 detections 为空数组 []。
4. 你不能独立决定物品实例身份；same_object 只是可见证据建议，最终身份由本地 Findy 身份模块结合多帧、候选与用户确认决定。
5. 不确定时提高 uncertainty 并写 null，不要编造。
6. 不要输出解释性前后缀，不要输出 ``` 代码块。
"""


class VlmError(Exception):
    """VLM 适配层异常基类。异常消息中不得包含 API Key。"""


class VlmConfigError(VlmError):
    """配置缺失或非法（base_url/model_id 等）。"""


class MissingApiKeyError(VlmError):
    """未配置 API Key；调用方不得把这种情况当作成功。"""


class VlmRequestError(VlmError):
    """请求参数非法（空图片、未知 MIME 等）。"""


class VlmResponseError(VlmError):
    """HTTP 200 但响应结构无法解析。"""


class JsonExtractionError(VlmError):
    """无法从模型文本中提取 JSON 对象。"""


class BudgetExceededError(VlmError):
    """预算不足，拒绝发起调用。"""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        scope: str,
        limit_cny: float,
        spent_cny: float,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.scope = scope
        self.limit_cny = limit_cny
        self.spent_cny = spent_cny


# ---------------------------------------------------------------------------
# 请求 / 结果
# ---------------------------------------------------------------------------


@dataclass
class VlmRequest:
    """一次 VLM 调用请求。

    ``image_bytes`` 应该是已经裁剪/脱敏后的物品 ROI；调用方不应默认上传整张桌面图。
    ``estimated_cost_cny`` 可选，用于在调用前做更严格的预算预检。
    """

    image_bytes: bytes
    image_mime: str = "image/jpeg"
    image_bytes_b: bytes | None = None
    image_mime_b: str = "image/jpeg"
    prompt: str = VLM_PROMPT
    estimated_cost_cny: float | None = None
    max_tokens: int = 4096
    # v8 的 VisionResult 由 findy.refactor.models 校验；legacy 模式保留旧 schema 校验。
    schema_mode: str = "legacy"


@dataclass
class VlmResult:
    """一次 VLM 调用的结果。

    ``ok`` 表示 HTTP/请求层是否成功；``schema_valid`` 单独表示返回内容是否
    通过统一 schema 校验。``payload`` 仅在 schema 合法时非空；失败时绝不填默认值。
    """

    provider: str
    model_id: str
    ok: bool
    schema_valid: bool = False
    payload: dict[str, Any] | None = None
    raw_text: str = ""
    validation_errors: list[str] = field(default_factory=list)
    error: str | None = None
    status_code: int | None = None
    attempts: int = 0
    latency_ms: float = 0.0
    usage: dict[str, int] = field(default_factory=dict)
    cost_cny: float | None = None
    budget_rejected: bool = False
    not_verified: bool = False


# ---------------------------------------------------------------------------
# JSON 提取 / schema 校验
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)


def extract_json_object(text: str) -> dict[str, Any]:
    """从模型文本中提取 JSON 对象。

    支持裸 JSON、`````json`` 代码块（语言标记可省略）、以及 JSON 前后有
    少量说明文字的情况。只接受 JSON object（dict），数组/标量一律拒绝。
    """

    if not isinstance(text, str) or not text.strip():
        raise JsonExtractionError("模型响应为空，无法提取 JSON")

    candidates: list[str] = []
    candidates.extend(match.group(1).strip() for match in _FENCE_RE.finditer(text))
    candidates.append(text.strip())

    # 兜底：截取第一个 { 到最后一个 }，兼容前后有说明文字的裸 JSON。
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last > first:
        candidates.append(text[first : last + 1].strip())

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed

    raise JsonExtractionError("无法从模型响应中提取 JSON 对象")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_vlm_payload(payload: Any) -> list[str]:
    """校验统一 schema，返回错误列表（空列表表示合法）。

    只做结构与类型校验，不替模型补值。``bbox`` 的坐标范围/坐标系属于契约，
    这里不强行改写或裁剪。
    """

    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["根节点必须是 JSON object"]

    for key in SCHEMA_REQUIRED_FIELDS:
        if key not in payload:
            errors.append(f"缺少必填字段: {key}")

    detections = payload.get("detections")
    if not isinstance(detections, list):
        errors.append("detections 必须是数组")
    else:
        for index, item in enumerate(detections):
            prefix = f"detections[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} 必须是对象")
                continue
            for key in ("bbox", "category", "attributes", "description"):
                if key not in item:
                    errors.append(f"{prefix} 缺少字段: {key}")
            bbox = item.get("bbox")
            if not (
                isinstance(bbox, list)
                and len(bbox) == 4
                and all(_is_number(value) for value in bbox)
            ):
                errors.append(f"{prefix}.bbox 必须是 4 个数字组成的数组")
            if "category" in item and not _is_non_empty_str(item.get("category")):
                errors.append(f"{prefix}.category 必须是非空字符串")
            if "attributes" in item and not isinstance(item.get("attributes"), dict):
                errors.append(f"{prefix}.attributes 必须是对象")
            if "description" in item and not isinstance(item.get("description"), str):
                errors.append(f"{prefix}.description 必须是字符串")

    matches = payload.get("candidate_matches")
    if not isinstance(matches, list):
        errors.append("candidate_matches 必须是数组")
    else:
        for index, item in enumerate(matches):
            prefix = f"candidate_matches[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} 必须是对象")
                continue
            if not _is_non_empty_str(item.get("candidate_id")):
                errors.append(f"{prefix}.candidate_id 必须是非空字符串")
            if "score" not in item or not _is_number(item.get("score")):
                errors.append(f"{prefix}.score 必须是数字")
            elif not 0.0 <= float(item["score"]) <= 1.0:
                errors.append(f"{prefix}.score 必须在 0 到 1 之间")
            if "reason" in item and not isinstance(item.get("reason"), str):
                errors.append(f"{prefix}.reason 必须是字符串")

    if not isinstance(payload.get("event_hypothesis"), str):
        errors.append("event_hypothesis 必须是字符串")

    for key in ("same_object", "position_changed"):
        if key in payload and payload.get(key) is not None and not isinstance(payload.get(key), bool):
            errors.append(f"{key} 必须是 true/false 或 null")
    uncertainty = payload.get("uncertainty")
    if not (
        isinstance(uncertainty, str)
        or (_is_number(uncertainty) and 0.0 <= float(uncertainty) <= 1.0)
    ):
        errors.append("uncertainty 必须是字符串或 0-1 数字")
    if not isinstance(payload.get("evidence_level"), str):
        errors.append("evidence_level 必须是字符串")

    return errors


def _content_to_text(content: Any) -> str:
    """把 OpenAI 风格的 message.content（字符串或多模态片段数组）转成文本。"""

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    chunks.append(text)
        return "".join(chunks)
    return ""


def _normalize_usage(raw: Any) -> dict[str, int]:
    """把不同厂商的 usage 归一化为 ``prompt_tokens`` / ``completion_tokens``。"""

    if not isinstance(raw, dict):
        return {}
    prompt = raw.get("prompt_tokens", raw.get("input_tokens"))
    completion = raw.get("completion_tokens", raw.get("output_tokens"))
    total = raw.get("total_tokens")
    out: dict[str, int] = {}
    if isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0:
        out["prompt_tokens"] = prompt
    if isinstance(completion, int) and not isinstance(completion, bool) and completion >= 0:
        out["completion_tokens"] = completion
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        out["total_tokens"] = total
    elif "prompt_tokens" in out and "completion_tokens" in out:
        out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    return out


def make_cost_fn(
    input_price_per_mtok: float | None,
    output_price_per_mtok: float | None,
) -> Callable[[dict[str, int]], float | None] | None:
    """按“元 / 百万 token”生成成本回调；任一价格缺失则返回 None。"""

    if input_price_per_mtok is None or output_price_per_mtok is None:
        return None

    def _cost(usage: dict[str, int]) -> float | None:
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if prompt is None or completion is None:
            return None
        return (
            prompt * float(input_price_per_mtok) + completion * float(output_price_per_mtok)
        ) / 1_000_000.0

    return _cost


# ---------------------------------------------------------------------------
# Provider 基类
# ---------------------------------------------------------------------------

_COST = Callable[[dict[str, int]], float | None]
_SLEEP = Callable[[float], None]


class VlmProvider:
    """统一 VLM 适配器基类（不直接实例化，使用下面的具体厂商类）。"""

    provider_name = "base"
    default_base_url = ""

    def __init__(
        self,
        *,
        model_id: str,
        base_url: str | None = None,
        api_key: str | None = None,
        api_key_env: str | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        daily_budget_cny: float | None = None,
        monthly_budget_cny: float | None = None,
        input_price_per_mtok: float | None = None,
        output_price_per_mtok: float | None = None,
        http_client: Any | None = None,
        cost_fn: _COST | None = None,
        sleep_fn: _SLEEP | None = None,
        clock: Callable[[], datetime] | None = None,
        name: str | None = None,
    ) -> None:
        self.name = name or self.provider_name
        self.model_id = (model_id or "").strip()
        self.base_url = (base_url if base_url is not None else self.default_base_url).strip()
        self.api_key_env = api_key_env
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = int(max_retries)
        self.daily_budget_cny = daily_budget_cny
        self.monthly_budget_cny = monthly_budget_cny
        self.input_price_per_mtok = input_price_per_mtok
        self.output_price_per_mtok = output_price_per_mtok

        if self.timeout_seconds <= 0:
            raise VlmConfigError(f"{self.name}: timeout_seconds 必须大于 0")
        if self.max_retries < 0:
            raise VlmConfigError(f"{self.name}: max_retries 不能为负数")
        for label, value in (
            ("daily_budget_cny", daily_budget_cny),
            ("monthly_budget_cny", monthly_budget_cny),
            ("input_price_per_mtok", input_price_per_mtok),
            ("output_price_per_mtok", output_price_per_mtok),
        ):
            if value is not None and (not _is_number(value) or value < 0):
                raise VlmConfigError(f"{self.name}: {label} 必须是非负数字或 null")

        self._api_key = (api_key or "").strip()
        if http_client is None:
            self._client = httpx.Client(timeout=self.timeout_seconds)
            self._owns_client = True
        elif hasattr(http_client, "post"):
            # httpx.Client（或 API 兼容的 fake client），生命周期由调用方管理。
            self._client = http_client
            self._owns_client = False
        elif hasattr(http_client, "handle_request"):
            # 直接传 httpx.MockTransport / 自定义 transport 时，包一层 Client。
            self._client = httpx.Client(
                transport=http_client, timeout=self.timeout_seconds
            )
            self._owns_client = True
        else:
            raise VlmConfigError(
                "http_client 必须是 httpx.Client、httpx transport 或带 post() 的 fake client"
            )
        self._cost_fn = cost_fn or make_cost_fn(
            input_price_per_mtok, output_price_per_mtok
        )
        self._sleep = sleep_fn or time.sleep
        self._clock = clock or datetime.now

        self._spent_day = 0.0
        self._spent_month = 0.0
        self._day_key = ""
        self._month_key = ""
        self._rollover_budget()

    # -- 生命周期 ---------------------------------------------------------
    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "VlmProvider":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __repr__(self) -> str:
        return (
            f"<{type(self).__name__} name={self.name!r} model_id={self.model_id!r} "
            f"base_url={self.base_url!r} has_api_key={self.has_api_key}>"
        )

    @property
    def has_api_key(self) -> bool:
        return bool(self._api_key)

    # -- 预算 -------------------------------------------------------------
    def _rollover_budget(self) -> None:
        now = self._clock()
        day_key = now.date().isoformat()
        month_key = now.strftime("%Y-%m")
        if day_key != self._day_key:
            self._day_key = day_key
            self._spent_day = 0.0
        if month_key != self._month_key:
            self._month_key = month_key
            self._spent_month = 0.0

    @property
    def spent_today_cny(self) -> float:
        self._rollover_budget()
        return self._spent_day

    @property
    def spent_month_cny(self) -> float:
        self._rollover_budget()
        return self._spent_month

    def record_cost(self, cost_cny: float | None) -> None:
        """登记已发生成本（由 generate 自动调用；测试/外部账本也可用）。"""

        if cost_cny is None:
            return
        if not _is_number(cost_cny) or cost_cny < 0:
            raise ValueError("cost_cny 必须是非负数字")
        self._rollover_budget()
        self._spent_day += float(cost_cny)
        self._spent_month += float(cost_cny)

    def _check_budget(self, estimated_cost_cny: float | None) -> None:
        self._rollover_budget()
        estimate = 0.0
        if estimated_cost_cny is not None:
            if not _is_number(estimated_cost_cny) or estimated_cost_cny < 0:
                raise VlmRequestError("estimated_cost_cny 必须是非负数字")
            estimate = float(estimated_cost_cny)
        if self.daily_budget_cny is not None:
            limit = float(self.daily_budget_cny)
            if self._spent_day + estimate >= limit:
                raise BudgetExceededError(
                    f"{self.name}: 今日预算不足，拒绝调用"
                    f"（限额 {limit:.4f} 元，已用 {self._spent_day:.4f} 元，"
                    f"预估本次 {estimate:.4f} 元）",
                    provider=self.name,
                    scope="daily",
                    limit_cny=limit,
                    spent_cny=self._spent_day,
                )
        if self.monthly_budget_cny is not None:
            limit = float(self.monthly_budget_cny)
            if self._spent_month + estimate >= limit:
                raise BudgetExceededError(
                    f"{self.name}: 本月预算不足，拒绝调用"
                    f"（限额 {limit:.4f} 元，已用 {self._spent_month:.4f} 元，"
                    f"预估本次 {estimate:.4f} 元）",
                    provider=self.name,
                    scope="monthly",
                    limit_cny=limit,
                    spent_cny=self._spent_month,
                )

    # -- 请求构造 ---------------------------------------------------------
    @property
    def endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def content_order(self) -> tuple[str, str]:
        """内容片段顺序，厂商差异之一；语义上等价。"""

        return ("text", "image")

    def build_payload(self, request: VlmRequest) -> dict[str, Any]:
        """构造 OpenAI 兼容 ``/chat/completions`` 请求体。"""

        image_b64 = base64.b64encode(request.image_bytes).decode("ascii")
        image_part = {
            "type": "image_url",
            "image_url": {"url": f"data:{request.image_mime};base64,{image_b64}"},
        }
        text_part = {"type": "text", "text": request.prompt}
        parts = [image_part if kind == "image" else text_part for kind in self.content_order()]
        if request.image_bytes_b is not None:
            second_b64 = base64.b64encode(request.image_bytes_b).decode("ascii")
            second_part = {
                "type": "image_url",
                "image_url": {"url": f"data:{request.image_mime_b};base64,{second_b64}"},
            }
            # 多图 pair 任务：无论厂商内容顺序如何，文本与两张图都必须在同一 user message 内
            parts = [text_part, image_part, second_part]
        return {
            "model": self.model_id,
            "messages": [{"role": "user", "content": parts}],
            "temperature": 0.0,
            "stream": False,
            # A desk image can otherwise produce a very long detections array and
            # the provider default truncates the JSON mid-string (schema_invalid).
            "max_tokens": int(request.max_tokens),
        }

    # -- 响应解析 ---------------------------------------------------------
    def extract_text(self, payload: Mapping[str, Any]) -> str:
        """从响应 JSON 中取出模型输出文本；取不到则抛 VlmResponseError。"""

        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0]
            if isinstance(first, dict):
                message = first.get("message")
                if isinstance(message, dict):
                    text = _content_to_text(message.get("content"))
                    if text.strip():
                        return text
        raise VlmResponseError("响应缺少 choices[0].message.content")

    def _response_error(self, payload: Mapping[str, Any]) -> str | None:
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or "厂商返回 error"
            return self._redact(str(message))
        if isinstance(error, str) and error.strip():
            return self._redact(error)
        if "choices" not in payload and isinstance(payload.get("message"), str):
            return self._redact(str(payload.get("message")))
        return None

    # -- 主流程 -----------------------------------------------------------
    def generate(self, request: VlmRequest) -> VlmResult:
        """发送一次请求（含重试/预算/校验）。

        前置条件失败抛异常；网络/HTTP/schema 失败返回结果对象。
        """

        self._ensure_ready()
        self._validate_request(request)
        self._check_budget(request.estimated_cost_cny)

        payload = self.build_payload(request)
        started = time.perf_counter()
        attempts = 0
        response: httpx.Response | None = None

        for attempt in range(1, self.max_retries + 2):
            attempts = attempt
            try:
                response = self._client.post(
                    self.endpoint,
                    headers=self._headers(),
                    json=payload,
                    timeout=self.timeout_seconds,
                )
            except httpx.TimeoutException:
                if attempt <= self.max_retries:
                    self._backoff(attempt, "timeout")
                    continue
                return self._failure(
                    started,
                    attempts,
                    error=f"请求超时（timeout={self.timeout_seconds}s，已尝试 {attempt} 次）",
                )
            except httpx.HTTPError as exc:
                if attempt <= self.max_retries:
                    self._backoff(attempt, f"transport:{type(exc).__name__}")
                    continue
                return self._failure(
                    started,
                    attempts,
                    error=f"网络错误: {type(exc).__name__}: {self._redact(str(exc))}",
                )

            status = response.status_code
            if status == 429 or 500 <= status <= 599:
                if attempt <= self.max_retries:
                    self._backoff(attempt, f"status:{status}")
                    continue
                return self._failure(
                    started,
                    attempts,
                    status_code=status,
                    error=(
                        f"HTTP {status}（已重试 {self.max_retries} 次）: "
                        f"{self._redact(self._short_body(response))}"
                    ),
                )
            if 400 <= status <= 499:
                return self._failure(
                    started,
                    attempts,
                    status_code=status,
                    error=(
                        f"HTTP {status}（4xx 不重试）: "
                        f"{self._redact(self._short_body(response))}"
                    ),
                )
            if status >= 300:
                return self._failure(
                    started,
                    attempts,
                    status_code=status,
                    error=f"HTTP {status}: {self._redact(self._short_body(response))}",
                )
            break
        else:  # pragma: no cover - 循环必然 break 或 return
            return self._failure(started, attempts, error="未获得有效响应")

        assert response is not None
        latency_ms = (time.perf_counter() - started) * 1000.0

        try:
            raw_payload = response.json()
        except (ValueError, json.JSONDecodeError):
            return self._failure(
                started,
                attempts,
                status_code=response.status_code,
                error="HTTP 200 但响应不是合法 JSON",
            )
        if not isinstance(raw_payload, dict):
            return self._failure(
                started,
                attempts,
                status_code=response.status_code,
                error="HTTP 200 但响应根节点不是 JSON object",
            )

        response_error = self._response_error(raw_payload)
        if response_error:
            return self._failure(
                started,
                attempts,
                status_code=response.status_code,
                error=response_error,
            )

        usage = _normalize_usage(raw_payload.get("usage"))
        cost = self._compute_cost(usage)
        self.record_cost(cost)
        try:
            text = self.extract_text(raw_payload)
        except VlmResponseError as exc:
            return self._failure(
                started,
                attempts,
                status_code=response.status_code,
                error=str(exc),
                usage=usage,
            )

        try:
            parsed = extract_json_object(text)
        except JsonExtractionError as exc:
            return VlmResult(
                provider=self.name,
                model_id=self.model_id,
                ok=True,
                schema_valid=False,
                payload=None,
                raw_text=text,
                validation_errors=[str(exc)],
                status_code=response.status_code,
                attempts=attempts,
                latency_ms=latency_ms,
                usage=usage,
                cost_cny=cost,
            )

        if request.schema_mode == "raw":
            validation_errors: list[str] = []
        else:
            validation_errors = validate_vlm_payload(parsed)
        return VlmResult(
            provider=self.name,
            model_id=self.model_id,
            ok=True,
            schema_valid=not validation_errors,
            payload=parsed if not validation_errors else None,
            raw_text=text,
            validation_errors=validation_errors,
            status_code=response.status_code,
            attempts=attempts,
            latency_ms=latency_ms,
            usage=usage,
            cost_cny=cost,
        )

    # -- 内部工具 ---------------------------------------------------------
    def _ensure_ready(self) -> None:
        if not self._api_key:
            env_hint = self.api_key_env or f"FINDY_VLM_{self.name.upper()}_API_KEY"
            raise MissingApiKeyError(
                f"{self.name}: 未配置 API Key（请设置环境变量 {env_hint}）；拒绝调用"
            )
        if not self.model_id:
            raise VlmConfigError(f"{self.name}: model_id 未配置")
        if not self.base_url:
            raise VlmConfigError(f"{self.name}: base_url 未配置")

    @staticmethod
    def _validate_request(request: VlmRequest) -> None:
        if not isinstance(request, VlmRequest):
            raise VlmRequestError("request 必须是 VlmRequest")
        if not isinstance(request.image_bytes, (bytes, bytearray)) or not request.image_bytes:
            raise VlmRequestError("image_bytes 不能为空")
        if not isinstance(request.image_mime, str) or not request.image_mime.startswith("image/"):
            raise VlmRequestError("image_mime 必须形如 image/jpeg")
        if request.image_bytes_b is not None:
            if not isinstance(request.image_bytes_b, (bytes, bytearray)) or not request.image_bytes_b:
                raise VlmRequestError("image_bytes_b 必须是非空 bytes（或省略）")
            if not isinstance(request.image_mime_b, str) or not request.image_mime_b.startswith("image/"):
                raise VlmRequestError("image_mime_b 必须形如 image/jpeg")
        if not isinstance(request.prompt, str) or not request.prompt.strip():
            raise VlmRequestError("prompt 不能为空")
        if request.schema_mode not in {"legacy", "raw"}:
            raise VlmRequestError("schema_mode 只支持 legacy/raw")

    def _backoff(self, attempt: int, reason: str) -> None:
        delay = min(0.5 * (2 ** (attempt - 1)), 8.0)
        logger.warning(
            "%s: 第 %s 次请求失败（%s），%.2fs 后重试", self.name, attempt, reason, delay
        )
        self._sleep(delay)

    def _compute_cost(self, usage: dict[str, int]) -> float | None:
        if self._cost_fn is None:
            return None
        try:
            cost = self._cost_fn(usage)
        except Exception:  # 成本回调失败不能掩盖真实请求结果
            logger.warning("%s: 成本回调执行失败，cost_cny 记为 null", self.name)
            return None
        if cost is None:
            return None
        if not _is_number(cost) or cost < 0:
            logger.warning("%s: 成本回调返回非法值，cost_cny 记为 null", self.name)
            return None
        return float(cost)

    def _failure(
        self,
        started: float,
        attempts: int,
        *,
        error: str,
        status_code: int | None = None,
        latency_ms: float | None = None,
        usage: dict[str, int] | None = None,
    ) -> VlmResult:
        return VlmResult(
            provider=self.name,
            model_id=self.model_id,
            ok=False,
            error=self._redact(error),
            status_code=status_code,
            attempts=attempts,
            latency_ms=(
                latency_ms if latency_ms is not None else (time.perf_counter() - started) * 1000.0
            ),
            usage=usage or {},
        )

    def _short_body(self, response: httpx.Response) -> str:
        try:
            text = response.text
        except Exception:  # pragma: no cover - 防御异常响应对象
            return "<无法读取响应体>"
        return text[:500]

    def _redact(self, text: str) -> str:
        """从错误/日志文本中移除 API Key。"""

        cleaned = str(text)
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, "***")
        return re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***", cleaned)


# ---------------------------------------------------------------------------
# 具体厂商适配器
# ---------------------------------------------------------------------------


class OpenAICompatibleVlm(VlmProvider):
    """OpenAI 兼容 ``/chat/completions`` 适配器（共享 HTTP/重试/预算逻辑）。"""


class QwenVlm(OpenAICompatibleVlm):
    """阿里云百炼 DashScope OpenAI 兼容模式。"""

    provider_name = "qwen"
    default_base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def content_order(self) -> tuple[str, str]:
        return ("image", "text")


class DoubaoVlm(OpenAICompatibleVlm):
    """火山方舟 Ark OpenAI 兼容 ``/api/v3``。"""

    provider_name = "doubao"
    default_base_url = "https://ark.cn-beijing.volces.com/api/v3"

    def content_order(self) -> tuple[str, str]:
        return ("text", "image")


class ErnieVlm(OpenAICompatibleVlm):
    """百度千帆 v2 OpenAI 兼容接口；同时兼容旧版 ``result`` 文本字段。"""

    provider_name = "ernie"
    default_base_url = "https://qianfan.baidubce.com/v2"

    def content_order(self) -> tuple[str, str]:
        return ("text", "image")

    def extract_text(self, payload: Mapping[str, Any]) -> str:
        try:
            return super().extract_text(payload)
        except VlmResponseError:
            # 旧版千帆 RPC（aip.baidubce.com/.../wenxinworkshop/chat）返回 result 字符串。
            result = payload.get("result")
            if isinstance(result, str) and result.strip():
                return result
            raise


class GlmVlm(OpenAICompatibleVlm):
    """智谱 BigModel OpenAI 兼容 ``/api/paas/v4``。"""

    provider_name = "glm"
    default_base_url = "https://open.bigmodel.cn/api/paas/v4"

    def content_order(self) -> tuple[str, str]:
        return ("image", "text")


class DeepSeekVlm(OpenAICompatibleVlm):
    """DeepSeek OpenAI 兼容 ``/chat/completions``；视觉模型 ID 当前为 deepseek-flash。"""

    provider_name = "deepseek"
    default_base_url = "https://api.deepseek.com"

    def content_order(self) -> tuple[str, str]:
        return ("text", "image")

    def build_payload(self, request: VlmRequest) -> dict[str, Any]:
        """关闭 DeepSeek 的思考过程：视觉盘点需要低延迟，避免 60s+ 推理。"""
        payload = super().build_payload(request)
        payload["thinking"] = {"type": "disabled"}
        return payload


PROVIDER_CLASSES: dict[str, type[VlmProvider]] = {
    "qwen": QwenVlm,
    "doubao": DoubaoVlm,
    "ernie": ErnieVlm,
    "glm": GlmVlm,
    "deepseek": DeepSeekVlm,
}
