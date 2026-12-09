"""历史图片实验室：盘点 2 秒连续观察资产，并在隔离批次中做隐私/超分/VLM 预览。

约束：
- 不写入主 `captures`/`tracks`，不污染实时物品数据；
- 默认 preview（不调用云端）；cloud_vlm 必须 explicit authorize；
- 可暂停/恢复/断点续跑，结果落 `history_batch_items`。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from .config import Config
from .db import Database
from .privacy import PrivacyProcessor
from .superres import enhance_if_needed
from .util import parse_iso, utc_now_iso
from .vlm_capture import analyze_bytes, _pick

log = logging.getLogger(__name__)


@dataclass
class HistoryStats:
    root: str
    images: int
    json_sidecars: int
    total_bytes: int
    first_captured_at: str | None
    last_captured_at: str | None
    median_interval_seconds: float | None
    min_interval_seconds: float | None
    max_interval_seconds: float | None
    size_duplicate_groups: int
    size_duplicate_files: int
    sampled_resolutions: dict[str, int]
    sampled_corrupt: int
    sampled_images: int
    missing_timestamp: int
    note: str

    def to_dict(self) -> dict:
        return self.__dict__ | {"note": self.note}


class HistoryLab:
    def __init__(self, cfg: Config, db: Database, root: Path | None = None):
        self.cfg = cfg
        self.db = db
        self.root = root or (Path(cfg.data_dir) / "long_observe" / "2s")
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.privacy = PrivacyProcessor(cfg)
        self._scan_cache: tuple[float, HistoryStats] | None = None

    # ---------------- 盘点 ----------------
    def _files(self) -> list[Path]:
        if not self.root.exists():
            return []
        return sorted(p for p in self.root.rglob("*.jpg") if p.is_file())

    def scan(self, *, use_cache_seconds: float = 30.0) -> HistoryStats:
        if self._scan_cache and time.time() - self._scan_cache[0] < use_cache_seconds:
            return self._scan_cache[1]
        started = time.perf_counter()
        files = self._files()
        total = 0
        sizes: dict[int, int] = {}
        timestamps: list[datetime] = []
        missing = 0
        sidecars = 0
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            total += st.st_size
            sizes[st.st_size] = sizes.get(st.st_size, 0) + 1
            if p.with_suffix(".json").exists():
                sidecars += 1
            # 2s 记录的文件名就是可信 UTC 时间戳；不为 2.4 万文件逐个打开 JSON。
            stamp = p.stem.split("_")[0]
            try:
                dt = datetime.strptime(stamp, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
            except ValueError:
                dt = None
                missing += 1
            if dt is not None:
                timestamps.append(dt)
        timestamps.sort()
        intervals = [
            (timestamps[i] - timestamps[i - 1]).total_seconds()
            for i in range(1, len(timestamps))
        ]
        intervals = [v for v in intervals if v > 0]
        dup_sizes = {k: v for k, v in sizes.items() if v > 1}
        sample = files[: min(120, len(files))]
        resolutions: dict[str, int] = {}
        corrupt = 0
        for p in sample:
            try:
                with Image.open(p) as im:
                    key = f"{im.width}x{im.height}"
                    resolutions[key] = resolutions.get(key, 0) + 1
            except Exception:
                corrupt += 1
        intervals.sort()
        median = intervals[len(intervals) // 2] if intervals else None
        stats = HistoryStats(
            root=str(self.root),
            images=len(files),
            json_sidecars=sidecars,
            total_bytes=total,
            first_captured_at=timestamps[0].isoformat().replace("+00:00", "Z") if timestamps else None,
            last_captured_at=timestamps[-1].isoformat().replace("+00:00", "Z") if timestamps else None,
            median_interval_seconds=round(median, 2) if median is not None else None,
            min_interval_seconds=round(min(intervals), 2) if intervals else None,
            max_interval_seconds=round(max(intervals), 2) if intervals else None,
            size_duplicate_groups=len(dup_sizes),
            size_duplicate_files=sum(dup_sizes.values()),
            sampled_resolutions=resolutions,
            sampled_corrupt=corrupt,
            sampled_images=len(sample),
            missing_timestamp=missing,
            note=(
                "分辨率/损坏为前 120 张抽样；重复按文件字节大小分组，不是逐文件哈希；"
                f"扫描耗时 {int((time.perf_counter()-started)*1000)}ms"
            ),
        )
        self._scan_cache = (time.time(), stats)
        return stats

    # ---------------- 批次 ----------------
    def create_batch(
        self,
        *,
        name: str,
        time_from: str | None = None,
        time_to: str | None = None,
        limit: int = 20,
        concurrency: int = 1,
        mode: str = "preview",
        authorize_cloud: bool = False,
    ) -> dict:
        if mode not in {"preview", "mock_vlm", "cloud_vlm"}:
            raise ValueError("mode 只支持 preview/mock_vlm/cloud_vlm")
        if mode == "cloud_vlm" and not authorize_cloud:
            raise ValueError("cloud_vlm 必须显式 authorize_cloud=true")
        if mode == "cloud_vlm" and _pick(self.cfg) is None:
            raise ValueError("没有启用的 VLM Provider，不能建立 cloud_vlm 批次")
        limit = max(1, min(int(limit), 2000))
        concurrency = max(1, min(int(concurrency), 4))
        start = parse_iso(time_from) if time_from else None
        end = parse_iso(time_to) if time_to else None
        selected: list[tuple[Path, str | None]] = []
        for p in self._files():
            side = p.with_suffix(".json")
            ts = None
            if side.exists():
                try:
                    payload = json.loads(side.read_text(encoding="utf-8"))
                    ts = (payload.get("meta") or {}).get("captured_at_utc") or payload.get("saved_at_utc")
                except (OSError, ValueError):
                    ts = None
            dt = parse_iso(ts)
            if start and (dt is None or dt < start):
                continue
            if end and (dt is None or dt > end):
                continue
            selected.append((p, ts))
            if len(selected) >= limit:
                break
        if not selected:
            raise ValueError("筛选范围内没有历史图片")
        now = utc_now_iso()
        with self.db.connect() as conn:
            cur = conn.execute(
                "INSERT INTO history_batches(name, source_dir, time_from, time_to, limit_count,"
                " concurrency, mode, status, created_at_utc)"
                " VALUES (?,?,?,?,?,?,?, 'pending', ?)",
                (name[:120], str(self.root), time_from, time_to, len(selected), concurrency, mode, now),
            )
            batch_id = int(cur.lastrowid)
            for p, ts in selected:
                conn.execute(
                    "INSERT OR IGNORE INTO history_batch_items(batch_id, source_path, status,"
                    " result_json) VALUES (?,?, 'pending', ?)",
                    (batch_id, str(p), json.dumps({"captured_at": ts}, ensure_ascii=False)),
                )
        return self.batch(batch_id) or {}

    def batch(self, batch_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM history_batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                return None
            items = conn.execute(
                "SELECT * FROM history_batch_items WHERE batch_id=? ORDER BY id", (batch_id,)
            ).fetchall()
        return {**dict(row), "items": [dict(i) for i in items]}

    def list_batches(self, limit: int = 20) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM history_batches ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def pause(self, batch_id: int) -> dict | None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE history_batches SET status='paused' WHERE id=? AND status='running'",
                (batch_id,),
            )
        return self.batch(batch_id)

    def resume(self, batch_id: int) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM history_batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE history_batches SET status='running', finished_at_utc=NULL WHERE id=?",
                (batch_id,),
            )
        self._ensure_worker()
        return self.batch(batch_id)

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE history_batch_items SET status='pending' WHERE status='running'"
                )
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="findy-history-lab", daemon=True)
            self._thread.start()

    def _pending_batches(self) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM history_batches WHERE status IN ('pending','running') ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def _claim_items(self, batch_id: int, limit: int) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM history_batch_items WHERE batch_id=? AND status='pending'"
                " ORDER BY id LIMIT ?",
                (batch_id, int(limit)),
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            if ids:
                conn.execute(
                    "UPDATE history_batch_items SET status='running' WHERE id IN ("
                    + ",".join("?" * len(ids)) + ")",
                    ids,
                )
        return [dict(r) for r in rows]

    def _process_item(self, batch: dict, item: dict) -> dict:
        path = Path(item["source_path"])
        started = time.perf_counter()
        result: dict[str, Any] = {"source_path": str(path), "mode": batch["mode"]}
        if not path.exists():
            return {"status": "failed", "error": "图片不存在", "result": result}
        try:
            with Image.open(path) as im:
                image = im.convert("RGB")
        except Exception as exc:
            return {"status": "failed", "error": f"图片损坏: {exc}", "result": result}
        privacy = self.privacy.process(image, source_kind="esp32")
        result["privacy"] = privacy.metadata()
        if not privacy.passed:
            return {"status": "failed", "error": privacy.error or "隐私检测失败", "result": result,
                    "privacy_status": privacy.status}
        buf = io.BytesIO()
        privacy.image.save(buf, format="JPEG", quality=92)
        data = buf.getvalue()
        lab_dir = Path(self.cfg.data_dir) / "history_lab" / str(batch["id"])
        lab_dir.mkdir(parents=True, exist_ok=True)
        privacy_path = lab_dir / f"{item['id']}_privacy.jpg"
        privacy_path.write_bytes(data)
        result["privacy_image"] = str(privacy_path)
        enhanced, sr_meta = enhance_if_needed(
            data,
            enabled=self.cfg.superres.enabled,
            min_edge=self.cfg.superres.min_edge,
            blur_threshold=self.cfg.superres.blur_threshold,
            quality_flags=[],
            quality=self.cfg.superres.jpeg_quality,
            max_scale=self.cfg.superres.max_scale,
        )
        enhanced_path = lab_dir / f"{item['id']}_enhanced.jpg"
        enhanced_path.write_bytes(enhanced)
        result["enhanced_image"] = str(enhanced_path)
        result["original_image"] = str(path)
        result["superres"] = sr_meta
        if batch["mode"] == "preview":
            result["recognition"] = {"ok": None, "status": "preview_only"}
        elif batch["mode"] == "mock_vlm":
            result["recognition"] = {
                "ok": True,
                "provider": "mock",
                "model_id": "mock-vlm",
                "detections": [
                    {
                        "category": "历史预览物品",
                        "bbox_norm": [0.1, 0.1, 0.3, 0.3],
                        "description": "mock，不代表真实识别",
                    }
                ],
                "mock": True,
            }
        else:
            result["recognition"] = analyze_bytes(enhanced, self.cfg)
        result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        return {
            "status": "done" if result.get("recognition", {}).get("ok") is not False else "failed",
            "error": result.get("recognition", {}).get("error"),
            "result": result,
            "privacy_status": privacy.status,
            "superres_method": sr_meta.get("method"),
        }

    def _update_counts(self, batch_id: int) -> dict | None:
        with self.db.connect() as conn:
            counts = {
                str(r["status"]): int(r["n"])
                for r in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM history_batch_items"
                    " WHERE batch_id=? GROUP BY status",
                    (batch_id,),
                ).fetchall()
            }
            processed = sum(counts.get(k, 0) for k in ("done", "failed", "skipped"))
            conn.execute(
                "UPDATE history_batches SET processed=?, succeeded=?, failed=?, skipped=?"
                " WHERE id=?",
                (
                    processed,
                    counts.get("done", 0),
                    counts.get("failed", 0),
                    counts.get("skipped", 0),
                    batch_id,
                ),
            )
        return self.batch(batch_id)

    def _loop(self) -> None:
        while not self._stop.is_set():
            batches = self._pending_batches()
            if not batches:
                self._stop.wait(1.0)
                continue
            for batch in batches:
                batch_id = int(batch["id"])
                if batch["status"] == "pending":
                    with self.db.connect() as conn:
                        conn.execute(
                            "UPDATE history_batches SET status='running', started_at_utc=?"
                            " WHERE id=?",
                            (utc_now_iso(), batch_id),
                        )
                items = self._claim_items(batch_id, int(batch["concurrency"]) * 2)
                if not items:
                    final = self._update_counts(batch_id)
                    if final and final["status"] == "running":
                        with self.db.connect() as conn:
                            conn.execute(
                                "UPDATE history_batches SET status='done', finished_at_utc=?"
                                " WHERE id=?",
                                (utc_now_iso(), batch_id),
                            )
                    continue
                with ThreadPoolExecutor(max_workers=int(batch["concurrency"])) as pool:
                    futures = [pool.submit(self._process_item, batch, item) for item in items]
                    for item, future in zip(items, futures):
                        try:
                            out = future.result()
                        except Exception as exc:
                            out = {"status": "failed", "error": f"{type(exc).__name__}: {exc}", "result": {}}
                        with self.db.connect() as conn:
                            conn.execute(
                                "UPDATE history_batch_items SET status=?, privacy_status=?,"
                                " superres_method=?, error=?, result_json=?, processed_at_utc=?"
                                " WHERE id=?",
                                (
                                    out["status"], out.get("privacy_status"),
                                    out.get("superres_method"), out.get("error"),
                                    json.dumps(out.get("result") or {}, ensure_ascii=False),
                                    utc_now_iso(), int(item["id"]),
                                ),
                            )
                self._update_counts(batch_id)
            self._stop.wait(0.5)
        self._thread = None

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=15)
