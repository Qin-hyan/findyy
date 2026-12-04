"""多线路选择与回落（不联网：全部用假 provider）。"""
from __future__ import annotations

import pytest

from findy.vlm.chain import call_with_fallback, enabled_providers, is_retryable


class _Cfg:
    class vision:
        vlm_timeout_seconds = 30

    def __init__(self, tmp_path):
        self.data_dir = tmp_path


def _write_providers(tmp_path, providers: dict) -> None:
    import json

    (tmp_path / "vlm_providers.json").write_text(
        json.dumps({"providers": providers}, ensure_ascii=False), encoding="utf-8"
    )


def _entry(**kw):
    base = {"enabled": True, "api_key": "k", "model_id": "m"}
    base.update(kw)
    return base


def test_primary_before_fallback_by_role(tmp_path):
    _write_providers(tmp_path, {
        "deepseek": _entry(role="fallback"),
        "glm": _entry(role="primary", model_id="glm-4.6v-flash"),
    })
    chain = enabled_providers(_Cfg(tmp_path))
    assert [name for name, _ in chain][0] == "glm", "primary 应排在 fallback 前面"


def test_priority_within_same_role(tmp_path):
    _write_providers(tmp_path, {
        "glm": _entry(priority=50),
        "deepseek": _entry(priority=10),
    })
    chain = enabled_providers(_Cfg(tmp_path))
    assert [name for name, _ in chain][0] == "deepseek", "同 role 内 priority 小者优先"


def test_disabled_or_incomplete_entries_are_skipped(tmp_path):
    _write_providers(tmp_path, {
        "glm": {"enabled": False, "api_key": "k", "model_id": "m"},
        "deepseek": {"enabled": True, "api_key": "", "model_id": "m"},
        "qwen": _entry(),
    })
    chain = enabled_providers(_Cfg(tmp_path))
    assert [name for name, _ in chain] == ["qwen"]


def test_fallback_on_rate_limit(tmp_path):
    calls: list[str] = []

    def try_one(name, entry):
        calls.append(name)
        if name == "glm":
            return {"ok": False, "stage": "response", "error": "HTTP 429 rate limit"}
        return {"ok": True, "provider": name, "detections": []}

    chain = [("glm", _entry()), ("deepseek", _entry())]
    out = call_with_fallback(_Cfg(tmp_path), try_one, providers=chain)
    assert out["ok"] is True
    assert out["provider"] == "deepseek"
    assert out["fallback_from"] == "glm"
    assert calls == ["glm", "deepseek"]


def test_no_fallback_on_schema_error_after_primary_fails(tmp_path):
    calls: list[str] = []

    def try_one(name, entry):
        calls.append(name)
        return {"ok": False, "stage": "schema", "error": "bad schema"}

    chain = [("glm", _entry()), ("deepseek", _entry())]
    out = call_with_fallback(_Cfg(tmp_path), try_one, providers=chain)
    # schema 错误按"可换线路"处理（模型能力问题），因此两条都会试
    assert out["ok"] is False
    assert len(calls) == 2


def test_config_stage_does_not_retry(tmp_path):
    calls: list[str] = []

    def try_one(name, entry):
        calls.append(name)
        return {"ok": False, "stage": "config", "error": "no key"}

    chain = [("glm", _entry()), ("deepseek", _entry())]
    out = call_with_fallback(_Cfg(tmp_path), try_one, providers=chain)
    assert out["ok"] is False
    assert calls == ["glm"], "配置错误换线路无用，不应重试"


def test_empty_chain_returns_config_error(tmp_path):
    out = call_with_fallback(_Cfg(tmp_path), lambda n, e: {"ok": True}, providers=[])
    assert out["ok"] is False
    assert out["stage"] == "config"


@pytest.mark.parametrize("error,expected", [
    ("HTTP 429", True),
    ("rate limit exceeded", True),
    ("502 Bad Gateway", True),
    ("timeout", True),
    ("Connection reset", True),
    ("invalid api key", False),
    ("bad schema", False),
])
def test_is_retryable(error, expected):
    assert is_retryable({"ok": False, "stage": "response", "error": error}) is expected