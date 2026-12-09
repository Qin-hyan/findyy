"""VLM pair 任务（同一物品 / 位置变化）离线测试：多图请求体、schema 可选字段、dry-run。"""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from findy.vlm.pair_benchmark import main as pair_main
from findy.vlm.providers import QwenVlm, VlmRequest, validate_vlm_payload

PAIR_PAYLOAD = {
    "detections": [],
    "candidate_matches": [],
    "event_hypothesis": "unknown",
    "uncertainty": "medium",
    "evidence_level": "weak_inference",
    "same_object": True,
    "position_changed": False,
}


def _image_bytes(color=(120, 120, 124)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _openai_body(content: str) -> dict:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 200, "completion_tokens": 30},
    }


def _provider(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return QwenVlm(
        model_id="test-model",
        base_url="https://example.test/qwen/v1",
        api_key="test-key",
        http_client=client,
    )


def test_pair_request_contains_two_images_and_pair_prompt():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=_openai_body(json.dumps(PAIR_PAYLOAD)))

    provider = _provider(handler)
    result = provider.generate(
        VlmRequest(
            image_bytes=_image_bytes((10, 20, 30)),
            image_bytes_b=_image_bytes((200, 100, 50)),
            prompt=__import__("findy.vlm.providers", fromlist=["VLM_PAIR_PROMPT"]).VLM_PAIR_PROMPT,
        )
    )
    parts = captured["body"]["messages"][0]["content"]
    images = [p for p in parts if p["type"] == "image_url"]
    texts = [p for p in parts if p["type"] == "text"]
    assert len(images) == 2
    assert len(texts) == 1
    assert images[0]["image_url"]["url"] != images[1]["image_url"]["url"]
    assert "同一件实物" in texts[0]["text"]
    assert "position_changed" in texts[0]["text"]
    assert result.ok is True
    assert result.schema_valid is True
    assert result.payload["same_object"] is True
    assert result.payload["position_changed"] is False


def test_pair_optional_fields_type_validation():
    bad = dict(PAIR_PAYLOAD, same_object="yes")
    errors = validate_vlm_payload(bad)
    assert any("same_object" in e for e in errors)
    # null 合法（模型无法判断）
    ok = dict(PAIR_PAYLOAD, same_object=None, position_changed=None)
    assert validate_vlm_payload(ok) == []


def test_pair_benchmark_dry_run_makes_no_requests(tmp_path, monkeypatch):
    a = tmp_path / "a.jpg"
    b = tmp_path / "b.jpg"
    a.write_bytes(_image_bytes((1, 2, 3)))
    b.write_bytes(_image_bytes((4, 5, 6)))
    pairs = tmp_path / "pairs.json"
    pairs.write_text(
        json.dumps(
            {
                "pairs": [
                    {
                        "id": "p1",
                        "a": "a.jpg",
                        "b": "b.jpg",
                        "gt_same_object": True,
                        "gt_position_changed": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "report.json"
    # 即使有人在环境里配了 key，dry-run 也不能调用网络；用禁用的 provider 配置即可
    code = pair_main(["--pairs", str(pairs), "--dry-run", "--out", str(out)])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["dry_run"] is True
    assert report["pair_count"] == 1
    assert all(p["requests"] == 0 for p in report["providers"])
    assert all(p["status"] in {"DRY_RUN", "DISABLED"} for p in report["providers"])
    assert report["not_verified"]
