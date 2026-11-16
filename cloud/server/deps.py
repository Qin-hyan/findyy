"""FastAPI 依赖：配置、请求级数据库连接、设备/用户身份认证。

认证失败统一抛 :class:`cloud.server.errors.ApiError`（401/403），
由全局错误处理器转换为统一错误响应。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from fastapi import Depends, Header, Request

from .config import CloudSettings
from .db import connect
from .errors import ApiError
from .repository import get_device_by_token_hash, get_user_by_token_hash, touch_device
from .security import (
    DEVICE_TOKEN_PREFIX,
    USER_TOKEN_PREFIX,
    hash_token,
    parse_bearer,
)
from .util import utc_now_iso


def get_settings(request: Request) -> CloudSettings:
    """从应用状态取配置。"""
    return request.app.state.settings


def get_conn(settings: CloudSettings = Depends(get_settings)) -> Iterator[sqlite3.Connection]:
    """请求级 SQLite 连接：正常结束提交，异常回滚，最终关闭。"""
    conn = connect(settings.db_path)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _parse_or_401(authorization: str | None, expected_prefix: str) -> str:
    """解析 Bearer 令牌，失败时抛 401。"""
    try:
        return parse_bearer(authorization, expected_prefix)
    except ValueError as exc:
        raise ApiError(401, "UNAUTHORIZED", str(exc)) from exc


def require_device(
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    authorization: str | None = Header(default=None),
) -> sqlite3.Row:
    """认证设备：校验 ``Authorization: Bearer fdev_...``。

    Returns:
        设备行（``devices`` 表）。

    Raises:
        ApiError: 401 令牌无效；403 设备已被吊销。
    """
    token = _parse_or_401(authorization, DEVICE_TOKEN_PREFIX)
    row = get_device_by_token_hash(conn, hash_token(token, settings.token_pepper))
    if row is None:
        raise ApiError(401, "UNAUTHORIZED", "设备令牌无效或已轮换")
    if row["revoked_at"]:
        raise ApiError(403, "DEVICE_REVOKED", "设备已被吊销")
    touch_device(conn, int(row["id"]), now=utc_now_iso())
    return row


def require_user(
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    authorization: str | None = Header(default=None),
) -> sqlite3.Row:
    """认证用户：校验 ``Authorization: Bearer fusr_...``。

    Returns:
        用户行（``users`` 表）。
    """
    token = _parse_or_401(authorization, USER_TOKEN_PREFIX)
    row = get_user_by_token_hash(conn, hash_token(token, settings.token_pepper))
    if row is None:
        raise ApiError(401, "UNAUTHORIZED", "用户令牌无效")
    return row


def require_principal(
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    authorization: str | None = Header(default=None),
) -> tuple[str, sqlite3.Row]:
    """认证任意主体（设备或用户）。

    Returns:
        ``("device" | "user", 数据行)``。
    """
    if not authorization:
        raise ApiError(401, "UNAUTHORIZED", "缺少 Authorization 请求头")
    try:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            raise ValueError("Authorization 必须为 Bearer 令牌")
        token = value.strip()
        if token.startswith(DEVICE_TOKEN_PREFIX):
            row = get_device_by_token_hash(conn, hash_token(token, settings.token_pepper))
            if row is None:
                raise ApiError(401, "UNAUTHORIZED", "设备令牌无效或已轮换")
            if row["revoked_at"]:
                raise ApiError(403, "DEVICE_REVOKED", "设备已被吊销")
            touch_device(conn, int(row["id"]), now=utc_now_iso())
            return "device", row
        if token.startswith(USER_TOKEN_PREFIX):
            row = get_user_by_token_hash(conn, hash_token(token, settings.token_pepper))
            if row is None:
                raise ApiError(401, "UNAUTHORIZED", "用户令牌无效")
            return "user", row
        raise ValueError("未知的令牌类型")
    except ValueError as exc:
        raise ApiError(401, "UNAUTHORIZED", str(exc)) from exc
