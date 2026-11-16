"""VLM 适配层离线测试：全部使用 httpx.MockTransport / fake provider，不联网。"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from PIL import Image

import findy.vlm.benchmark as benchmark_mod
from findy.vlm.benchmark import main as benchmark_main
from findy.vlm.config import ProviderConfig, load_vlm_config
from findy.vlm.providers import (
    BudgetExceededError,
    DoubaoVlm,
    ErnieVlm,
    GlmVlm,
    MissingApiKeyError,
    QwenVlm,
    VlmRequest,
    VlmRequestError,
    VlmResult,
    extract_json_object,
    validate_vlm_payload,
)

SECRET_KEY = "sk-test-super-secret-123456"

VALID_PAYLOAD: dict[str, Any] = {
    "detections": [
        {
            "bbox": [0.1, 0.2, 0.5, 0.6],
            "category": "杯子",
            "attributes": {"颜色": "白色", "材质": "陶瓷"},
            "description": "画面左侧的白色杯子",
        }
    ],
    "candidate_matches": [
        {"candidate_id": "obj-1", "score": 0.82, "reason": "颜色与形状接近"}
    ],
    "event_hypothesis": "杯子被放在桌面上",
    "uncertainty": "low",
    "evidence_level": "direct_visual",
}


def _image_bytes(size: tuple[int, int] = (64, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 130, 140)).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def _openai_body(
    content: str | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    if content is None:
        content = json.dumps(VALID_PAYLOAD, ensure_ascii=False)
    return {
        "id": "chatcmpl-test",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": usage or {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168},
    }


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _jpeg_response(content: str | None = None, usage: dict[str, int] | None = None) -> httpx.Response:
    return httpx.Response(200, json=_openai_body(content, usage))


PROVIDER_CASES = [
    (QwenVlm, "qwen", "https://example.test/qwen/v1"),
    (DoubaoVlm, "doubao", "https://example.test/doubao/api/v3"),
    (ErnieVlm, "ernie", "https://example.test/ernie/v2"),
    (GlmVlm, "glm", "https://example.test/glm/api/paas/v4"),
]


# ---------------------------------------------------------------------------
# 四个 provider：请求体关键字段 + 响应解析
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider_cls, name, base_url", PROVIDER_CASES)
def test_provider_request_body_and_response_parse(provider_cls, name, base_url):
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return _jpeg_response()

    client = _client(handler)
    provider = provider_cls(
        model_id="test-model",
        base_url=base_url,
        api_key="test-key",
        http_client=client,
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))

    assert captured["url"] == f"{base_url}/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer test-key"
    body = captured["body"]
    assert body["model"] == "test-model"
    assert body["stream"] is False
    assert body["messages"][0]["role"] == "user"
    parts = body["messages"][0]["content"]
    types = [part["type"] for part in parts]
    assert types in (["image_url", "text"], ["text", "image_url"])
    image_part = next(part for part in parts if part["type"] == "image_url")
    assert image_part["image_url"]["url"].startswith("data:image/jpeg;base64,")
    prompt = next(part["text"] for part in parts if part["type"] == "text")
    for field in ("detections", "candidate_matches", "event_hypothesis", "uncertainty", "evidence_level"):
        assert field in prompt
    assert "不能独立决定物品实例身份" in prompt

    assert result.provider == name
    assert result.ok is True
    assert result.schema_valid is True
    assert result.payload == VALID_PAYLOAD
    assert result.attempts == 1
    assert result.status_code == 200
    assert result.usage["prompt_tokens"] == 123
    assert result.usage["completion_tokens"] == 45
    assert result.cost_cny is None  # 未配置价格时必须为 null


def test_provider_accepts_raw_mock_transport():
    transport = httpx.MockTransport(lambda request: _jpeg_response())
    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        http_client=transport,
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert result.ok is True
    assert result.schema_valid is True


def test_ernie_legacy_result_field_is_parsed():
    content = json.dumps(VALID_PAYLOAD, ensure_ascii=False)
    client = _client(
        lambda request: httpx.Response(
            200,
            json={"result": f"```json\n{content}\n```", "usage": {"prompt_tokens": 10}},
        )
    )
    provider = ErnieVlm(
        model_id="ernie-test",
        base_url="https://example.test/ernie/v2",
        api_key="test-key",
        http_client=client,
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert result.ok is True
    assert result.schema_valid is True
    assert result.payload == VALID_PAYLOAD


# ---------------------------------------------------------------------------
# 无 key / 请求参数
# ---------------------------------------------------------------------------


def test_missing_api_key_fails_before_any_request():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _jpeg_response()

    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="",
        http_client=_client(handler),
    )
    with pytest.raises(MissingApiKeyError) as exc_info:
        provider.generate(VlmRequest(image_bytes=_image_bytes()))

    assert calls == []
    assert "未配置 API Key" in str(exc_info.value)
    assert "https://" not in str(exc_info.value)


def test_empty_image_rejected_before_network():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _jpeg_response()

    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        http_client=_client(handler),
    )
    with pytest.raises(VlmRequestError):
        provider.generate(VlmRequest(image_bytes=b""))
    assert calls == []


# ---------------------------------------------------------------------------
# JSON 提取 / schema 校验
# ---------------------------------------------------------------------------


def test_extract_json_supports_markdown_fence_and_surrounding_text():
    content = json.dumps(VALID_PAYLOAD, ensure_ascii=False)
    text = f"这是结果：\n```json\n{content}\n```\n以上。"
    assert extract_json_object(text) == VALID_PAYLOAD
    assert validate_vlm_payload(VALID_PAYLOAD) == []


@pytest.mark.parametrize(
    "mutate, expected_fragment",
    [
        (lambda payload: payload.pop("event_hypothesis"), "event_hypothesis"),
        (lambda payload: payload["detections"][0].update({"bbox": ["x1", 2, 3, 4]}), "bbox"),
        (lambda payload: payload["detections"][0].update({"attributes": []}), "attributes"),
        (lambda payload: payload["candidate_matches"][0].update({"score": 2}), "score"),
        (lambda payload: payload["candidate_matches"][0].pop("candidate_id"), "candidate_id"),
    ],
)
def test_schema_validation_rejects_bad_fields(mutate, expected_fragment):
    payload = json.loads(json.dumps(VALID_PAYLOAD, ensure_ascii=False))
    mutate(payload)
    errors = validate_vlm_payload(payload)
    assert any(expected_fragment in error for error in errors), errors


def test_schema_invalid_response_has_no_fabricated_payload():
    payload = json.loads(json.dumps(VALID_PAYLOAD, ensure_ascii=False))
    del payload["candidate_matches"]
    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        http_client=_client(
            lambda request: _jpeg_response(json.dumps(payload, ensure_ascii=False))
        ),
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert result.ok is True
    assert result.schema_valid is False
    assert result.payload is None
    assert any("candidate_matches" in error for error in result.validation_errors)


def test_unparseable_text_marks_schema_invalid_without_defaults():
    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        http_client=_client(lambda request: _jpeg_response("抱歉，我无法识别这张图片。")),
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert result.ok is True
    assert result.schema_valid is False
    assert result.payload is None
    assert result.validation_errors


# ---------------------------------------------------------------------------
# 重试 / 4xx / 超时
# ---------------------------------------------------------------------------


def test_retries_429_and_500_then_succeeds():
    statuses = iter([429, 500, 200])
    calls: list[int] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        calls.append(status)
        if status == 200:
            return _jpeg_response()
        return httpx.Response(status, json={"error": {"message": "retry me"}})

    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        max_retries=2,
        http_client=_client(handler),
        sleep_fn=sleeps.append,
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))

    assert calls == [429, 500, 200]
    assert result.ok is True
    assert result.attempts == 3
    assert sleeps == [0.5, 1.0]


def test_4xx_is_not_retried():
    calls: list[int] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        max_retries=3,
        http_client=_client(handler),
        sleep_fn=sleeps.append,
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))

    assert len(calls) == 1
    assert sleeps == []
    assert result.ok is False
    assert result.status_code == 400
    assert result.attempts == 1


def test_timeout_retries_then_fails():
    calls: list[int] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.TimeoutException("timed out")

    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        max_retries=1,
        timeout_seconds=0.01,
        http_client=_client(handler),
        sleep_fn=sleeps.append,
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))

    assert len(calls) == 2
    assert sleeps == [0.5]
    assert result.ok is False
    assert result.attempts == 2
    assert "超时" in (result.error or "")


# ---------------------------------------------------------------------------
# 预算 / 成本
# ---------------------------------------------------------------------------


def test_daily_budget_rejects_before_network():
    calls: list[httpx.Request] = []
    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        daily_budget_cny=0.01,
        http_client=_client(lambda request: calls.append(request) or _jpeg_response()),
    )
    provider.record_cost(0.01)

    with pytest.raises(BudgetExceededError) as exc_info:
        provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert calls == []
    assert exc_info.value.scope == "daily"
    assert "预算不足" in str(exc_info.value)


def test_monthly_budget_rejects_and_estimated_cost_is_considered():
    calls: list[httpx.Request] = []
    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        monthly_budget_cny=1.0,
        http_client=_client(lambda request: calls.append(request) or _jpeg_response()),
    )
    provider.record_cost(0.9)

    with pytest.raises(BudgetExceededError) as exc_info:
        provider.generate(
            VlmRequest(image_bytes=_image_bytes(), estimated_cost_cny=0.2)
        )
    assert calls == []
    assert exc_info.value.scope == "monthly"


def test_cost_callback_and_budget_after_spend():
    calls: list[httpx.Request] = []
    usage = {"prompt_tokens": 1000, "completion_tokens": 500}
    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        daily_budget_cny=0.001,
        input_price_per_mtok=1.0,
        output_price_per_mtok=2.0,
        http_client=_client(
            lambda request: calls.append(request) or _jpeg_response(usage=usage)
        ),
    )
    result = provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert result.ok is True
    assert result.cost_cny == pytest.approx(0.002)
    assert provider.spent_today_cny == pytest.approx(0.002)

    with pytest.raises(BudgetExceededError):
        provider.generate(VlmRequest(image_bytes=_image_bytes()))
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Key 不得泄露
# ---------------------------------------------------------------------------


def test_api_key_never_appears_in_error_logs_or_repr(caplog):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            401,
            json={"error": {"message": f"invalid api key: {SECRET_KEY}"}},
        )

    provider = QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key=SECRET_KEY,
        http_client=_client(handler),
    )
    with caplog.at_level(logging.DEBUG):
        result = provider.generate(VlmRequest(image_bytes=_image_bytes()))

    assert len(calls) == 1
    assert result.ok is False
    assert SECRET_KEY not in (result.error or "")
    assert SECRET_KEY not in caplog.text
    assert SECRET_KEY not in repr(provider)
    assert result.error is not None and "***" in result.error


# ---------------------------------------------------------------------------
# 配置加载 / 环境变量覆盖
# ---------------------------------------------------------------------------


def _write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "vlm.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_config_env_override_and_redaction(tmp_path):
    path = _write_config(
        tmp_path,
        """
