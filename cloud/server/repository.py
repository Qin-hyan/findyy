"""数据访问层：所有 SQL 集中在此，路由层不直接写 SQL。

约定：

- 函数第一个参数均为 ``sqlite3.Connection``（由请求级依赖提供）；
- 返回 ``sqlite3.Row`` 或 ``list[sqlite3.Row]``，行内字段名与表结构一致；
- 观测查询统一通过 ``_OBSERVATION_SELECT`` 关联设备与物品档案的公开 ID。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .util import utc_now_iso

# 观测查询统一投影：附加设备公开 ID 与档案公开 ID
_OBSERVATION_SELECT = """
SELECT
    o.id,
    o.client_event_id,
    o.category,
    o.object_ref,
    o.confidence,
    o.region,
    o.bbox_json,
    o.roi_json,
    o.meta_json,
    o.captured_at,
    o.received_at,
    d.device_id AS device_id,
    p.profile_id AS profile_id
FROM observations o
JOIN devices d ON d.id = o.device_pk
LEFT JOIN object_profiles p ON p.id = o.object_profile_pk
"""


# ---------------------------------------------------------------------------
# 用户
# ---------------------------------------------------------------------------


def create_user(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    display_name: str | None,
    token_hash: str,
    token_prefix: str,
    now: str,
) -> sqlite3.Row:
    """插入用户并返回该行。"""
    cur = conn.execute(
        """
        INSERT INTO users (user_id, display_name, token_hash, token_prefix, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, display_name, token_hash, token_prefix, now),
    )
    row = get_user_by_pk(conn, int(cur.lastrowid))
    assert row is not None
    return row


def get_user_by_pk(conn: sqlite3.Connection, user_pk: int) -> sqlite3.Row | None:
    """按内部主键取用户。"""
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_pk,)).fetchone()


def get_user(conn: sqlite3.Connection, user_id: str) -> sqlite3.Row | None:
    """按公开 ``user_id`` 取用户。"""
    return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def get_user_by_token_hash(conn: sqlite3.Connection, token_hash: str) -> sqlite3.Row | None:
    """按令牌哈希取用户。"""
    return conn.execute("SELECT * FROM users WHERE token_hash = ?", (token_hash,)).fetchone()


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------


