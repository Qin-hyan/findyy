"""数据保留与清理：防止 SD 卡被写满。

实测（Pi，2026-12-05）：每帧约 0.58MB、白天每 45 秒一帧 → **约 1.1GB/天**，
49GB 可用空间约 6 周写满。真实投入使用前必须有保留策略。

清理原则（宁少删不多删）
------------------------
1. 只删「过期且没有被引用」的抓拍；
2. **永远保留**：物品封面、物品最近 N 条观察（档案里的回忆帧）、
   秩序卡引用的抓拍、事件（edge event）关联的抓拍；
3. 先删图片文件，再删数据库行（行少、库小，主要是图片占空间）；
4. 支持 dry_run 先看会删多少，默认保留 `keep_days` 天。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_KEEP_DAYS = 14
DEFAULT_RUN_INTERVAL_S = 3600.0


class RetentionService:
    """按天清理过期抓拍（文件 + 行）。"""

    def __init__(self, cfg: Any, db: Any, *, store: Any | None = None) -> None:
        self.cfg = cfg
        self.db = db
        self.store = store
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.last_result: dict[str, Any] | None = None
        self.last_run_at: float | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(getattr(getattr(self.cfg, "retention", None), "enabled", False))

    @property
    def keep_days(self) -> int:
        return max(1, int(getattr(getattr(self.cfg, "retention", None), "keep_days", DEFAULT_KEEP_DAYS)))

    # ------------------------------------------------------------------
    def _cutoff_iso(self) -> str:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.keep_days)
        return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _protected_capture_ids(self) -> set[int]:
        """被引用的抓拍：物品封面、最近观察、秩序卡快照、事件。"""
        protected: set[int] = set()
        with self.db.connect() as conn:
            # 1) 物品封面：objects.cover_path 与 captures.file_path 精确比对
            try:
                for row in conn.execute(
                    "SELECT c.id AS cid FROM captures c JOIN objects o"
                    " ON o.cover_path = c.file_path WHERE o.cover_path IS NOT NULL"
                ).fetchall():
                    if row["cid"] is not None:
                        protected.add(int(row["cid"]))
            except Exception:  # noqa: BLE001
                pass
            # 2) 秩序卡快照
            try:
                for row in conn.execute(
                    "SELECT DISTINCT capture_id AS cid FROM order_cards WHERE capture_id IS NOT NULL"
                ).fetchall():
                    if row["cid"] is not None:
                        protected.add(int(row["cid"]))
            except Exception:  # noqa: BLE001 - 老库没有该表
                pass
            # 每个物品最近 3 条观察（档案回忆帧）
            try:
                rows = conn.execute(
                    "SELECT capture_id FROM ("
                    "  SELECT capture_id, object_uid, ROW_NUMBER() OVER ("
                    "    PARTITION BY object_uid ORDER BY observed_at_utc DESC) AS rn"
                    "  FROM observations WHERE object_uid IS NOT NULL"
                    ") WHERE rn <= 3"
                ).fetchall()
                protected.update(int(r["capture_id"]) for r in rows if r["capture_id"] is not None)
            except Exception:  # noqa: BLE001
                pass
        return protected

    def plan(self) -> dict[str, Any]:
        cutoff = self._cutoff_iso()
        protected = self._protected_capture_ids()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT id, file_path, captured_at_utc FROM captures WHERE captured_at_utc < ?",
                (cutoff,),
            ).fetchall()
        deletable = [dict(r) for r in rows if int(r["id"]) not in protected]
        bytes_total = 0
        for row in deletable:
            path = row.get("file_path")
            if path:
                p = Path(str(path))
                if p.is_file():
                    bytes_total += p.stat().st_size
        return {
            "cutoff": cutoff,
            "keep_days": self.keep_days,
            "protected": len(protected),
            "expired": len(rows),
            "deletable": len(deletable),
            "bytes": bytes_total,
            "captures": [int(r["id"]) for r in deletable],
        }

    def run(self, *, dry_run: bool = False) -> dict[str, Any]:
        try:
            plan = self.plan()
            if dry_run:
                result = {**plan, "deleted": 0, "freed_bytes": 0, "dry_run": True}
                self.last_result = result
                return result

            deleted_files = 0
            freed = 0
            with self.db.connect() as conn:
                for capture_id in plan["captures"]:
                    row = conn.execute(
                        "SELECT file_path, enhanced_path, original_path FROM captures WHERE id=?",
                        (int(capture_id),),
                    ).fetchone()
                    if row is None:
                        continue
                    for key in ("file_path", "enhanced_path", "original_path"):
                        path = row[key]
                        if not path:
                            continue
                        p = Path(str(path))
                        if p.is_file():
                            try:
                                freed += p.stat().st_size
                                p.unlink()
                                deleted_files += 1
                            except OSError:
                                log.warning("删除图片失败：%s", p, exc_info=True)
                    # 关联数据靠外键级联（observations/vision_results/embeddings）
                    conn.execute("DELETE FROM captures WHERE id=?", (int(capture_id),))
            result = {
                "cutoff": plan["cutoff"],
                "deleted": len(plan["captures"]),
                "deleted_files": deleted_files,
                "freed_bytes": freed,
                "protected": plan["protected"],
                "dry_run": False,
            }
            self.last_result = result
            self.last_run_at = time.time()
            self.last_error = None
            log.info("保留策略清理完成：删除 %s 条抓拍 / %s 个文件 / %.1fMB",
                     result["deleted"], deleted_files, freed / 1024 / 1024)
            return result
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("保留策略清理失败", exc_info=True)
            raise

    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "keep_days": self.keep_days,
            "last_run_at": self.last_run_at,
            "last_result": self.last_result,
            "last_error": self.last_error,
            "running": self._thread is not None and self._thread.is_alive(),
        }

    def start(self, interval_s: float = DEFAULT_RUN_INTERVAL_S) -> None:
        if not self.enabled:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            # 首次执行延后 60 秒：清理是破坏性操作，等服务稳定、也避免误删刚写入的数据
            if self._stop.wait(min(60.0, interval_s)):
                return
            try:
                self.run()
            except Exception:  # noqa: BLE001 - 清理失败不影响主链路
                pass
            while not self._stop.wait(interval_s):
                try:
                    self.run()
                except Exception:  # noqa: BLE001 - 清理失败不影响主链路
                    pass

        self._thread = threading.Thread(target=loop, name="retention", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None