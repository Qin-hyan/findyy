"""云端用户日志：仅文本、按用户隔离、幂等、软删除。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from cloud.tests.helpers import create_user


def _headers(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['user_token']}"}


def _payload(**overrides):
    body = {
        "client_log_id": "local-log-1",
        "object_ref": "track-7",
        "title": "耳机位置",
        "body": "今天把耳机放在显示器下方。",
        "created_at": "2026-11-17T15:00:00+08:00",
    }
    body.update(overrides)
    return body


def test_requires_user_token(client: TestClient) -> None:
    assert client.post("/api/v1/logs", json=_payload()).status_code == 401
    assert client.get("/api/v1/logs").status_code == 401


def test_create_list_idempotent_and_isolation(client: TestClient) -> None:
    user = create_user(client)
    created = client.post("/api/v1/logs", json=_payload(), headers=_headers(user))
    assert created.status_code == 201
    body = created.json()
    assert body["client_log_id"] == "local-log-1"
    assert body["created_at"] == "2026-11-17T07:00:00Z"
    assert body["object_ref"] == "track-7"

    again = client.post("/api/v1/logs", json=_payload(), headers=_headers(user))
    assert again.status_code == 200
    assert again.json()["log_id"] == body["log_id"]

    listing = client.get("/api/v1/logs", headers=_headers(user)).json()
    assert listing["count"] == 1
    assert listing["items"][0]["body"] == "今天把耳机放在显示器下方。"

    other = create_user(client)
    assert client.get("/api/v1/logs", headers=_headers(other)).json()["count"] == 0


def test_rejects_image_fields(client: TestClient) -> None:
    user = create_user(client)
    payload = _payload(image_base64="AAAA")
    response = client.post("/api/v1/logs", json=payload, headers=_headers(user))
    assert response.status_code == 422


def test_delete_is_soft_and_scoped(client: TestClient) -> None:
    user = create_user(client)
    log_id = client.post("/api/v1/logs", json=_payload(), headers=_headers(user)).json()["log_id"]
    deleted = client.delete(f"/api/v1/logs/{log_id}", headers=_headers(user))
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert client.get("/api/v1/logs", headers=_headers(user)).json()["count"] == 0
    assert client.delete(f"/api/v1/logs/{log_id}", headers=_headers(user)).status_code == 404

    other = create_user(client)
    assert client.delete(f"/api/v1/logs/{log_id}", headers=_headers(other)).status_code == 404
