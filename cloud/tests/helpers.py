"""测试辅助函数：注册用户/设备、绑定、上报观测。"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from cloud.tests.conftest import TEST_PROVISIONING_KEY

DEVICE_HEADERS = {"X-Provisioning-Key": TEST_PROVISIONING_KEY}


def register_device(
    client: TestClient,
    *,
    display_name: str = "测试设备",
    model: str = "ESP32-S3-EYE",
) -> dict[str, Any]:
    """注册一台设备并返回注册响应体（含一次性令牌与配对码）。"""
    response = client.post(
        "/api/v1/devices/register",
        json={"display_name": display_name, "model": model},
        headers=DEVICE_HEADERS,
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_user(client: TestClient, *, display_name: str = "测试用户") -> dict[str, Any]:
    """创建用户并返回响应体（含一次性用户令牌）。"""
    response = client.post("/api/v1/users", json={"display_name": display_name})
    assert response.status_code == 201, response.text
    return response.json()


def bind_device(
    client: TestClient,
    *,
    user_token: str,
    device_id: str,
    pairing_code: str,
) -> dict[str, Any]:
    """以用户身份绑定设备。"""
    response = client.post(
        "/api/v1/devices/bind",
        json={"device_id": device_id, "pairing_code": pairing_code},
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def device_headers(device_token: str) -> dict[str, str]:
    """设备认证请求头。"""
    return {"Authorization": f"Bearer {device_token}"}


def user_headers(user_token: str) -> dict[str, str]:
    """用户认证请求头。"""
    return {"Authorization": f"Bearer {user_token}"}


def make_observation(
    *,
    client_event_id: str = "evt-0001",
    category: str = "keys",
    confidence: float = 0.91,
    captured_at: str = "2026-11-16T01:00:00Z",
    object_ref: str | None = "track-7",
    **extra: Any,
) -> dict[str, Any]:
    """构造一条合法的观测请求体。"""
    body: dict[str, Any] = {
        "client_event_id": client_event_id,
        "category": category,
        "confidence": confidence,
        "captured_at": captured_at,
        "object_ref": object_ref,
        "region": "桌面左侧",
        "bbox": [0.1, 0.2, 0.4, 0.5],
        "roi": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3, "note": "钥匙区域"},
    }
    body.update(extra)
    return body


def report_observation(
    client: TestClient,
    device_token: str,
    body: dict[str, Any] | None = None,
) -> Any:
    """设备上报一条观测，返回原始响应对象。"""
    return client.post(
        "/api/v1/observations",
        json=make_observation() if body is None else body,
        headers=device_headers(device_token),
    )
