"""健康检查、统一错误响应与 OpenAPI 基础契约。"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_ok(client: TestClient) -> None:
    """健康检查返回 ok 且数据库可读。"""
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "findy-cloud"
    assert body["db"] == "ok"
    assert body["time"].endswith("Z")


def test_unknown_route_uses_unified_error_shape(client: TestClient) -> None:
    """未知路由也返回统一错误结构。"""
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["message"]


def test_validation_error_uses_unified_error_shape(client: TestClient) -> None:
    """请求体校验失败返回 422 与统一错误结构。"""
    response = client.post("/api/v1/users", json={"display_name": "x" * 1000})
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"]["errors"]


def test_missing_auth_returns_401(client: TestClient) -> None:
    """未认证访问受保护接口返回 401 与统一错误结构。"""
    response = client.get("/api/v1/observations")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_openapi_exposes_v1_endpoints(client: TestClient) -> None:
    """OpenAPI 文档可访问，且路径都位于 /api/v1 前缀下。"""
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/observations" in paths
    assert "/api/v1/devices/register" in paths
    assert all(path.startswith("/api/v1/") for path in paths)
