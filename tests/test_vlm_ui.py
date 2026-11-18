"""VLM 配置页/API：key 不回显、保存本地、测试入口存在。"""

from __future__ import annotations


def test_vlm_provider_list_and_page(api_client):
    listing = api_client.get("/api/vlm/providers")
    assert listing.status_code == 200
    body = listing.json()
    names = {p["name"] for p in body["providers"]}
    assert names == {"qwen", "doubao", "glm", "ernie", "deepseek"}
    assert all(not p["key_set"] for p in body["providers"])
    assert "vlm_providers.json" in body["store"]

    page = api_client.get("/vlm-config")
    assert page.status_code == 200
    assert "VLM 模型接入" in page.text


def test_vlm_provider_save_never_returns_key(api_client):
    saved = api_client.post(
        "/api/vlm/providers/qwen",
        json={
            "base_url": "https://example.invalid/v1",
            "model_id": "qwen-test",
            "api_key": "sk-secret-for-test",
            "enabled": True,
            "timeout_seconds": 12,
        },
    )
    assert saved.status_code == 200, saved.text
    text = saved.text
    assert "sk-secret-for-test" not in text
    assert saved.json()["provider"]["key_set"] is True
    assert saved.json()["provider"]["model_id"] == "qwen-test"

    listing = api_client.get("/api/vlm/providers")
    assert "sk-secret-for-test" not in listing.text
    assert listing.json()["providers"][0]["key_set"] is True


def test_vlm_test_without_model_or_key_returns_config_error(api_client):
    result = api_client.post("/api/vlm/providers/qwen/test")
    assert result.status_code == 404  # 尚未保存配置
    saved = api_client.post("/api/vlm/providers/qwen", json={"model_id": "", "api_key": ""})
    assert saved.status_code == 200
    result = api_client.post("/api/vlm/providers/qwen/test")
    assert result.status_code == 200
    assert result.json()["ok"] is False
    assert result.json()["stage"] == "config"
