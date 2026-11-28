"""网页抓拍后的云端 VLM 接入：未配置时安全跳过，不阻塞本地抓拍。"""

from __future__ import annotations


def test_cloud_analyze_requires_configured_provider(api_client):
    captured = api_client.post("/api/capture")
    assert captured.status_code == 200
    capture_id = captured.json()["capture_id"]
    result = api_client.post(f"/api/captures/{capture_id}/cloud-analyze")
    assert result.status_code == 200
    body = result.json()
    assert body["ok"] is False
    assert body["stage"] == "config"
    assert "vlm-config" in body["error"]
