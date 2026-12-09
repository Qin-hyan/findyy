"""物品档案：创建、关联/补挂、时间线、详情与级联删除。"""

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


def _setup_bound_device(client: TestClient) -> tuple[dict, dict]:
    """注册并绑定一台设备，返回 ``(用户, 设备)``。"""
    device = register_device(client)
    user = create_user(client)
    bind_device(
        client,
        user_token=user["user_token"],
        device_id=device["device_id"],
        pairing_code=device["pairing_code"],
    )
    return user, device


def test_profile_creation_requires_user_token(client: TestClient) -> None:
    """设备令牌不能创建物品档案。"""
    device = register_device(client)
    response = client.post(
        "/api/v1/objects",
        json={"name": "钥匙", "category": "keys"},
        headers=device_headers(device["device_token"]),
    )
    assert response.status_code == 401


def test_create_standalone_profile_and_list(client: TestClient) -> None:
    """不绑定设备也能创建档案；列表返回计数与空时间线。"""
    user = create_user(client)
    created = client.post(
        "/api/v1/objects",
        json={"name": "钥匙", "category": "keys", "notes": "门钥匙"},
        headers=user_headers(user["user_token"]),
    )
    assert created.status_code == 201
    body = created.json()
    assert body["profile_id"].startswith("obj_")
    assert body["device_id"] is None
    assert body["observation_count"] == 0
    assert body["last_seen_at"] is None

    listed = client.get("/api/v1/objects", headers=user_headers(user["user_token"]))
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    detail = client.get(
        f"/api/v1/objects/{body['profile_id']}", headers=user_headers(user["user_token"])
    )
    assert detail.status_code == 200
    assert detail.json()["timeline"] == []


def test_profile_requires_bound_device(client: TestClient) -> None:
    """绑定到未绑定设备 / 不存在设备时分别 403、404。"""
    user = create_user(client)
    device = register_device(client)  # 未绑定
    response = client.post(
        "/api/v1/objects",
        json={"name": "钥匙", "category": "keys", "device_id": device["device_id"]},
        headers=user_headers(user["user_token"]),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "DEVICE_NOT_BOUND"

    response = client.post(
        "/api/v1/objects",
        json={"name": "钥匙", "category": "keys", "device_id": "dev_missing"},
        headers=user_headers(user["user_token"]),
    )
    assert response.status_code == 404


def test_backfill_and_auto_link_observations(client: TestClient) -> None:
    """档案创建时补挂历史观测，之后的新观测自动关联。"""
    user, device = _setup_bound_device(client)
    headers = user_headers(user["user_token"])

    # 档案创建前上报一条（object_ref 命中）
    report_observation(
        client,
        device["device_token"],
        make_observation(client_event_id="before", object_ref="track-1"),
    )

    created = client.post(
        "/api/v1/objects",
        json={
            "name": "钥匙",
            "category": "keys",
            "device_id": device["device_id"],
            "object_ref": "track-1",
        },
        headers=headers,
    )
    assert created.status_code == 201
    profile = created.json()
    assert profile["observation_count"] == 1
    assert profile["last_seen_at"] == "2026-11-16T01:00:00Z"

    # 档案创建后上报，自动关联
    report_observation(
        client,
        device["device_token"],
        make_observation(client_event_id="after", object_ref="track-1"),
    )
    detail = client.get(f"/api/v1/objects/{profile['profile_id']}", headers=headers).json()
    assert detail["observation_count"] == 2
    assert [item["client_event_id"] for item in detail["timeline"]] == ["after", "before"]
    assert all(item["profile_id"] == profile["profile_id"] for item in detail["timeline"])

    timeline = client.get(
        f"/api/v1/objects/{profile['profile_id']}/timeline?limit=1", headers=headers
    )
    assert timeline.status_code == 200
    assert timeline.json()["count"] == 1


def test_category_fallback_link(client: TestClient) -> None:
    """档案未指定 object_ref 时按类别关联。"""
    user, device = _setup_bound_device(client)
    headers = user_headers(user["user_token"])
    profile = client.post(
        "/api/v1/objects",
        json={"name": "钥匙", "category": "keys", "device_id": device["device_id"]},
        headers=headers,
    ).json()
    report_observation(
        client,
        device["device_token"],
        make_observation(client_event_id="k1", category="keys", object_ref="t9"),
    )
    report_observation(
        client,
        device["device_token"],
        make_observation(client_event_id="p1", category="phone", object_ref="t9"),
    )
    detail = client.get(f"/api/v1/objects/{profile['profile_id']}", headers=headers).json()
    assert detail["observation_count"] == 1
    assert detail["timeline"][0]["client_event_id"] == "k1"


def test_delete_cascades_linked_observations(client: TestClient) -> None:
    """删除档案会级联删除已关联观测，未关联观测保留。"""
    user, device = _setup_bound_device(client)
    headers = user_headers(user["user_token"])

    # 未关联的观测（不同 object_ref）
    report_observation(
        client,
        device["device_token"],
        make_observation(client_event_id="lonely", object_ref="other-track"),
    )
    profile = client.post(
        "/api/v1/objects",
        json={
            "name": "钥匙",
            "category": "keys",
            "device_id": device["device_id"],
            "object_ref": "track-x",
        },
        headers=headers,
    ).json()
    for event_id in ("x1", "x2"):
        report_observation(
            client,
            device["device_token"],
            make_observation(client_event_id=event_id, object_ref="track-x"),
        )

    deleted = client.delete(f"/api/v1/objects/{profile['profile_id']}", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert deleted.json()["deleted_observations"] == 2

    assert client.get(f"/api/v1/objects/{profile['profile_id']}", headers=headers).status_code == 404
    remaining = client.get("/api/v1/observations", headers=headers).json()
    assert remaining["count"] == 1
    assert remaining["items"][0]["client_event_id"] == "lonely"


def test_profile_of_other_user_is_404(client: TestClient) -> None:
    """读取他人档案统一 404，不泄露存在性。"""
    user_a = create_user(client, display_name="A")
    user_b = create_user(client, display_name="B")
    profile = client.post(
        "/api/v1/objects",
        json={"name": "钱包", "category": "wallet"},
        headers=user_headers(user_a["user_token"]),
    ).json()

    for path in (
        f"/api/v1/objects/{profile['profile_id']}",
        f"/api/v1/objects/{profile['profile_id']}/timeline",
    ):
        assert client.get(path, headers=user_headers(user_b["user_token"])).status_code == 404
    assert (
        client.delete(
            f"/api/v1/objects/{profile['profile_id']}", headers=user_headers(user_b["user_token"])
        ).status_code
        == 404
    )
