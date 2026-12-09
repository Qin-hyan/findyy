"""令牌与配对码生成、哈希、Bearer 解析。

安全约定：

- 设备令牌前缀 ``fdev_``，用户令牌前缀 ``fusr_``，便于区分主体类型；
- 令牌用 ``secrets.token_urlsafe(32)`` 生成，仅返回一次；
- 数据库只存 ``sha256(pepper + token)``，即使数据库泄露也无法反推令牌；
- 任何地方都不记录明文令牌（见 app 的日志与 README）。
"""

from __future__ import annotations

import hashlib
import secrets

DEVICE_TOKEN_PREFIX = "fdev_"
USER_TOKEN_PREFIX = "fusr_"

#: 令牌前缀的展示长度（只暴露前若干字符，用于用户识别令牌）
TOKEN_PREFIX_DISPLAY_LEN = 12


def new_token(prefix: str) -> str:
    """生成带前缀的新令牌。"""
    return prefix + secrets.token_urlsafe(32)


def hash_token(token: str, pepper: str = "") -> str:
    """返回令牌的 SHA-256 十六进制摘要。"""
    return hashlib.sha256((pepper + token).encode("utf-8")).hexdigest()


def token_prefix(token: str) -> str:
    """返回可安全展示的令牌前缀。"""
    return token[:TOKEN_PREFIX_DISPLAY_LEN]


def new_pairing_code() -> str:
    """生成 6 位数字配对码（用于用户绑定设备）。"""
    return f"{secrets.randbelow(1_000_000):06d}"


def new_public_id(prefix: str) -> str:
    """生成公开 ID（如 ``dev_1a2b...``、``usr_...``、``obj_...``）。"""
    return prefix + secrets.token_hex(8)


def parse_bearer(authorization: str | None, expected_prefix: str) -> str:
    """从 ``Authorization: Bearer <token>`` 中解析令牌。

    Args:
        authorization: 原始请求头值。
        expected_prefix: 期望的令牌前缀（``fdev_`` / ``fusr_``）。

    Returns:
        令牌明文。

    Raises:
        ValueError: 请求头缺失、格式错误或前缀不匹配。
    """
    if not authorization:
        raise ValueError("缺少 Authorization 请求头")
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise ValueError("Authorization 必须为 Bearer 令牌")
    token = value.strip()
    if not token.startswith(expected_prefix):
        raise ValueError("令牌类型不匹配")
    return token
