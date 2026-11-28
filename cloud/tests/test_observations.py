"""观测上报：认证、字段校验、拒绝整图、幂等去重、查询与分页。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from cloud.tests.helpers import (
    bind_device,
    create_user,
    device_headers,
    make_observation,
    register_device,
    report_observation,
)


def test_ingest_requires_device_auth(client: TestClient) -> None:
    """没有设备令牌不能上报。"""
    response = client.post("/api/v1/observations", json=make_observation())
    assert response.status_code == 401


def test_user_token_cannot_ingest(client: TestClient) -> None:
    """用户令牌不能冒用设备上报端点。"""
    user = create_user(client)
    response = client.post(
        "/api/v1/observations",
        json=make_observation(),
        headers={"Authorization": f"Bearer {user['user_token']}"},
    )
    assert response.status_code == 401


def test_ingest_observation_roundtrip(client: TestClient) -> None:
    """上报后返回完整字段，时间被规范化为 UTC。"""
    device = register_device(client)
    response = report_observation(client, device["device_token"])
    assert response.status_code == 201
    body = response.json()
    assert body["observation_id"] > 0
    assert body["device_id"] == device["device_id"]
    assert body["category"] == "keys"
    assert body["confidence"] == 0.91
    assert body["object_ref"] == "track-7"
    assert body["region"] == "桌面左侧"
    assert body["bbox"] == [0.1, 0.2, 0.4, 0.5]
    assert body["roi"]["note"] == "钥匙区域"
    assert body["captured_at"] == "2026-11-16T01:00:00Z"
    assert body["received_at"].endswith("Z")
    assert body["deduplicated"] is False


def test_timezone_is_normalized(client: TestClient) -> None:
    """带 +08:00 的时间被换算为 UTC 存储。"""
    device = register_device(client)
    body = make_observation(captured_at="2026-11-16T09:00:00+08:00")
    response = report_observation(client, device["device_token"], body)
    assert response.status_code == 201
    assert response.json()["captured_at"] == "2026-11-16T01:00:00Z"


def test_idempotent_ingest(client: TestClient) -> None:
    """同一设备相同 client_event_id 重复上报不重复入库。"""
    device = register_device(client)
    first = report_observation(client, device["device_token"])
    second = report_observation(client, device["device_token"])
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["deduplicated"] is True
    assert second.json()["observation_id"] == first.json()["observation_id"]

    listed = client.get(
        "/api/v1/observations", headers=device_headers(device["device_token"])
    )
    assert listed.status_code == 200
    assert listed.json()["count"] == 1


def test_different_event_ids_not_deduped(client: TestClient) -> None:
    """不同 client_event_id 是两条独立观测。"""
    device = register_device(client)
    report_observation(client, device["device_token"], make_observation(client_event_id="a"))
    report_observation(client, device["device_token"], make_observation(client_event_id="b"))
    listed = client.get(
        "/api/v1/observations", headers=device_headers(device["device_token"])
    )
    assert listed.json()["count"] == 2


def test_rejects_full_image_field(client: TestClient) -> None:
    """请求体夹带整张桌面图字段时直接 422（结构上拒绝）。"""
    device = register_device(client)
    body = make_observation()
    body["image_base64"] = "AAAA"
    response = report_observation(client, device["device_token"], body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_rejects_roi_with_image_payload(client: TestClient) -> None:
    """ROI 只接受元数据，夹带图像字段同样 422。"""
    device = register_device(client)
    body = make_observation()
    body["roi"] = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2, "jpeg_base64": "AAAA"}
    response = report_observation(client, device["device_token"], body)
    assert response.status_code == 422


def test_rejects_naive_and_invalid_values(client: TestClient) -> None:
    """无时区时间、越界 bbox、错误置信度都被拒绝。"""
    device = register_device(client)
    headers = device_headers(device["device_token"])

    naive = make_observation(captured_at="2026-11-16T01:00:00")
    assert report_observation(client, device["device_token"], naive).status_code == 422

    bad_bbox = make_observation(bbox=[0.0, 0.0, 1.5, 1.0])
    assert report_observation(client, device["device_token"], bad_bbox).status_code == 422

    short_bbox = make_observation(bbox=[0.0, 0.0, 1.0])
    assert report_observation(client, device["device_token"], short_bbox).status_code == 422

    bad_conf = make_observation(confidence=1.5)
    assert report_observation(client, device["device_token"], bad_conf).status_code == 422

    # 直接确认认证本身有效，排除"因为未认证才 422"的可能
    assert client.get("/api/v1/me", headers=headers).status_code == 200


def test_meta_size_limit(client: TestClient) -> None:
    """meta 超过 2KB 时返回 META_TOO_LARGE。"""
    device = register_device(client)
    body = make_observation(meta={"blob": "x" * 4096})
    response = report_observation(client, device["device_token"], body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "META_TOO_LARGE"


def test_pagination_with_before_id(client: TestClient) -> None:
    """before_id 翻页取到更早的观测。"""
    device = register_device(client)
    headers = device_headers(device["device_token"])
    for index in range(3):
        report_observation(
            client, device["device_token"], make_observation(client_event_id=f"e{index}")
        )

    page1 = client.get("/api/v1/observations?limit=2", headers=headers).json()
    assert page1["count"] == 2
    oldest_id = page1["items"][-1]["observation_id"]
    page2 = client.get(
        f"/api/v1/observations?limit=2&before_id={oldest_id}", headers=headers
    ).json()
    assert page2["count"] == 1
    assert page2["items"][0]["observation_id"] < oldest_id


def test_user_sees_only_bound_device_observations(client: TestClient) -> None:
    """用户只能看到自己已绑定设备的上报。"""
    device_a = register_device(client, display_name="A")
    device_b = register_device(client, display_name="B")
    report_observation(client, device_a["device_token"], make_observation(client_event_id="a1"))
    report_observation(client, device_b["device_token"], make_observation(client_event_id="b1"))

    user = create_user(client)
    bind_device(
        client,
        user_token=user["user_token"],
        device_id=device_a["device_id"],
        pairing_code=device_a["pairing_code"],
    )
    response = client.get(
        "/api/v1/observations", headers={"Authorization": f"Bearer {user['user_token']}"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["device_id"] == device_a["device_id"]