def create_device(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    display_name: str | None,
    model: str | None,
    token_hash: str,
    token_prefix: str,
    pairing_code_hash: str,
    now: str,
) -> sqlite3.Row:
    """插入设备（注册）并返回该行。"""
    cur = conn.execute(
        """
        INSERT INTO devices
            (device_id, display_name, model, token_hash, token_prefix,
             pairing_code_hash, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (device_id, display_name, model, token_hash, token_prefix, pairing_code_hash, now),
    )
    row = get_device_by_pk(conn, int(cur.lastrowid))
    assert row is not None
    return row


def get_device_by_pk(conn: sqlite3.Connection, device_pk: int) -> sqlite3.Row | None:
    """按内部主键取设备。"""
    return conn.execute("SELECT * FROM devices WHERE id = ?", (device_pk,)).fetchone()


def get_device(conn: sqlite3.Connection, device_id: str) -> sqlite3.Row | None:
    """按公开 ``device_id`` 取设备。"""
    return conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()


def get_device_by_token_hash(conn: sqlite3.Connection, token_hash: str) -> sqlite3.Row | None:
    """按设备令牌哈希取设备。"""
    return conn.execute("SELECT * FROM devices WHERE token_hash = ?", (token_hash,)).fetchone()


def update_device_token(
    conn: sqlite3.Connection, device_pk: int, *, token_hash: str, token_prefix: str
) -> None:
    """轮换设备令牌（旧令牌哈希被覆盖后立即失效）。"""
    conn.execute(
        "UPDATE devices SET token_hash = ?, token_prefix = ? WHERE id = ?",
        (token_hash, token_prefix, device_pk),
    )


def touch_device(conn: sqlite3.Connection, device_pk: int, *, now: str) -> None:
    """更新设备最近活跃时间。"""
    conn.execute("UPDATE devices SET last_seen_at = ? WHERE id = ?", (now, device_pk))


def bind_device(conn: sqlite3.Connection, device_pk: int, *, user_pk: int, now: str) -> None:
    """把设备绑定到用户，并消费一次性配对码。"""
    conn.execute(
        """
        UPDATE devices
        SET user_pk = ?, bound_at = ?, pairing_code_hash = NULL
        WHERE id = ?
        """,
        (user_pk, now, device_pk),
    )


def list_devices_for_user(conn: sqlite3.Connection, user_pk: int) -> list[sqlite3.Row]:
    """列出用户已绑定的设备。"""
    return list(
        conn.execute(
            "SELECT * FROM devices WHERE user_pk = ? ORDER BY id ASC", (user_pk,)
        ).fetchall()
    )


# ---------------------------------------------------------------------------
# 授权记录
# ---------------------------------------------------------------------------


def record_consent(
    conn: sqlite3.Connection,
    *,
    user_pk: int,
    device_pk: int,
    scope: str,
    granted: bool,
    policy_version: str,
    now: str,
    note: str | None,
) -> sqlite3.Row:
    """追加一条授权记录（追加式，最新一条生效）。"""
    cur = conn.execute(
        """
        INSERT INTO consents
            (user_pk, device_pk, scope, granted, policy_version, recorded_at, note)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_pk, device_pk, scope, 1 if granted else 0, policy_version, now, note),
    )
    row = conn.execute("SELECT * FROM consents WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    assert row is not None
    return row


def latest_consent(conn: sqlite3.Connection, device_pk: int, scope: str) -> sqlite3.Row | None:
    """取某设备某授权范围的最新记录。"""
    return conn.execute(
        """
        SELECT * FROM consents
        WHERE device_pk = ? AND scope = ?
        ORDER BY id DESC LIMIT 1
        """,
        (device_pk, scope),
    ).fetchone()


def list_consents_for_user(conn: sqlite3.Connection, user_pk: int) -> list[sqlite3.Row]:
    """列出用户设备上的全部授权记录（按时间倒序）。"""
    return list(
        conn.execute(
            """
            SELECT c.*, d.device_id AS device_id
            FROM consents c
            JOIN devices d ON d.id = c.device_pk
            WHERE c.user_pk = ?
            ORDER BY c.id DESC
            """,
            (user_pk,),
        ).fetchall()
    )


# ---------------------------------------------------------------------------
# 观测
# ---------------------------------------------------------------------------


def insert_observation(
    conn: sqlite3.Connection,
    *,
    device_pk: int,
    object_profile_pk: int | None,
    client_event_id: str,
    category: str,
    object_ref: str | None,
    confidence: float,
    region: str | None,
    bbox_json: str | None,
    roi_json: str | None,
    meta_json: str | None,
    captured_at: str,
    received_at: str,
) -> tuple[sqlite3.Row, bool]:
    """插入观测；``(device_pk, client_event_id)`` 重复时返回已有行。

    Returns:
        ``(观测行, 是否重复)``。
    """
    try:
        cur = conn.execute(
            """
            INSERT INTO observations
                (device_pk, object_profile_pk, client_event_id, category, object_ref,
                 confidence, region, bbox_json, roi_json, meta_json, captured_at, received_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_pk,
                object_profile_pk,
                client_event_id,
                category,
                object_ref,
                confidence,
                region,
                bbox_json,
                roi_json,
                meta_json,
                captured_at,
                received_at,
            ),
        )
        row = get_observation_by_pk(conn, int(cur.lastrowid))
        assert row is not None
        return row, False
    except sqlite3.IntegrityError:
        existing = conn.execute(
            _OBSERVATION_SELECT + " WHERE o.device_pk = ? AND o.client_event_id = ?",
            (device_pk, client_event_id),
        ).fetchone()
        if existing is None:  # pragma: no cover - 非幂等冲突（不应发生）
            raise
        return existing, True


def get_observation_by_pk(conn: sqlite3.Connection, observation_pk: int) -> sqlite3.Row | None:
    """按主键取观测（含设备/档案公开 ID）。"""
    return conn.execute(
        _OBSERVATION_SELECT + " WHERE o.id = ?", (observation_pk,)
    ).fetchone()


def list_observations_for_device(
    conn: sqlite3.Connection, device_pk: int, *, limit: int, before_id: int | None
) -> list[sqlite3.Row]:
    """按时间倒序列出某设备的观测。"""
    sql = _OBSERVATION_SELECT + " WHERE o.device_pk = ?"
    params: list[Any] = [device_pk]
    if before_id is not None:
        sql += " AND o.id < ?"
        params.append(before_id)
    sql += " ORDER BY o.id DESC LIMIT ?"
    params.append(limit)
    return list(conn.execute(sql, params).fetchall())


def list_observations_for_user(
    conn: sqlite3.Connection, user_pk: int, *, limit: int, before_id: int | None
) -> list[sqlite3.Row]:
    """按时间倒序列出用户所有已绑定设备的观测。"""
    sql = _OBSERVATION_SELECT + " WHERE d.user_pk = ?"
    params: list[Any] = [user_pk]
    if before_id is not None:
        sql += " AND o.id < ?"
        params.append(before_id)
    sql += " ORDER BY o.id DESC LIMIT ?"
    params.append(limit)
    return list(conn.execute(sql, params).fetchall())


# ---------------------------------------------------------------------------
# 物品档案
# ---------------------------------------------------------------------------


def create_profile(
    conn: sqlite3.Connection,
    *,
    profile_id: str,
    user_pk: int,
    device_pk: int | None,
    name: str,
    category: str,
    object_ref: str | None,
    notes: str | None,
    now: str,
) -> sqlite3.Row:
    """插入物品档案。"""
    cur = conn.execute(
        """
        INSERT INTO object_profiles
            (profile_id, user_pk, device_pk, name, category, object_ref, notes,
             created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (profile_id, user_pk, device_pk, name, category, object_ref, notes, now, now),
    )
    row = get_profile_by_pk(conn, int(cur.lastrowid))
    assert row is not None
    return row


def get_profile_by_pk(conn: sqlite3.Connection, profile_pk: int) -> sqlite3.Row | None:
    """按主键取物品档案。"""
    return conn.execute(
        "SELECT * FROM object_profiles WHERE id = ?", (profile_pk,)
    ).fetchone()


def get_profile_for_user(
    conn: sqlite3.Connection, profile_id: str, user_pk: int
) -> sqlite3.Row | None:
    """取某用户拥有的物品档案（权限隔离：他人档案查不到）。"""
    return conn.execute(
        """
        SELECT * FROM object_profiles
        WHERE profile_id = ? AND user_pk = ? AND deleted_at IS NULL
        """,
        (profile_id, user_pk),
    ).fetchone()


def list_profiles_for_user(conn: sqlite3.Connection, user_pk: int) -> list[sqlite3.Row]:
    """列出用户的全部物品档案（按创建时间倒序）。"""
    return list(
        conn.execute(
            """
            SELECT * FROM object_profiles
            WHERE user_pk = ? AND deleted_at IS NULL
            ORDER BY id DESC
            """,
            (user_pk,),
        ).fetchall()
    )


def find_profile_for_observation(
    conn: sqlite3.Connection, *, user_pk: int, category: str, object_ref: str | None
) -> sqlite3.Row | None:
    """为一条观测寻找应关联的物品档案。

    优先级：``object_ref`` 精确匹配的档案 > 同类别且未指定 ``object_ref`` 的档案。
    """
    return conn.execute(
        """
        SELECT * FROM object_profiles
        WHERE user_pk = ?
          AND deleted_at IS NULL
          AND (
              (object_ref IS NOT NULL AND object_ref = ?)
              OR (object_ref IS NULL AND category = ?)
          )
        ORDER BY (object_ref IS NOT NULL) DESC, id ASC
        LIMIT 1
        """,
        (user_pk, object_ref, category),
    ).fetchone()


def backfill_profile_observations(
    conn: sqlite3.Connection,
    *,
    profile_pk: int,
    device_pk: int,
    category: str,
    object_ref: str | None,
) -> int:
    """创建档案后，把设备上已有且尚未关联的观测补挂到该档案。

    Returns:
        被更新的观测条数。
    """
    if object_ref is not None:
        cur = conn.execute(
            """
            UPDATE observations
            SET object_profile_pk = ?
            WHERE device_pk = ? AND object_ref = ? AND object_profile_pk IS NULL
            """,
            (profile_pk, device_pk, object_ref),
        )
    else:
        cur = conn.execute(
            """
            UPDATE observations
            SET object_profile_pk = ?
            WHERE device_pk = ? AND category = ? AND object_profile_pk IS NULL
            """,
            (profile_pk, device_pk, category),
        )
    return int(cur.rowcount)


def profile_stats(conn: sqlite3.Connection, profile_pk: int) -> tuple[int, str | None]:
    """返回某个档案的 ``(观测数, 最近观测时间)``。"""
    row = conn.execute(
        """
        SELECT COUNT(*) AS n, MAX(captured_at) AS last_seen
        FROM observations WHERE object_profile_pk = ?
        """,
        (profile_pk,),
    ).fetchone()
    assert row is not None
    return int(row["n"]), row["last_seen"]


def profile_timeline(
    conn: sqlite3.Connection, profile_pk: int, *, limit: int, before_id: int | None
) -> list[sqlite3.Row]:
    """按时间倒序列出某档案的观测。"""
    sql = _OBSERVATION_SELECT + " WHERE o.object_profile_pk = ?"
    params: list[Any] = [profile_pk]
    if before_id is not None:
        sql += " AND o.id < ?"
        params.append(before_id)
    sql += " ORDER BY o.id DESC LIMIT ?"
    params.append(limit)
    return list(conn.execute(sql, params).fetchall())


def delete_profile(conn: sqlite3.Connection, profile_pk: int) -> int:
    """硬删除物品档案，并级联删除已关联观测。

    Returns:
        被级联删除的观测条数。
    """
    linked = conn.execute(
        "SELECT COUNT(*) AS n FROM observations WHERE object_profile_pk = ?",
        (profile_pk,),
    ).fetchone()
    deleted = int(linked["n"]) if linked is not None else 0
    conn.execute("DELETE FROM object_profiles WHERE id = ?", (profile_pk,))
    return deleted

# ---------------------------------------------------------------------------
# 用户日志（仅文本，按用户隔离）
# ---------------------------------------------------------------------------


def get_user_log_by_client_id(
    conn: sqlite3.Connection, *, user_pk: int, client_log_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM user_logs WHERE user_pk = ? AND client_log_id = ?",
        (user_pk, client_log_id),
    ).fetchone()


def create_user_log(
    conn: sqlite3.Connection,
    *,
    user_pk: int,
    client_log_id: str,
    object_ref: str | None,
    title: str | None,
    body: str,
    created_at: str,
    received_at: str,
) -> sqlite3.Row:
    cur = conn.execute(
        "INSERT INTO user_logs (user_pk, client_log_id, object_ref, title, body, created_at, received_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_pk, client_log_id, object_ref, title, body, created_at, received_at),
    )
    row = conn.execute("SELECT * FROM user_logs WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    assert row is not None
    return row


def list_user_logs(
    conn: sqlite3.Connection, *, user_pk: int, limit: int, before_id: int | None
) -> list[sqlite3.Row]:
    sql = "SELECT * FROM user_logs WHERE user_pk = ? AND deleted_at IS NULL"
    params: list[Any] = [user_pk]
    if before_id is not None:
        sql += " AND id < ?"
        params.append(before_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return list(conn.execute(sql, params).fetchall())


def soft_delete_user_log(conn: sqlite3.Connection, *, user_pk: int, log_id: int) -> bool:
    cur = conn.execute(
        "UPDATE user_logs SET deleted_at = ? WHERE id = ? AND user_pk = ? AND deleted_at IS NULL",
        (utc_now_iso(), log_id, user_pk),
    )
    return cur.rowcount > 0
