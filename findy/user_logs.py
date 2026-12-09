"""用户物品日志（阶段 E 后端）：用户内容，永不参与位置学习 FIFO。

- 每条日志绑定稳定 object_id（本地为 tracks.id）；
- 支持文字、可选图片、编辑、软删除；
- 图片保存在 data/user_logs/<object_id>/ 下，FIFO/清理逻辑绝不触碰；
- 默认私密：没有公开分享接口。
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from .config import Config
from .db import Database
from .util import utc_now_iso

MAX_BODY_CHARS = 4000
MAX_TITLE_CHARS = 120
MAX_IMAGE_BYTES = 10 * 1024 * 1024

_ALLOWED_IMAGE_MAGIC = {
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
}


class UserLogStore:
    def __init__(self, db: Database, data_dir: str | Path, cfg: Config | None = None):
        self.db = db
        self.data_dir = Path(data_dir)
        self.cfg = cfg

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "user_logs"

    def _object_exists(self, object_id: int) -> bool:
        return self.db.get_track(int(object_id)) is not None

    # ---------------- 创建/读取 ----------------
    def create(
        self,
        *,
        object_id: int,
        body: str,
        title: str | None = None,
        image: bytes | None = None,
        related_event_id: int | None = None,
        is_pinned: bool = False,
    ) -> dict[str, Any]:
        body = (body or "").strip()
        if not body:
            raise ValueError("日志内容不能为空")
        if len(body) > MAX_BODY_CHARS:
            raise ValueError(f"日志内容超过 {MAX_BODY_CHARS} 字")
        title = (title or "").strip() or None
        if title is not None and len(title) > MAX_TITLE_CHARS:
            raise ValueError(f"日志标题超过 {MAX_TITLE_CHARS} 字")
        if not self._object_exists(object_id):
            raise KeyError("物品不存在")
        image_path = None
        image_sha = None
        if image is not None:
            ext = self._detect_image_ext(image)
            if ext is None:
                raise ValueError("图片必须是 JPEG 或 PNG")
            image_path = self._save_image(int(object_id), image, ext)
            image_sha = hashlib.sha256(image).hexdigest()
        now = utc_now_iso()
        with self.db.connect() as conn:
            cur = conn.execute(
                "INSERT INTO user_logs(object_id, title, body, image_path, image_sha256,"
                " related_event_id, is_pinned, created_at_utc, updated_at_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    int(object_id),
                    title,
                    body,
                    image_path,
                    image_sha,
                    related_event_id,
                    int(bool(is_pinned)),
                    now,
                    now,
                ),
            )
            log_id = int(cur.lastrowid)
        return self.get(log_id) or {}

    def list_all(self, *, limit: int = 100) -> list[dict]:
        """跨物品的日志流（系统观测事件不在此列表，避免与用户日志混淆）。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT l.*, t.label AS object_label, oc.name_zh AS class_zh"
                " FROM user_logs l JOIN tracks t ON t.id=l.object_id"
                " LEFT JOIN object_classes oc ON oc.id=t.class_id"
                " WHERE l.deleted_at_utc IS NULL"
                " ORDER BY l.created_at_utc DESC, l.id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [self._view(dict(r)) for r in rows]

    def list(self, object_id: int, *, limit: int = 50, include_deleted: bool = False) -> list[dict]:
        where = "object_id=?" + ("" if include_deleted else " AND deleted_at_utc IS NULL")
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM user_logs WHERE {where} ORDER BY created_at_utc DESC, id DESC LIMIT ?",
                (int(object_id), int(limit)),
            ).fetchall()
        return [self._view(dict(r)) for r in rows]

    def get(self, log_id: int, *, include_deleted: bool = False) -> dict | None:
        row = self._raw(log_id)
        if row is None:
            return None
        if row["deleted_at_utc"] and not include_deleted:
            return None
        return self._view(row)

    def _raw(self, log_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM user_logs WHERE id=?", (int(log_id),)).fetchone()
        return dict(row) if row else None

    # ---------------- 修改/删除 ----------------
    def update(
        self,
        log_id: int,
        *,
        body: str | None = None,
        title: str | None = None,
        related_event_id: int | None = None,
        is_pinned: bool | None = None,
    ) -> dict | None:
        current = self.get(log_id)
        if current is None:
            raise KeyError("日志不存在")
        sets: list[str] = []
        params: list[Any] = []
        if body is not None:
            body = body.strip()
            if not body or len(body) > MAX_BODY_CHARS:
                raise ValueError("日志内容为空或过长")
            sets.append("body=?")
            params.append(body)
        if title is not None:
            title = title.strip() or None
            if title is not None and len(title) > MAX_TITLE_CHARS:
                raise ValueError("标题过长")
            sets.append("title=?")
            params.append(title)
        if related_event_id is not None:
            sets.append("related_event_id=?")
            params.append(int(related_event_id))
        if is_pinned is not None:
            sets.append("is_pinned=?")
            params.append(int(bool(is_pinned)))
        if not sets:
            return current
        sets.append("updated_at_utc=?")
        params.append(utc_now_iso())
        params.append(int(log_id))
        with self.db.connect() as conn:
            conn.execute(f"UPDATE user_logs SET {','.join(sets)} WHERE id=?", params)
        return self.get(log_id)

    def delete(self, log_id: int, *, hard: bool = False) -> bool:
        row = self._raw(log_id)
        if row is None:
            return False
        if hard:
            self._remove_image(row.get("image_path"))
            with self.db.connect() as conn:
                conn.execute("DELETE FROM user_logs WHERE id=?", (int(log_id),))
            return True
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE user_logs SET deleted_at_utc=?, updated_at_utc=? WHERE id=?",
                (utc_now_iso(), utc_now_iso(), int(log_id)),
            )
        return True

    # ---------------- 图片 ----------------
    def image_file(self, log_id: int) -> Path | None:
        row = self._raw(log_id)
        if row is None or not row.get("image_path"):
            return None
        path = Path(row["image_path"])
        if not path.is_absolute():
            path = self.data_dir / path
        return path if path.exists() else None

    def _save_image(self, object_id: int, data: bytes, ext: str) -> str:
        directory = self.logs_dir / str(object_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{uuid.uuid4().hex}.{ext}"
        path.write_bytes(data)
        return str(path)

    def _remove_image(self, image_path: str | None) -> None:
        if not image_path:
            return
        try:
            path = Path(image_path).resolve()
            root = self.logs_dir.resolve()
            if root in path.parents and path.exists():
                path.unlink()
        except OSError:
            pass

    @staticmethod
    def _detect_image_ext(data: bytes) -> str | None:
        if not data or len(data) > MAX_IMAGE_BYTES:
            return None
        for magic, ext in _ALLOWED_IMAGE_MAGIC.items():
            if data.startswith(magic):
                return ext
        return None

    def _view(self, row: dict) -> dict:
        has_image = bool(row.get("image_path"))
        row.pop("image_sha256", None)
        row.pop("image_path", None)  # 不向 API/前端暴露本地绝对路径
        row["has_image"] = has_image
        row["image_url"] = (
            f"/api/objects/{row['object_id']}/logs/{row['id']}/image" if has_image else None
        )
        row["is_pinned"] = bool(row.get("is_pinned"))
        row["is_deleted"] = bool(row.get("deleted_at_utc"))
        return row
