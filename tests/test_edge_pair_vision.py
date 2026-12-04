"""双图识别通路单元测试（假 provider，不发真实请求、不联网、不产生费用）。"""
from __future__ import annotations

import io
import json

import pytest
from PIL import Image

from findy.edge import pair_vision


def _jpeg(color=(120, 120, 120)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class _FakeResult:
    def __init__(self, payload, *, ok=True, latency_ms=12.5):
        self.ok = ok
        self.schema_valid = True
        self.payload = payload
        self.raw_text = json.dumps(payload, ensure_ascii=False)
        self.latency_ms = latency_ms
        self.model_id = "fake-model"
        self.usage = {"prompt_tokens": 100, "completion_tokens": 20}
        self.cost_cny = 0.0002
        self.error = None
        self.status_code = 200


class _FakeProvider:
    def __init__(self, payload=None, *, ok=True):
        self.requests = []
        self.closed = False
        self._payload = payload or {
            "detections": [{"bbox": [0.1, 0.1, 0.2, 0.2], "category": "鼠标",
                            "attributes": {}, "description": "白色鼠标"}],
            "candidate_matches": [],
            "event_hypothesis": "鼠标被移动",
            "uncertainty": "low",
            "evidence_level": "direct_visual",
            "same_object": True,
            "position_changed": True,
        }
        self._ok = ok

    def generate(self, request):
        self.requests.append(request)
        return _FakeResult(self._payload, ok=self._ok)

    def close(self):
        self.closed = True


class _Cfg:
    class vision:
        vlm_timeout_seconds = 60


def test_analyze_pair_sends_two_images_and_pair_prompt(monkeypatch):
    provider = _FakeProvider()
    monkeypatch.setattr(
        pair_vision, "_pick_provider",
        lambda cfg: ("fake", {"model_id": "fake-model", "api_key": "k"}),
    )
    out = pair_vision.analyze_pair(
        _jpeg((10, 20, 30)), _jpeg((40, 50, 60)), _Cfg(),
        event_uid="evt-1",
        provider_factory=lambda name, entry, cfg: provider,
    )
    assert out["ok"] is True and out["schema_valid"] is True
    assert out["pair"] is True
    assert out["same_object"] is True and out["position_changed"] is True
    assert len(provider.requests) == 1
    req = provider.requests[0]
    assert req.image_bytes and req.image_bytes_b
    assert req.image_bytes != req.image_bytes_b, "两张图必须是不同内容"
    assert "图 A" in req.prompt and "图 B" in req.prompt, "必须使用双图提示词"
    assert provider.closed is True, "调用后必须关闭 provider"


def test_analyze_pair_without_provider_fails_cleanly(monkeypatch):
    monkeypatch.setattr(pair_vision, "_pick_provider", lambda cfg: None)
    out = pair_vision.analyze_pair(_jpeg(), _jpeg(), _Cfg(), event_uid="evt-2")
    assert out["ok"] is False
    assert out["stage"] == "config"
    assert "payload" not in out


def test_analyze_pair_schema_failure_is_reported(monkeypatch):
    bad = {"detections": "not-a-list"}   # 故意缺字段/类型错
    provider = _FakeProvider(payload=bad)
    monkeypatch.setattr(
        pair_vision, "_pick_provider",
        lambda cfg: ("fake", {"model_id": "m", "api_key": "k"}),
    )
    out = pair_vision.analyze_pair(
        _jpeg(), _jpeg(), _Cfg(), event_uid="evt-3",
        provider_factory=lambda n, e, c: provider,
    )
    assert out["ok"] is False
    assert out["stage"] == "schema"
    assert out["validation_errors"]


def test_analyze_pair_provider_error_is_reported(monkeypatch):
    provider = _FakeProvider(ok=False)
    monkeypatch.setattr(
        pair_vision, "_pick_provider",
        lambda cfg: ("fake", {"model_id": "m", "api_key": "k"}),
    )
    out = pair_vision.analyze_pair(
        _jpeg(), _jpeg(), _Cfg(), event_uid="evt-4",
        provider_factory=lambda n, e, c: provider,
    )
    assert out["ok"] is False
    assert out["stage"] == "response"


def test_analyze_pair_provider_init_failure(monkeypatch):
    monkeypatch.setattr(
        pair_vision, "_pick_provider",
        lambda cfg: ("fake", {"model_id": "m", "api_key": "k"}),
    )

    def boom(name, entry, cfg):
        raise RuntimeError("no network")

    out = pair_vision.analyze_pair(
        _jpeg(), _jpeg(), _Cfg(), event_uid="evt-5", provider_factory=boom
    )
    assert out["ok"] is False
    assert out["stage"] == "provider_init"


def test_pair_prompt_differs_from_single_image_prompt():
    from findy.refactor.vision import VISION_PROMPT

    assert pair_vision.VLM_PAIR_PROMPT != VISION_PROMPT
    assert "同一场景" in pair_vision.VLM_PAIR_PROMPT or "图 A" in pair_vision.VLM_PAIR_PROMPT