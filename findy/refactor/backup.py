"""每日数据库备份：SD 卡损坏/掉电时不至于把全部记忆丢光。

做法
----
* 用 SQLite 官方 backup API 做**一致性快照**（服务运行中也能安全备份）；
* 写到 `data/backups/findy-YYYYMMDD-HHMMSS.sqlite`；
* 只保留最近 `keep` 份，自动删旧；
* 不传云端、不加密（本机文件，权限 600）。
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_KEEP = 7
DEFAULT_INTERVAL_S = 6 * 3600.0


class BackupService:
    def __init__(self, cfg: Any, db: Any) -> None:
        self.cfg = cfg
        self.db = db
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.last_path: str | None = None
        self.last_at: float | None = None
        self.last_error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(getattr(getattr(self.cfg, "backup", None), "enabled", False))

    @property
    def keep(self) -> int:
        return max(1, int(getattr(getattr(self.cfg, "backup", None), "keep", DEFAULT_KEEP)))

    def backup_dir(self) -> Path:
        raw = getattr(getattr(self.cfg, "backup", None), "dir", "")
        base = Path(str(raw)) if raw else Path(str(self.cfg.app.data_dir)) / "backups"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def run(self) -> dict[str, Any]:
        source = Path(str(self.cfg.app.db_path))
        if not source.is_file():
            raise RuntimeError(f"数据库不存在：{source}")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = self.backup_dir() / f"findy-{stamp}.sqlite"
        try:
            with sqlite3.connect(str(source)) as src, sqlite3.connect(str(target)) as dst:
                src.backup(dst)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            pruned = self._prune()
            self.last_path = str(target)
            self.last_at = time.time()
            self.last_error = None
            return {
                "ok": True,
                "path": str(target),
                "size": target.stat().st_size,
                "pruned": pruned,
            }
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("备份失败", exc_info=True)
            raise

    def _prune(self) -> list[str]:
        files = sorted(self.backup_dir().glob("findy-*.sqlite"), key=lambda p: p.name, reverse=True)
        removed: list[str] = []
        for path in files[self.keep :]:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                log.warning("删除旧备份失败：%s", path, exc_info=True)
        return removed

    def status(self) -> dict[str, Any]:
        files = sorted(self.backup_dir().glob("findy-*.sqlite"), key=lambda p: p.name, reverse=True)
        return {
            "enabled": self.enabled,
            "keep": self.keep,
            "dir": str(self.backup_dir()),
            "count": len(files),
            "latest": files[0].name if files else None,
            "last_path": self.last_path,
            "last_error": self.last_error,
            "running": self._thread is not None and self._thread.is_alive(),
        }

    def start(self, interval_s: float = DEFAULT_INTERVAL_S) -> None:
        if not self.enabled:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            # 启动后先跑一次：服务频繁重启时，纯"等一个周期"会永远等不到执行
            try:
                self.run()
            except Exception:  # noqa: BLE001
                pass
            while not self._stop.wait(interval_s):
                try:
                    self.run()
                except Exception:  # noqa: BLE001
                    pass

        self._thread = threading.Thread(target=loop, name="backup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None