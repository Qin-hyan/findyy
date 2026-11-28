"""Edge schema（change_events / reference_frames）的显式迁移入口（R1）.

重要：**本模块不会被应用启动路径调用**。v8 的 ``db.init_schema()`` 仍然只建
原有 43 张表；只有显式调用 ``apply_edge_schema(db)`` 才会创建 Edge 表并把
``PRAGMA user_version`` 升到 9。

这样做的原因：
1. R1 只做代码准备，不改变正在运行的 v8 服务与生产库；
2. 迁移应发生在 R5（数据迁移）并由用户确认；
3. 测试可在临时数据库上验证 DDL 与幂等性。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EDGE_SCHEMA_VERSION = 9
SCHEMA_PATH = Path(__file__).with_name("schema_change_events.sql")
EDGE_TABLES = ("change_events", "reference_frames")

_TABLE_DDL_FALLBACK = """
CREATE TABLE IF NOT EXISTS change_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_uid TEXT NOT NULL UNIQUE,
  camera_id INTEGER NOT NULL REFERENCES cameras(id),
  event_type TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'suspected',
  started_at_utc TEXT NOT NULL,
  confirmed_at_utc TEXT,
  before_capture_id INTEGER REFERENCES captures(id),
  after_capture_id INTEGER REFERENCES captures(id),
  before_path TEXT,
  after_path TEXT,
  reference_frame_id INTEGER REFERENCES reference_frames(id),
  regions_json TEXT NOT NULL DEFAULT '[]',
  scores_json TEXT NOT NULL DEFAULT '{}',
  confidence REAL NOT NULL DEFAULT 0.0,
  trigger_reason TEXT NOT NULL DEFAULT '',
  dedupe_key TEXT NOT NULL,
  privacy_status TEXT NOT NULL DEFAULT 'unknown',
  privacy_json TEXT,
  upload_authorized INTEGER NOT NULL DEFAULT 0,
  processing_status TEXT NOT NULL DEFAULT 'pending',
  processing_error TEXT,
  upload_attempts INTEGER NOT NULL DEFAULT 0,
  next_retry_at_utc TEXT,
  vision_job_id INTEGER,
  vision_result_uid TEXT,
  prompt_version TEXT,
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL,
  archived_at_utc TEXT
);
"""


def edge_schema_status(db: Any) -> dict[str, Any]:
    """只读检查：Edge 表是否已应用、当前 schema 版本。"""
    with db.connect() as conn:
        user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        missing = [t for t in EDGE_TABLES if t not in names]
        rows: dict[str, int] = {}
        for table in EDGE_TABLES:
            if table in names:
                rows[table] = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    return {
        "edge_schema_version": EDGE_SCHEMA_VERSION,
        "user_version": user_version,
        "applied": not missing,
        "missing_tables": missing,
        "rows": rows,
        "auto_applied": False,
    }


def apply_edge_schema(db: Any, *, dry_run: bool = False) -> dict[str, Any]:
    """显式应用 Edge schema（幂等）。

    ``dry_run=True`` 时只读取状态，不执行任何 DDL。
    """
    if dry_run:
        status = edge_schema_status(db)
        status["dry_run"] = True
        return status

    sql = SCHEMA_PATH.read_text(encoding="utf-8") if SCHEMA_PATH.exists() else _TABLE_DDL_FALLBACK
    with db.connect() as conn:
        conn.executescript(sql)
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current < EDGE_SCHEMA_VERSION:
            # PRAGMA 不支持参数绑定，版本号来自常量，非用户输入
            conn.execute(f"PRAGMA user_version = {EDGE_SCHEMA_VERSION}")
        conn.commit()
    status = edge_schema_status(db)
    status["applied_now"] = True
    return status


def event_contract() -> dict[str, Any]:
    """对外暴露的事件字段契约（供 API 文档/桌面端生成类型，不需要连库）。"""
    return {
        "event_uid": "string, unique",
        "camera_id": "int -> cameras.id",
        "event_type": [
            "object_added",
            "object_removed",
            "object_moved",
            "object_occluded",
            "object_reappeared",
            "mixed",
            "illumination",
            "camera_moved",
            "unknown",
        ],
        "state": [
            "suspected",
            "confirming",
            "confirmed",
            "queued",
            "uploading",
            "uploaded",
            "skipped",
            "failed",
            "expired",
            "archived",
        ],
        "processing_status": ["pending", "queued", "running", "done", "skipped", "failed"],
        "before_after": ["before_capture_id", "after_capture_id", "before_path", "after_path"],
        "dedupe": "dedupe_key UNIQUE",
        "retry": ["upload_attempts", "next_retry_at_utc"],
        "privacy": ["privacy_status", "privacy_json", "upload_authorized"],
        "trace": ["trigger_reason", "regions_json", "scores_json", "confidence", "prompt_version"],
    }


if __name__ == "__main__":  # pragma: no cover - 手工运维入口
    import argparse

    parser = argparse.ArgumentParser(description="Inspect/apply Findy Edge schema (opt-in)")
    parser.add_argument("--config", default=None)
    parser.add_argument("--apply", action="store_true", help="actually create the tables")
    args = parser.parse_args()
    from ..config import load_config
    from ..db import Database

    cfg = load_config(args.config)
    database = Database(cfg.db_path)
    result = apply_edge_schema(database, dry_run=not args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))