"""设备注册、令牌轮换、用户创建与设备绑定。"""

from __future__ import annotations

import hashlib
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from cloud.server.config import CloudSettings
from cloud.tests.conftest import TEST_PROVISIONING_KEY
from cloud.tests.helpers import (
    bind_device,
    create_user,
    device_headers,
    register_device,
    user_headers,
)


def test_register_requires_provisioning_key(client: TestClient) -> None:
    """配置了预共享密钥时，缺少请求头必须被拒绝。"""
    response = client.post("/api/v1/devices/register", json={"display_name": "无密钥"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "INVALID_PROVISIONING_KEY"


def test_register_returns_signed_ids_and_one_time_secrets(client: TestClient) -> None:
    """注册由服务端签发 device_id，并返回一次性令牌与配对码。"""
    body = register_device(client)
    assert body["device_id"].startswith("dev_")
    assert body["device_token"].startswith("fdev_")
    assert len(body["pairing_code"]) == 6 and body["pairing_code"].isdigit()
    assert body["token_prefix"].startswith("fdev_")
    # 前缀不能等于完整令牌，避免响应里泄露全部令牌
    assert body["token_prefix"] != body["device_token"]


def test_token_is_stored_as_hash_only(
    client: TestClient, settings: CloudSettings
) -> None:
    """数据库只存令牌哈希，不存明文。"""
    body = register_device(client)
    token = body["device_token"]
    conn = sqlite3.connect(str(settings.db_path))
    try:
        row = conn.execute(
            "SELECT token_hash, token_prefix, pairing_code_hash FROM devices WHERE device_id = ?",
            (body["device_id"],),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] != token
    assert row[0] == hashlib.sha256(("test-pepper" + token).encode()).hexdigest()
    # 配对码同样只存哈希
    assert row[2] != body["pairing_code"]


def test_device_token_authenticates_me(client: TestClient) -> None:
    """设备令牌可访问 /me，且身份为 device、未绑定。"""
    body = register_device(client)
    response = client.get("/api/v1/me", headers=device_headers(body["device_token"]))
    assert response.status_code == 200
    assert response.json()["kind"] == "device"
    assert response.json()["id"] == body["device_id"]
    assert response.json()["user_id"] is None


def test_token_rotation_invalidates_old_token(client: TestClient) -> None:
    """轮换后新令牌可用，旧令牌立即失效。"""
    body = register_device(client)
    old_headers = device_headers(body["device_token"])
    rotated = client.post("/api/v1/devices/rotate-token", headers=old_headers)
    assert rotated.status_code == 200
    new_token = rotated.json()["device_token"]
    assert new_token != body["device_token"]

    assert client.get("/api/v1/me", headers=old_headers).status_code == 401
    assert client.get("/api/v1/me", headers=device_headers(new_token)).status_code == 200


def test_bad_authorization_headers_rejected(client: TestClient) -> None:
    """非 Bearer、错误令牌类型都返回 401。"""
    device = register_device(client)
    user = create_user(client)
    assert client.get("/api/v1/me", headers={"Authorization": "Basic abc"}).status_code == 401
    # 用户令牌不能当设备令牌用
    response = client.post(
        "/api/v1/devices/rotate-token", headers=user_headers(user["user_token"])
    )
    assert response.status_code == 401
    # 设备令牌不能当用户令牌用
    response = client.get(
        "/api/v1/objects", headers=device_headers(device["device_token"])
    )
    assert response.status_code == 401


def test_no_token_logged_during_registration(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """注册过程中不得把令牌写入日志。"""
    caplog.set_level(logging.DEBUG)
    body = register_device(client)
    assert body["device_token"] not in caplog.text
    assert body["pairing_code"] not in caplog.text


def test_user_creation_and_me(client: TestClient) -> None:
    """创建用户后可凭用户令牌识别身份。"""
    user = create_user(client)
    assert user["user_id"].startswith("usr_")
    response = client.get("/api/v1/me", headers=user_headers(user["user_token"]))
    assert response.status_code == 200
    assert response.json()["kind"] == "user"
    assert response.json()["id"] == user["user_id"]


def test_bind_requires_correct_pairing_code(client: TestClient) -> None:
    """错误配对码、不存在的设备都会被拒绝。"""
    device = register_device(client)
    user = create_user(client)
    response = client.post(
        "/api/v1/devices/bind",
        json={"device_id": device["device_id"], "pairing_code": "000000"},
        headers=user_headers(user["user_token"]),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "INVALID_PAIRING_CODE"

    response = client.post(
        "/api/v1/devices/bind",
        json={"device_id": "dev_missing", "pairing_code": "000000"},
        headers=user_headers(user["user_token"]),
    )
    assert response.status_code == 404


def test_bind_success_is_idempotent_and_exclusive(client: TestClient) -> None:
    """绑定成功后可重复绑定；其他用户不能抢占已绑定设备。"""
    device = register_device(client)
    user = create_user(client)
    bound = bind_device(
        client,
        user_token=user["user_token"],
        device_id=device["device_id"],
        pairing_code=device["pairing_code"],
    )
    assert bound["user_id"] == user["user_id"]

    # 同一用户再次绑定：幂等成功（配对码已被消费）
    again = client.post(
        "/api/v1/devices/bind",
        json={"device_id": device["device_id"], "pairing_code": device["pairing_code"]},
        headers=user_headers(user["user_token"]),
    )
    assert again.status_code == 200

    other = create_user(client, display_name="另一个用户")
    response = client.post(
        "/api/v1/devices/bind",
        json={"device_id": device["device_id"], "pairing_code": device["pairing_code"]},
        headers=user_headers(other["user_token"]),
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DEVICE_ALREADY_BOUND"


def test_device_list_hides_secrets(client: TestClient) -> None:
    """设备列表只暴露公开字段，不返回令牌与配对码。"""
    device = register_device(client)
    user = create_user(client)
    bind_device(
        client,
        user_token=user["user_token"],
        device_id=device["device_id"],
        pairing_code=device["pairing_code"],
    )
    response = client.get("/api/v1/devices", headers=user_headers(user["user_token"]))
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    item = body["items"][0]
    assert item["device_id"] == device["device_id"]
    assert item["user_id"] == user["user_id"]
    assert "device_token" not in item
    assert "pairing_code" not in item
    assert item["token_prefix"].startswith("fdev_")


def test_provisioning_key_not_required_when_unset(tmp_path) -> None:
    """未配置预共享密钥时（仅本机开发模式），注册可直接成功。"""
    from cloud.server.app import create_app

    app = create_app(CloudSettings(db_path=tmp_path / "open.sqlite"))
    with TestClient(app) as open_client:
        response = open_client.post("/api/v1/devices/register", json={})
    assert response.status_code == 201