providers:
  qwen:
    provider: qwen
    enabled: false
    base_url: "https://example.test/qwen/v1"
    model_id: "test-model"
    api_key_env: MY_QWEN_KEY
    timeout_seconds: 12
    max_retries: 1
""",
    )
    environ = {
        "MY_QWEN_KEY": "from-api-key-env",
        "FINDY_VLM_QWEN_API_KEY": "from-specific-override",
        "FINDY_VLM_ENABLED": "qwen",
    }
    config = load_vlm_config(path, environ=environ)
    provider_cfg = config.providers["qwen"]

    assert provider_cfg.enabled is True
    assert provider_cfg.timeout_seconds == 12.0
    assert provider_cfg.max_retries == 1
    assert provider_cfg.resolved_api_key(environ) == "from-specific-override"
    redacted = provider_cfg.redacted_dict(environ)
    assert redacted["api_key_configured"] is True
    assert "from-specific-override" not in json.dumps(redacted, ensure_ascii=False)


def test_config_unknown_provider_is_rejected(tmp_path):
    path = _write_config(
        tmp_path,
        """
providers:
  mystery:
    provider: mystery
    enabled: false
""",
    )
    with pytest.raises(ValueError):
        load_vlm_config(path, environ={})


# ---------------------------------------------------------------------------
# Benchmark：dry-run 与 NOT_VERIFIED
# ---------------------------------------------------------------------------


def _write_bench_config(
    tmp_path: Path,
    *,
    enabled: bool,
    model_id: str = "test-model",
    api_key_env: str = "VLM_TEST_KEY",
) -> Path:
    return _write_config(
        tmp_path,
        f"""
