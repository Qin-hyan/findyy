"""本地备份与恢复（物品档案 / 用户日志 / 位置记忆）。

原则：
- 备份是 SQLite 在线备份（`sqlite3.Connection.backup`），运行中也可安全创建；
- 默认包含：数据库 + `user_logs/` + `object_covers/` + `memory_fifo/`（位置学习 ROI 副本）；
- 不包含原始抓拍大图（`images/`/`crops/`），避免备份无限膨胀；原始证据仍在本机；
- 每个备份目录必须有 `manifest.json`，恢复/清理只接受带本模块标记的目录；
- 恢复前自动创建安全备份；恢复是显式操作，不做隐式覆盖。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKUP_PREFIX = "findy_backup_"
MANIFEST_NAME = "manifest.json"
MANIFEST_KIND = "findy_local_backup_v1"
DEFAULT_KEEP = 5
INCLUDE_DIRS = ("user_logs", "object_covers", "memory_fifo")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class BackupError(RuntimeError):
    pass


class BackupManager:
    def __init__(
        self,
        db_path: str | Path,
        data_dir: str | Path,
        backup_dir: str | Path | None = None,
        *,
        keep: int = DEFAULT_KEEP,
    ):
        self.db_path = Path(db_path)
        self.data_dir = Path(data_dir)
        self.backup_dir = Path(backup_dir) if backup_dir else self.data_dir / "backups"
        self.keep = max(1, int(keep))

    # ---------------- 创建 ----------------
    def create(self, label: str | None = None, include_memory: bool = True) -> dict[str, Any]:
        if not self.db_path.exists():
            raise BackupError(f"数据库不存在: {self.db_path}")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = _utc_stamp()
        name = f"{BACKUP_PREFIX}{stamp}" + (f"_{_safe_label(label)}" if label else "")
        target = self.backup_dir / name
        if target.exists():
            raise BackupError(f"备份目录已存在: {target}")
        target.mkdir(parents=True)
        try:
            db_copy = target / "findy.sqlite"
            src = sqlite3.connect(str(self.db_path))
            dst = sqlite3.connect(str(db_copy))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            included: dict[str, int] = {}
            for dirname in INCLUDE_DIRS:
                if dirname == "memory_fifo" and not include_memory:
                    continue
                src_dir = self.data_dir / dirname
                if not src_dir.exists():
                    continue
                dst_dir = target / dirname
                shutil.copytree(src_dir, dst_dir)
                included[dirname] = sum(1 for p in dst_dir.rglob("*") if p.is_file())
            manifest = {
                "kind": MANIFEST_KIND,
                "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "label": label,
                "db_sha256": _sha256(db_copy),
                "db_bytes": db_copy.stat().st_size,
                "included_dirs": included,
                "source_db": str(self.db_path),
                "note": "不含原始抓拍 images/crops；恢复前请停止服务并自动创建安全备份",
            }
            (target / MANIFEST_NAME).write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        self.prune()
        return {"path": str(target), "manifest": manifest}

    # ---------------- 列表/校验 ----------------
    def list(self) -> list[dict[str, Any]]:
        if not self.backup_dir.exists():
            return []
        items = []
        for path in sorted(self.backup_dir.glob(f"{BACKUP_PREFIX}*"), reverse=True):
            manifest = self._read_manifest(path)
            if manifest is None:
                continue
            items.append({"path": str(path), "name": path.name, **manifest})
        return items

    def verify(self, backup: str | Path) -> dict[str, Any]:
        path = Path(backup)
        manifest = self._read_manifest(path)
        if manifest is None:
            raise BackupError("不是本模块创建的备份（缺少有效 manifest.json）")
        db = path / "findy.sqlite"
        if not db.exists():
            raise BackupError("备份缺少 findy.sqlite")
        if manifest.get("db_sha256") and _sha256(db) != manifest["db_sha256"]:
            raise BackupError("数据库校验失败（sha256 不一致）")
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            counts = {
                table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("tracks", "user_logs", "memory_events")
            }
        finally:
            con.close()
        if integrity != "ok":
            raise BackupError(f"SQLite integrity_check 失败: {integrity}")
        return {"ok": True, "path": str(path), "integrity": integrity, "counts": counts}

    # ---------------- 恢复 ----------------
    def restore(self, backup: str | Path, *, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise BackupError("恢复是覆盖操作，必须显式传 confirm=True")
        path = Path(backup)
        self.verify(path)
        safety = self.create(label="before_restore")
        target_db = self.db_path
        target_db.parent.mkdir(parents=True, exist_ok=True)
        # 用 SQLite backup API 写回目标库，避免旧 WAL/SHM 把恢复结果再次回放
        src = sqlite3.connect(f"file:{(path / 'findy.sqlite').as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(str(target_db))
        try:
            src.backup(dst)
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dst.commit()
        finally:
            dst.close()
            src.close()
        for dirname in INCLUDE_DIRS:
            src_dir = path / dirname
            if not src_dir.exists():
                continue
            dst_dir = self.data_dir / dirname
            if dst_dir.exists():
                shutil.rmtree(dst_dir)
            shutil.copytree(src_dir, dst_dir)
        return {
            "ok": True,
            "restored_from": str(path),
            "safety_backup": safety["path"],
            "db": str(target_db),
        }

    # ---------------- 清理 ----------------
    def prune(self) -> list[str]:
        entries = self.list()
        removed: list[str] = []
        for entry in entries[self.keep :]:
            path = Path(entry["path"])
            if not self._is_owned(path):
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed.append(str(path))
        return removed

    # ---------------- 内部 ----------------
    def _read_manifest(self, path: Path) -> dict[str, Any] | None:
        manifest_path = path / MANIFEST_NAME
        if not path.is_dir() or not manifest_path.exists():
            return None
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if data.get("kind") == MANIFEST_KIND else None

    def _is_owned(self, path: Path) -> bool:
        return path.parent.resolve() == self.backup_dir.resolve() and path.name.startswith(
            BACKUP_PREFIX
        )


def _safe_label(label: str | None) -> str:
    if not label:
        return ""
    cleaned = "".join(ch for ch in label if ch.isalnum() or ch in "-_")[:32]
    return cleaned or ""


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Findy 本地备份/校验/恢复（默认 data/）")
    parser.add_argument("--db", default="data/findy.sqlite")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--backup-dir", default=None)
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("--label", default=None)
    create.add_argument("--no-memory", action="store_true")
    sub.add_parser("list")
    verify = sub.add_parser("verify")
    verify.add_argument("path")
    restore = sub.add_parser("restore")
    restore.add_argument("path")
    restore.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)
    manager = BackupManager(args.db, args.data_dir, args.backup_dir, keep=args.keep)
    try:
        if args.command == "create":
            result = manager.create(label=args.label, include_memory=not args.no_memory)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "list":
            print(json.dumps(manager.list(), ensure_ascii=False, indent=2))
        elif args.command == "verify":
            print(json.dumps(manager.verify(args.path), ensure_ascii=False, indent=2))
        elif args.command == "restore":
            print(
                json.dumps(
                    manager.restore(args.path, confirm=args.yes), ensure_ascii=False, indent=2
                )
            )
    except BackupError as exc:
        print(f"备份错误: {exc}", file=__import__("sys").stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
