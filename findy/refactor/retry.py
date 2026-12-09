"""离线补识别（retry）：没网时先采集，网恢复后自动补齐记忆。

为什么需要
----------
用户要求"没网也在 Pi 上跑、持续记忆"。Pi 的采集/落盘本来就不依赖网络，
但语义识别走云端 VLM：断网时这些帧会被标成 failed，之后就永久跳过——
记忆出现空洞。

做法
----
* 定期扫描"该识别但没识别成功"的抓拍（failed / 待处理队列）；
* 先做**联网探测**（TCP 连云端 443，2 秒超时），不通就什么都不做（不烧钱、不刷日志）；
* 通就按时间从旧到新补处理，每次限量（默认 3 帧）、限频（默认 5 分钟一次）；
* 补处理时绕过"最小间隔闸门"（那是防实时刷屏的，补历史数据不适用）。

边界：只补识别，不改采集；失败会保留原状态等下次；限量为的是控制成本。
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 300.0
DEFAULT_MAX_PER_RUN = 3
PROBE_TARGETS = (("api.deepseek.com", 443), ("8.8.8.8", 53))


def network_available(timeout_s: float = 2.0) -> bool:
    """粗判能否连外网（任一目标可连即认为可用）。"""
    for host, port in PROBE_TARGETS:
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=timeout_s)
            return True
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return False


class RetryService:
    """补识别服务（后台线程，可手动触发一次）。"""

    def __init__(
        self, cfg: Any, db: Any, vision_pipeline: Any, identity_engine: Any = None
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.vision = vision_pipeline
        self.identity = identity_engine
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.attempts = 0
        self.successes = 0
        self.last_error: str | None = None
        self.last_run_at: float | None = None
        self.last_result: dict[str, Any] | None = None

    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(getattr(getattr(self.cfg, "vision", None), "retry_enabled", True))

    @property
    def max_per_run(self) -> int:
        return max(1, int(getattr(self.cfg.vision, "retry_max_per_run", DEFAULT_MAX_PER_RUN)))

    def due_captures(self, limit: int | None = None) -> list[int]:
        """待补识别的抓拍：识别失败，或排队但没处理完的。"""
        limit = limit or self.max_per_run
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM captures"
                " WHERE (processing_status IN ('failed') OR processing_status = 'v2_queued')"
                "   AND file_path IS NOT NULL AND file_path != ''"
                " ORDER BY id ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [int(r["id"]) for r in rows]

    def _drop_cleaned_images(self) -> int:
        """把"图片已被存储策略清理"的帧标记为 skipped，避免它们永久占着补识别队列。"""
        with self.db.connect() as conn:
            cur = conn.execute(
                "UPDATE captures SET processing_status='skipped', skip_reason='image_cleaned'"
                " WHERE processing_status IN ('failed','v2_queued')"
                "   AND (file_path IS NULL OR file_path='')"
            )
            return int(cur.rowcount or 0)

    def run(self, *, max_n: int | None = None, force: bool = False) -> dict[str, Any]:
        max_n = max(1, int(max_n or self.max_per_run))
        cleaned = self._drop_cleaned_images()
        if cleaned:
            log.info("补识别：跳过 %s 帧（图片已被清理）", cleaned)
        ids = self.due_captures(max_n)
        if not ids:
            result = {"ok": True, "due": 0, "processed": 0, "succeeded": 0}
            self.last_result = result
            return result
        if not force and not network_available():
            result = {"ok": True, "due": len(ids), "processed": 0, "succeeded": 0,
                      "skipped": "network_unavailable"}
            self.last_result = result
            return result

        processed = 0
        succeeded = 0
        for capture_id in ids:
            try:
                out = self.vision.process_capture(capture_id, bypass_gate=True)
            except Exception as exc:  # noqa: BLE001 - 单帧失败继续
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("补识别 %s 失败：%s", capture_id, exc)
                continue
            processed += 1
            self.attempts += 1
            if out.get("ok") and not out.get("skipped"):
                succeeded += 1
                self.successes += 1
        self.last_run_at = time.time()
        result = {
            "ok": True,
            "due": len(ids),
            "processed": processed,
            "succeeded": succeeded,
            "remaining": len(self.due_captures(1000)),
        }
        self.last_result = result
        if processed:
            log.info("补识别：处理 %s 帧，成功 %s", processed, succeeded)
        # 待确认过多时自动收敛（用户要求"零操作"：不该把误检堆给用户点）
        try:
            converged = self.converge_pending()
            if converged:
                result["converged"] = converged
        except Exception:  # noqa: BLE001
            log.warning("待确认自动收敛失败", exc_info=True)
        return result

    # ------------------------------------------------------------------
    def converge_pending(self, *, threshold: int = 80) -> dict[str, Any] | None:
        """待确认超过阈值时自动收敛：先清"肯定不是物品"，再同类归并。"""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) c FROM observations WHERE object_uid IS NULL"
                " AND identity_status IN ('unresolved','candidate','rejected')"
            ).fetchone()
        pending = int(row["c"] if row else 0)
        if pending < threshold or self.identity is None:
            return None
        dismissed = self.identity.dismiss_non_objects(limit=500)
        grouped = self.identity.group_identical_pending(min_group=2, limit=500)
        log.info(
            "待确认自动收敛：清理 %s、归并 %s 组",
            dismissed.get("dismissed"),
            grouped.get("objects_created"),
        )
        return {
            "pending_before": pending,
            "dismissed": dismissed.get("dismissed"),
            "groups_created": grouped.get("objects_created"),
        }

    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "running": self._thread is not None and self._thread.is_alive(),
            "due": len(self.due_captures(1000)),
            "max_per_run": self.max_per_run,
            "attempts": self.attempts,
            "successes": self.successes,
            "last_run_at": self.last_run_at,
            "last_result": self.last_result,
            "last_error": self.last_error,
        }

    def start(self, interval_s: float | None = None) -> None:
        if not self.enabled:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        interval = float(interval_s or getattr(self.cfg.vision, "retry_interval_seconds", DEFAULT_INTERVAL_S))
        self._stop.clear()

        def loop() -> None:
            # 首轮只等 20 秒：之前等满一个周期（300s），服务频繁重启时永远跑不到首轮，
            # 表现为 due 一直堆积、last_run_at 永远是 null。
            if self._stop.wait(20.0):
                return
            while True:
                try:
                    self.run()
                except Exception:  # noqa: BLE001
                    pass
                if self._stop.wait(interval):
                    return

        self._thread = threading.Thread(target=loop, name="retry", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None