providers:
  qwen:
    provider: qwen
    enabled: {str(enabled).lower()}
    base_url: "https://example.test/qwen/v1"
    model_id: "{model_id}"
    api_key_env: VLM_TEST_KEY
    timeout_seconds: 5
    max_retries: 0
    input_price_per_mtok: 1.0
    output_price_per_mtok: 2.0
""",
    )


def _write_images(tmp_path: Path, count: int = 2) -> Path:
    images = tmp_path / "images"
    images.mkdir()
    for index in range(count):
        Image.new("RGB", (64, 64), (100 + index, 110, 120)).save(
            images / f"frame_{index}.jpg", format="JPEG"
        )
    return images


def _write_roi(tmp_path: Path) -> Path:
    path = tmp_path / "roi.json"
    path.write_text(json.dumps([0, 0, 32, 32]), encoding="utf-8")
    return path


def test_benchmark_dry_run_never_creates_http_client(tmp_path, monkeypatch, capsys):
    config = _write_bench_config(tmp_path, enabled=False)
    images = _write_images(tmp_path)
    out = tmp_path / "dry.json"

    def boom(*args, **kwargs):
        raise AssertionError("dry-run 不得创建 HTTP client")

    monkeypatch.setattr(benchmark_mod.httpx, "Client", boom)
    rc = benchmark_main(
        [
            "--dry-run",
            "--config",
            str(config),
            "--images-dir",
            str(images),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["dry_run"] is True
    assert report["mode"] == "dry_run"
    assert report["requests"] == 0
    assert report["image_count"] == 2
    assert report["providers"][0]["not_verified"] is True
    assert report["not_verified"]
    assert "NOT_VERIFIED" in capsys.readouterr().err


def test_benchmark_no_key_provider_is_not_verified(tmp_path, monkeypatch, capsys):
    config = _write_bench_config(tmp_path, enabled=True)
    images = _write_images(tmp_path)
    roi = _write_roi(tmp_path)
    out = tmp_path / "no_key.json"
    monkeypatch.delenv("VLM_TEST_KEY", raising=False)
    monkeypatch.delenv("FINDY_VLM_QWEN_API_KEY", raising=False)
    monkeypatch.delenv("FINDY_VLM_ENABLED", raising=False)
    monkeypatch.setattr(
        benchmark_mod.httpx,
        "Client",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不得联网")),
    )

    rc = benchmark_main(
        [
            "--provider",
            "qwen",
            "--config",
            str(config),
            "--images-dir",
            str(images),
            "--roi",
            str(roi),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["requests"] == 0
    assert report["providers"][0]["status"] == "MISSING_API_KEY"
    assert any(item["provider"] == "qwen" for item in report["not_verified"])
    assert "NOT_VERIFIED" in capsys.readouterr().err


def test_benchmark_refuses_full_frame_by_default(tmp_path, monkeypatch, capsys):
    config = _write_bench_config(tmp_path, enabled=True)
    images = _write_images(tmp_path)
    out = tmp_path / "full_frame.json"
    monkeypatch.setenv("VLM_TEST_KEY", "test-key")

    def must_not_create(*args, **kwargs):
        raise AssertionError("默认拒绝整图时不得创建 provider")

    monkeypatch.setattr(benchmark_mod, "create_provider", must_not_create)

    rc = benchmark_main(
        [
            "--provider",
            "qwen",
            "--config",
            str(config),
            "--images-dir",
            str(images),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["requests"] == 0
    assert report["providers"][0]["status"] == "REFUSED_FULL_FRAME"
    assert report["providers"][0]["errors"]
    assert "NOT_VERIFIED" in capsys.readouterr().err


class _FakeProvider:
    def __init__(self):
        self.calls = 0
        self.closed = False

    def generate(self, request: VlmRequest) -> VlmResult:
        self.calls += 1
        return VlmResult(
            provider="qwen",
            model_id="test-model",
            ok=True,
            schema_valid=True,
            payload=VALID_PAYLOAD,
            status_code=200,
            attempts=1,
            latency_ms=12.0,
            usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            cost_cny=0.001,
        )

    def close(self) -> None:
        self.closed = True


def test_benchmark_collects_stats_with_fake_provider(tmp_path, monkeypatch, capsys):
    """只测试 benchmark 的统计/报告管线，伪造的是 transport 层，不是真实结果。"""

    config = _write_bench_config(tmp_path, enabled=True)
    images = _write_images(tmp_path)
    roi = _write_roi(tmp_path)
    out = tmp_path / "stats.json"
    monkeypatch.setenv("VLM_TEST_KEY", "test-key")
    fake = _FakeProvider()
    monkeypatch.setattr(benchmark_mod, "create_provider", lambda *args, **kwargs: fake)

    rc = benchmark_main(
        [
            "--provider",
            "qwen",
            "--config",
            str(config),
            "--images-dir",
            str(images),
            "--roi",
            str(roi),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    assert fake.calls == 2
    assert fake.closed is True
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["requests"] == 2
    assert report["success_count"] == 2
    assert report["schema_valid_count"] == 2
    assert report["success_rate"] == 1.0
    assert report["json_compliance_rate"] == 1.0
    assert report["latency_ms"] == {"p50": 12.0, "p95": 12.0}
    assert report["estimated_cost_cny"] == pytest.approx(0.002)
    assert "test-key" not in json.dumps(report, ensure_ascii=False)
    capsys.readouterr()
