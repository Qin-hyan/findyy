"""存储策略执行器（用户 2026-12-09 规则）。

规则（优先级从高到低）
----------------------
1. **每件物品的第一张截图永不删除**（首次记录的证据，找物时最有说服力）；
2. 每台相机只保留最新的 N 张**完整画面**（默认 1），旧的只删图片文件、保留数据库记录；
3. 物品截图长期保存；**只有当数据目录超过容量上限（默认 20GB）时**才开始删最老的截图；
4. 数据库记录永不删除（记录比图片重要，图没了记录仍在，UI 显示"图片已清理"）。

为什么这样设计
--------------
找物是核心：用户要的是"这在哪、什么时候、有证据"。证据里最有价值的是**第一张**
（第一次记住它长什么样）和**最近几张**；中间过程的画面价值低、占空间大。
所以：完整画面只留最新，物品截图保留首张+近期，容量超了才动"最老的中间截图"。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 3600.0


class StoragePolicy:
    """按规则清理图片文件（不删数据库记录）。"""

    def __init__(self, cfg: Any, db: Any) -> None:
        self.cfg = cfg
        self.db = db
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.last_result: dict[str, Any] | None = None
        self.last_run_at: float | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(getattr(getattr(self.cfg, "retention", None), "enabled", True))

    @property
    def keep_latest_full(self) -> int:
        return max(1, int(getattr(getattr(self.cfg, "retention", None), "keep_latest_full_frames", 1)))

    @property
    def max_total_bytes(self) -> int:
        gb = float(getattr(getattr(self.cfg, "retention", None), "max_total_gb", 20.0))
        return int(max(0.001, gb) * 1024**3)

    # ------------------------------------------------------------------
    def _data_dir(self) -> Path:
        path = Path(str(self.cfg.app.data_dir))
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        return path

    def _protected_full_frames(self) -> set[int]:
        """需要保留完整画面的抓拍 id：每件物品最新观察的帧 + 秩序卡快照。

        物品详情的大图来自 capture 全帧；如果全删了，点开老物品就看不到证据图，
        直接违背"找物要能看到证据"。所以每件物品**最近一次**的帧必须留。
        """
        keep: set[int] = set()
        with self.db.connect() as conn:
            try:
                # 每件物品：首次 + 最近 3 次观察对应的帧（档案里的"回忆帧"要用）
                rows = conn.execute(
                    "SELECT capture_id FROM observations o"
                    " WHERE o.object_uid IS NOT NULL AND o.capture_id IS NOT NULL AND ("
                    "   o.observed_at_utc = (SELECT MIN(o2.observed_at_utc) FROM observations o2"
                    "      WHERE o2.object_uid = o.object_uid)"
                    "   OR o.observation_uid IN ("
                    "      SELECT observation_uid FROM ("
                    "        SELECT observation_uid, ROW_NUMBER() OVER ("
                    "          PARTITION BY object_uid ORDER BY observed_at_utc DESC) rn"
                    "        FROM observations WHERE object_uid IS NOT NULL) WHERE rn <= 3)"
                    " )"
                ).fetchall()
                keep.update(int(r["capture_id"]) for r in rows if r["capture_id"] is not None)
            except Exception:  # noqa: BLE001
                log.warning("读取物品最新帧失败", exc_info=True)
            try:
                for row in conn.execute(
                    "SELECT capture_id FROM order_cards WHERE capture_id IS NOT NULL"
                ).fetchall():
                    keep.add(int(row["capture_id"]))
            except Exception:  # noqa: BLE001 - 老库没有该表
                pass
        return keep

    def _protected_crops(self) -> set[str]:
        """永不删除的截图：每件 ACTIVE 物品的第一张 + 最近 3 张 + 秩序卡引用。"""
        protected: set[str] = set()
        with self.db.connect() as conn:
            try:
                rows = conn.execute(
                    "SELECT image_path FROM observations o"
                    " WHERE o.object_uid IS NOT NULL AND o.image_path IS NOT NULL AND ("
                    "   o.observed_at_utc = (SELECT MIN(o2.observed_at_utc) FROM observations o2"
                    "      WHERE o2.object_uid = o.object_uid)"
                    "   OR o.observation_uid IN ("
                    "      SELECT observation_uid FROM ("
                    "        SELECT observation_uid, ROW_NUMBER() OVER ("
                    "          PARTITION BY object_uid ORDER BY observed_at_utc DESC) rn"
                    "        FROM observations WHERE object_uid IS NOT NULL) WHERE rn <= 3)"
                    " )"
                ).fetchall()
                protected.update(str(r["image_path"]) for r in rows if r["image_path"])
            except Exception:  # noqa: BLE001
                log.warning("读取受保护截图失败", exc_info=True)
            # 手动录入的物品：封面也算第一张
            try:
                for row in conn.execute(
                    "SELECT cover_path FROM objects WHERE cover_path IS NOT NULL"
                ).fetchall():
                    protected.add(str(row["cover_path"]))
            except Exception:  # noqa: BLE001
                pass
        return protected

    # ------------------------------------------------------------------
    def plan(self) -> dict[str, Any]:
        """只预演、不删除（兼容 /maintenance/retention/plan 接口）。"""
        return self.run(dry_run=True)

    def run(self, *, dry_run: bool = False) -> dict[str, Any]:
        try:
            data_dir = self._data_dir()
            protected = self._protected_crops()
            freed = 0
            deleted_full = 0
            deleted_crop = 0
            kept_full: set[str] = set()

            # ---- 1) 完整画面：每台相机只留最新 N 张 ----
            protected_frames = self._protected_full_frames()
            with self.db.connect() as conn:
                cameras = [
                    int(r["camera_id"])
                    for r in conn.execute(
                        "SELECT DISTINCT camera_id FROM captures WHERE camera_id IS NOT NULL"
                    ).fetchall()
                ]
                for camera_id in cameras:
                    rows = conn.execute(
                        "SELECT id, file_path FROM captures WHERE camera_id=?"
                        " AND file_path IS NOT NULL ORDER BY id DESC",
                        (camera_id,),
                    ).fetchall()
                    for idx, row in enumerate(rows):
                        path = Path(str(row["file_path"]))
                        if idx < self.keep_latest_full or int(row["id"]) in protected_frames:
                            kept_full.add(str(path))
                            continue
                        if not path.is_file():
                            continue
                        if dry_run:
                            freed += path.stat().st_size
                        else:
                            try:
                                freed += path.stat().st_size
                                path.unlink()
                                conn.execute(
                                    # file_path 是 NOT NULL，用空串表示"图片已清理"
                                    "UPDATE captures SET file_path='' WHERE id=?", (int(row["id"]),)
                                )
                            except OSError:
                                log.warning("删除旧完整画面失败：%s", path, exc_info=True)
                                continue
                        deleted_full += 1

            # ---- 2) 容量超限才删最老的普通截图 ----
            def dir_size() -> int:
                total = 0
                for p in data_dir.rglob("*"):
                    try:
                        if p.is_file():
                            total += p.stat().st_size
                    except OSError:
                        continue
                return total

            total = dir_size()
            deleted_crop = 0
            if total > self.max_total_bytes:
                with self.db.connect() as conn:
                    crop_rows = conn.execute(
                        "SELECT observation_uid, image_path, observed_at_utc FROM observations"
                        " WHERE image_path IS NOT NULL ORDER BY COALESCE(observed_at_utc,'') ASC"
                    ).fetchall()
                for row in crop_rows:
                    if total <= self.max_total_bytes * 0.9:
                        break
                    path = Path(str(row["image_path"]))
                    if str(path) in protected or not path.is_file():
                        continue
                    if dry_run:
                        total -= path.stat().st_size
                        freed += path.stat().st_size
                    else:
                        try:
                            size = path.stat().st_size
                            path.unlink()
                            total -= size
                            freed += size
                        except OSError:
                            continue
                    deleted_crop += 1

            result = {
                "ok": True,
                "dry_run": dry_run,
                "deleted_full_frames": deleted_full,
                "deleted_crops": deleted_crop,
                "freed_bytes": freed,
                "protected_crops": len(protected),
                "kept_full_frames": len(kept_full),
                "total_bytes": total if not dry_run else dir_size(),
                "cap_bytes": self.max_total_bytes,
            }
            self.last_result = result
            self.last_run_at = time.time()
            self.last_error = None
            if not dry_run and (deleted_full or deleted_crop):
                log.info(
                    "存储策略执行：删完整画面 %s、截图 %s、释放 %.1fMB",
                    deleted_full, deleted_crop, freed / 1024 / 1024,
                )
            return result
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("存储策略执行失败", exc_info=True)
            raise

    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "keep_latest_full_frames": self.keep_latest_full,
            "max_total_gb": round(self.max_total_bytes / 1024**3, 2),
            "last_run_at": self.last_run_at,
            "last_result": self.last_result,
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
            # 启动 60 秒后再执行，避免服务刚起来就动文件
            if self._stop.wait(min(60.0, interval_s)):
                return
            while True:
                try:
                    self.run()
                except Exception:  # noqa: BLE001
                    pass
                if self._stop.wait(interval_s):
                    return

        self._thread = threading.Thread(target=loop, name="storage-policy", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None