"""位置学习循环存储（阶段 B）。

设计见 docs/design/position_memory.md。

职责：
- 用户可控的“位置学习存储额度”（不是运行内存）；
- 以 FIFO 淘汰**位置学习样本**（position_samples）及其归本模块所有的 ROI 副本；
- 永不淘汰物品档案、用户日志/日志图片、每件物品最后一次确认证据、最小长期状态摘要；
- 使用量与习惯统计始终基于**当前保留样本**实时计算。

注意：本模块不负责识别/身份关联；样本只由“已确认观测”写入（pipeline 调用）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .config import Config
from .db import Database
from .util import parse_iso, utc_now_iso

ROW_OVERHEAD_BYTES = 256
MIN_STORAGE_BYTES = 4096  # 内部下限（4KB）；网页设置页按 MB 校验，防止误设 0 清空
MAX_STORAGE_BYTES = 64 * 1024 * 1024 * 1024  # 64 GB 上限保护


class PositionMemoryStore:
    """位置学习循环存储；统计与 FIFO 可独立于识别流程测试。"""

    def __init__(self, db: Database, data_dir: str | Path, cfg: Config | None = None):
        self.db = db
        self.data_dir = Path(data_dir)
        self.cfg = cfg

    # ---------------- 目录/配置 ----------------
    @property
    def fifo_dir(self) -> Path:
        return self.data_dir / "memory_fifo"

    def _default_max_bytes(self) -> int:
        if self.cfg is not None:
            return int(self.cfg.memory.default_storage_bytes)
        return 268435456

    def _warning_threshold(self) -> float:
        if self.cfg is not None:
            return float(self.cfg.memory.warning_threshold)
        return 0.9

    def ensure_config(self) -> None:
        now = utc_now_iso()
        default = max(MIN_STORAGE_BYTES, self._default_max_bytes())
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO memory_storage_config(id, max_storage_bytes,"
                " default_storage_bytes, warning_threshold, eviction_policy, updated_at_utc)"
                " VALUES (1,?,?,?,?,?)",
                (default, default, self._warning_threshold(), "FIFO", now),
            )

    def storage_config(self) -> dict[str, Any]:
        self.ensure_config()
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM memory_storage_config WHERE id=1").fetchone()
        max_bytes = int(row["max_storage_bytes"])
        used = self.usage_bytes()
        remaining = max(0, max_bytes - used)
        percent = (used / max_bytes) if max_bytes else 0.0
        sample_count = self.sample_count()
        return {
            "max_storage_bytes": max_bytes,
            "default_storage_bytes": int(row["default_storage_bytes"]),
            "used_storage_bytes": used,
            "remaining_storage_bytes": remaining,
            "percent_used": round(percent, 4),
            "warning_threshold": float(row["warning_threshold"]),
            "warning": percent >= float(row["warning_threshold"]) or used > max_bytes,
            "over_quota": used > max_bytes,
            "eviction_policy": row["eviction_policy"],
            "sample_count": sample_count,
            "updated_at_utc": row["updated_at_utc"],
        }

    def set_max_storage_bytes(self, value: int) -> dict[str, Any]:
        value = int(value)
        if value < MIN_STORAGE_BYTES or value > MAX_STORAGE_BYTES:
            raise ValueError(
                f"存储额度必须在 {MIN_STORAGE_BYTES} ~ {MAX_STORAGE_BYTES} 字节之间"
            )
        self.ensure_config()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE memory_storage_config SET max_storage_bytes=?, updated_at_utc=? WHERE id=1",
                (value, utc_now_iso()),
            )
        evicted = self.enforce_quota()
        result = self.storage_config()
        result["last_eviction"] = evicted
        return result

    # ---------------- 使用量 ----------------
    def usage_bytes(self) -> int:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(image_bytes + feature_bytes + ?), 0) AS n FROM position_samples",
                (ROW_OVERHEAD_BYTES,),
            ).fetchone()
        return int(row["n"])

    def sample_count(self) -> int:
        with self.db.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM position_samples").fetchone()
        return int(row["n"])

    # ---------------- 写入样本 ----------------
    def record_sample(
        self,
        *,
        object_id: int,
        detection_id: int | None,
        capture_id: int | None,
        region_id: int | None,
        region_name: str | None,
        observed_at_utc: str | None,
        roi_image: bytes | None = None,
        feature_bytes: int = 0,
        protected: bool = True,
    ) -> int:
        """写入一条位置学习样本，并把同物品的旧样本取消 protected。

        roi_image 会复制到 data/memory_fifo/（本模块拥有），FIFO 淘汰时删除。
        """
        self.ensure_config()
        image_bytes = 0
        roi_path: str | None = None
        if roi_image:
            self.fifo_dir.mkdir(parents=True, exist_ok=True)
            path = self.fifo_dir / f"{uuid.uuid4().hex}.jpg"
            path.write_bytes(roi_image)
            roi_path = str(path)
            image_bytes = len(roi_image)
        now = utc_now_iso()
        with self.db.connect() as conn:
            if protected:
                conn.execute(
                    "UPDATE position_samples SET protected=0 WHERE object_id=?", (int(object_id),)
                )
            cur = conn.execute(
                "INSERT INTO position_samples(object_id, detection_id, capture_id, roi_path,"
                " image_bytes, feature_bytes, region_id, region_name, observed_at_utc,"
                " created_at_utc, protected, pinned)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    int(object_id),
                    detection_id,
                    capture_id,
                    roi_path,
                    image_bytes,
                    int(feature_bytes),
                    region_id,
                    region_name,
                    observed_at_utc,
                    now,
                    int(bool(protected)),
                ),
            )
            sample_id = int(cur.lastrowid)
        self.enforce_quota()
        return sample_id

    # ---------------- FIFO 淘汰 ----------------
    def enforce_quota(self) -> dict[str, Any]:
        """按 FIFO 淘汰未保护样本；单条超额时保留并标记 over_quota，不死循环。"""
        if self.cfg is not None and not self.cfg.memory.fifo_enabled:
            return {"evicted": 0, "evicted_sample_ids": [], "over_quota": False, "disabled": True}
        self.ensure_config()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT max_storage_bytes FROM memory_storage_config WHERE id=1"
            ).fetchone()
        max_bytes = int(row["max_storage_bytes"])
        evicted_ids: list[int] = []
        removed_orphans = 0
        used = self.usage_bytes()
        for _ in range(10000):
            if used <= max_bytes:
                break
            with self.db.connect() as conn:
                victim = conn.execute(
                    "SELECT id, roi_path, image_bytes, feature_bytes FROM position_samples"
                    " WHERE protected=0 AND pinned=0"
                    " ORDER BY COALESCE(observed_at_utc, created_at_utc) ASC, id ASC LIMIT 1"
                ).fetchone()
            if victim is None:
                break
            removed_orphans += self._remove_owned_roi(victim["roi_path"])
            with self.db.connect() as conn:
                conn.execute("DELETE FROM position_samples WHERE id=?", (victim["id"],))
            used -= int(victim["image_bytes"] or 0) + int(victim["feature_bytes"] or 0) + ROW_OVERHEAD_BYTES
            evicted_ids.append(int(victim["id"]))
        return {
            "evicted": len(evicted_ids),
            "evicted_sample_ids": evicted_ids,
            "removed_roi_files": removed_orphans,
            "used_storage_bytes": max(0, used),
            "over_quota": used > max_bytes,
        }

    def _remove_owned_roi(self, roi_path: str | None) -> int:
        """只删除 memory_fifo 下、由本模块拥有的 ROI 文件。"""
        if not roi_path:
            return 0
        try:
            path = Path(roi_path).resolve()
            fifo_root = self.fifo_dir.resolve()
            if fifo_root not in path.parents:
                return 0
            if path.exists():
                path.unlink()
                return 1
        except OSError:
            return 0
        return 0

    # ---------------- 习惯统计（基于当前保留样本） ----------------
    def stats(self, object_id: int | None = None) -> dict[str, Any]:
        params: list[Any] = []
        where = ""
        if object_id is not None:
            where = " WHERE object_id=?"
            params.append(int(object_id))
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT id, object_id, region_id, region_name, observed_at_utc, created_at_utc"
                " FROM position_samples" + where + " ORDER BY COALESCE(observed_at_utc, created_at_utc) ASC, id ASC",
                params,
            ).fetchall()
        tz = self.cfg.app.tz if self.cfg is not None else "Asia/Shanghai"
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(tz)
        region_counts: dict[str, int] = {}
        hour_counts: dict[int, int] = {}
        transitions = 0
        last_region: int | None = None
        ordered_times: list[str] = []
        for row in rows:
            region = row["region_name"] or "未分区"
            region_counts[region] = region_counts.get(region, 0) + 1
            iso = row["observed_at_utc"] or row["created_at_utc"]
            dt = parse_iso(iso)
            if dt is not None:
                ordered_times.append(iso)
                hour_counts[dt.astimezone(zone).hour] = hour_counts.get(dt.astimezone(zone).hour, 0) + 1
            rid = row["region_id"]
            if last_region is not None and rid is not None and rid != last_region:
                transitions += 1
            if rid is not None:
                last_region = rid
        common_region = (
            max(region_counts.items(), key=lambda kv: kv[1])[0] if region_counts else None
        )
        intervals = self.interval_stats(object_id)
        total = len(rows)
        return {
            "object_id": object_id,
            "sample_count": total,
            "insufficient_samples": total < 5,
            "region_counts": region_counts,
            "common_region": common_region,
            "hour_counts": {str(k): v for k, v in sorted(hour_counts.items())},
            "region_transitions": transitions,
            "first_sample_at": ordered_times[0] if ordered_times else None,
            "last_sample_at": ordered_times[-1] if ordered_times else None,
            "move_intervals": intervals,
            "based_on": "current_retained_samples",
        }

    def interval_stats(self, object_id: int | None = None) -> dict[str, Any]:
        """移动间隔统计来自 memory_events（不受 FIFO 影响，保留完整确认移动摘要）。"""
        where = ""
        params: list[Any] = []
        if object_id is not None:
            where = " WHERE object_id=?"
            params.append(int(object_id))
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT gap_days FROM memory_events" + where + " AND gap_days IS NOT NULL"
                if where
                else "SELECT gap_days FROM memory_events WHERE gap_days IS NOT NULL",
                params,
            ).fetchall()
        gaps = [float(r["gap_days"]) for r in rows]
        if not gaps:
            return {"count": 0, "median_days": None, "max_days": None}
        gaps.sort()
        mid = len(gaps) // 2
        median = gaps[mid] if len(gaps) % 2 else (gaps[mid - 1] + gaps[mid]) / 2
        return {"count": len(gaps), "median_days": round(median, 2), "max_days": round(max(gaps), 2)}

    # ---------------- 测试辅助 ----------------
    def list_samples(self, object_id: int | None = None, limit: int = 50) -> list[dict]:
        where = " WHERE object_id=?" if object_id is not None else ""
        params: list[Any] = [int(object_id)] if object_id is not None else []
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM position_samples" + where + " ORDER BY id DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def format_bytes(value: int) -> str:
        units = ["B", "KB", "MB", "GB", "TB"]
        size = float(max(0, int(value)))
        for unit in units:
            if size < 1024 or unit == units[-1]:
                return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
            size /= 1024
        return f"{size:.1f} GB"


def storage_config_json(store: PositionMemoryStore) -> str:
    """便利函数：把配置视图序列化为 JSON（调试/日志用）。"""
    return json.dumps(store.storage_config(), ensure_ascii=False)
