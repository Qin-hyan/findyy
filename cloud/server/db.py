"""SQLite 存储：建表与连接管理。

设计要点：

- 每个请求使用一条独立连接（``connect`` 返回），连接级打开
  ``PRAGMA foreign_keys=ON``，以便删除物品档案时级联删除已关联观测；
- 所有时间字段统一存 UTC ISO 8601 字符串（``...Z``），便于按字典序排序；
- 令牌只存 SHA-256 哈希，不存明文；
- 数据库文件默认位于 ``cloud/data/cloud.sqlite``，不入库版本控制。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;

-- 用户：最小账户模型（无密码/邮箱，创建即签发用户令牌）
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT    NOT NULL UNIQUE,
    display_name  TEXT,
    token_hash    TEXT    NOT NULL UNIQUE,
    token_prefix  TEXT    NOT NULL,
    created_at    TEXT    NOT NULL
);

-- 设备：device_id 由服务端签发；绑定用户前处于"未绑定"状态
CREATE TABLE IF NOT EXISTS devices (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id         TEXT    NOT NULL UNIQUE,
    display_name      TEXT,
    model             TEXT,
    token_hash        TEXT    NOT NULL UNIQUE,
    token_prefix      TEXT    NOT NULL,
    pairing_code_hash TEXT,
    user_pk           INTEGER REFERENCES users(id) ON DELETE SET NULL,
    bound_at          TEXT,
    created_at        TEXT    NOT NULL,
    last_seen_at      TEXT,
    revoked_at        TEXT
);

-- 物品档案：由用户创建，可选绑定到某台设备与设备侧 object_ref
CREATE TABLE IF NOT EXISTS object_profiles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id  TEXT    NOT NULL UNIQUE,
    user_pk     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_pk   INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    name        TEXT    NOT NULL,
    category    TEXT    NOT NULL,
    object_ref  TEXT,
    notes       TEXT,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    deleted_at  TEXT
);

-- 观测：一次"某设备在某时刻看到某类别"的记录，不包含整张桌面图
CREATE TABLE IF NOT EXISTS observations (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    device_pk          INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    object_profile_pk  INTEGER REFERENCES object_profiles(id) ON DELETE CASCADE,
    client_event_id    TEXT    NOT NULL,
    category           TEXT    NOT NULL,
    object_ref         TEXT,
    confidence         REAL    NOT NULL,
    region             TEXT,
    bbox_json          TEXT,
    roi_json           TEXT,
    meta_json          TEXT,
    captured_at        TEXT    NOT NULL,
    received_at        TEXT    NOT NULL,
    UNIQUE (device_pk, client_event_id)
);

CREATE INDEX IF NOT EXISTS idx_observations_device_time
    ON observations (device_pk, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_observations_profile_time
    ON observations (object_profile_pk, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_devices_user ON devices (user_pk);

-- 授权记录：追加式，最新一条生效；scope 当前仅 observation.upload
CREATE TABLE IF NOT EXISTS consents (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_pk        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_pk      INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    scope          TEXT    NOT NULL,
    granted        INTEGER NOT NULL,
    policy_version TEXT    NOT NULL,
    recorded_at    TEXT    NOT NULL,
    note           TEXT
);

CREATE INDEX IF NOT EXISTS idx_consents_device_scope
    ON consents (device_pk, scope, id DESC);

-- 用户主动日志：仅文本元数据，不接收图像；按用户隔离，幂等 client_log_id
CREATE TABLE IF NOT EXISTS user_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_pk       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    client_log_id TEXT    NOT NULL,
    object_ref    TEXT,
    title         TEXT,
    body          TEXT    NOT NULL,
    created_at    TEXT    NOT NULL,
    received_at   TEXT    NOT NULL,
    deleted_at    TEXT,
    UNIQUE (user_pk, client_log_id)
);

CREATE INDEX IF NOT EXISTS idx_user_logs_user_time
    ON user_logs (user_pk, created_at DESC);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """打开数据库连接（行工厂返回按键访问的行）。"""
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path) -> None:
    """创建目录（如需要）并执行建表脚本；可重复调用。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()
