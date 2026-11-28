"""权限隔离与授权（consent）语义。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from cloud.tests.helpers import (
    bind_device,
    create_user,
    device_headers,
    make_observation,
    register_device,
    report_observation,
    user_headers,
)


def test_device_cannot_see_other_device_observations(client: TestClient) -> None:
    """A 设备的令牌查不到 B 设备的观测。"""
    device_a = register_device(client, display_name="A")
    device_b = register_device(client, display_name="B")
    report_observation(client, device_a["device_token"], make_observation(client_event_id="a1"))
    report_observation(client, device_b["device_token"], make_observation(client_event_id="b1"))

    view_a = client.get("/api/v1/observations", headers=device_headers(device_a["device_token"]))
    assert view_a.status_code == 200
    assert view_a.json()["count"] == 1
    assert view_a.json()["items"][0]["client_event_id"] == "a1"

    view_b = client.get("/api/v1/observations", headers=device_headers(device_b["device_token"]))
    assert view_b.json()["items"][0]["client_event_id"] == "b1"


def test_bound_device_requires_consent(client: TestClient) -> None:
    """绑定后默认获授权；撤销后上报 403，重新授权后恢复。"""
    device = register_device(client)
    user = create_user(client)
    headers = user_headers(user["user_token"])
    bind_device(
        client,
        user_token=user["user_token"],
        device_id=device["device_id"],
        pairing_code=device["pairing_code"],
    )

    consents = client.get("/api/v1/consents", headers=headers).json()
    assert consents["count"] == 1
    assert consents["items"][0]["granted"] is True
    assert consents["items"][0]["scope"] == "observation.upload"

    revoked = client.post(
        "/api/v1/consents",
        json={"device_id": device["device_id"], "scope": "observation.upload", "granted": False},
        headers=headers,
    )
    assert revoked.status_code == 200
    assert revoked.json()["granted"] is False

    blocked = report_observation(client, device["device_token"])
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "CONSENT_REQUIRED"

    granted = client.post(
        "/api/v1/consents",
        json={"device_id": device["device_id"], "scope": "observation.upload", "granted": True},
        headers=headers,
    )
    assert granted.status_code == 200
    assert report_observation(client, device["device_token"]).status_code == 201


def test_user_cannot_change_consent_of_other_users_device(client: TestClient) -> None:
    """用户不能给自己的设备之外的对象改授权。"""
    device = register_device(client)
    owner = create_user(client, display_name="owner")
    intruder = create_user(client, display_name="intruder")
    bind_device(
        client,
        user_token=owner["user_token"],
        device_id=device["device_id"],
        pairing_code=device["pairing_code"],
    )
    response = client.post(
        "/api/v1/consents",
        json={"device_id": device["device_id"], "granted": False},
        headers=user_headers(intruder["user_token"]),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "DEVICE_NOT_BOUND"


def test_user_data_is_isolated_between_users(client: TestClient) -> None:
    """两个用户的设备、档案、观测完全隔离。"""
    device_a = register_device(client, display_name="A")
    device_b = register_device(client, display_name="B")
    user_a = create_user(client, display_name="A")
    user_b = create_user(client, display_name="B")
    bind_device(
        client,
        user_token=user_a["user_token"],
        device_id=device_a["device_id"],
        pairing_code=device_a["pairing_code"],
    )
    bind_device(
        client,
        user_token=user_b["user_token"],
        device_id=device_b["device_id"],
        pairing_code=device_b["pairing_code"],
    )

    report_observation(
        client, device_a["device_token"], make_observation(client_event_id="a1")
    )
    report_observation(
        client, device_b["device_token"], make_observation(client_event_id="b1")
    )
    profile_a = client.post(
        "/api/v1/objects",
        json={"name": "钥匙A", "category": "keys", "device_id": device_a["device_id"]},
        headers=user_headers(user_a["user_token"]),
    ).json()

    # 用户 B 的观测只有 b1
    obs_b = client.get("/api/v1/observations", headers=user_headers(user_b["user_token"])).json()
    assert [item["client_event_id"] for item in obs_b["items"]] == ["b1"]

    # 用户 B 看不到用户 A 的档案
    assert (
        client.get(
            f"/api/v1/objects/{profile_a['profile_id']}",
            headers=user_headers(user_b["user_token"]),
        ).status_code
        == 404
    )
    # 用户 B 的设备列表里没有 A 的设备
    devices_b = client.get("/api/v1/devices", headers=user_headers(user_b["user_token"])).json()
    assert [item["device_id"] for item in devices_b["items"]] == [device_b["device_id"]]


def test_unbound_device_can_report_without_consent(client: TestClient) -> None:
    """未绑定设备可上报（本机开发/配网阶段），一旦绑定则受授权约束。

    该行为在 README 中明确记录为 MVP 取舍：生产部署应要求"仅绑定设备可上报"。
    """
    device = register_device(client)
    assert report_observation(client, device["device_token"]).status_code == 201
