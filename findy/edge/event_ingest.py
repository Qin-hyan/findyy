"""事件 → 观察（R3 接线）：把双图识别结果落成 v8 的 observations。

为什么需要这一层
----------------
R3 的事件链路（``change_detection`` → ``events`` → ``pair_vision``）此前只把结果写成
旁车 JSON，**没有进入业务链**——也就是说"物品记忆"里什么都看不到。
本模块负责把一次已确认的事件落成一条真正的 ``captures`` + 若干 ``observations``，
让既有的身份关联、位置历史、查询回答全部能用上它。

边界（刻意保守）
----------------
* 只写 ``captures`` / ``observations``，**不创建 Object、不写 Identity/Memory**；
  对象归属仍由既有 identity 流程决定（人工认领或自动匹配）。
* before 帧只做记录（``change_events.before_capture_id``），不生成 observation：
  它代表"变化前的状态"，不是本次要登记的新观察。
* 事件状态置为 ``uploaded`` / ``processing_status='done'``；失败保持原状态便于重试。

幂等
----
``captures.device_seq`` 由 ``event_uid`` 派生（确定性哈希），因此同一事件重复
ingest 不会产生重复 capture（``db.add_capture`` 对 (camera_id, device_seq) 幂等）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from ..db import Database
from ..refactor.observations import V8ObservationEngine
from ..refactor.store import new_uid

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch_s(event: dict) -> int:
    stamp = event.get("confirmed_at_utc") or event.get("started_at_utc")
    if not stamp:
        return int(datetime.now(timezone.utc).timestamp())
    try:
        return int(datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return int(datetime.now(timezone.utc).timestamp())


def _stable_seq(event_uid: str) -> int:
    """由 event_uid 派生确定性 device_seq，保证重复 ingest 幂等。"""
    digest = hashlib.sha1(event_uid.encode("utf-8")).hexdigest()
    return int(digest[:12], 16) % (2**31 - 1)


@dataclass
class IngestReport:
    ok: bool
    event_uid: str
    after_capture_id: int | None = None
    before_capture_id: int | None = None
    observation_count: int = 0
    observation_uids: list[str] = field(default_factory=list)
    capture_created: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "event_uid": self.event_uid,
            "after_capture_id": self.after_capture_id,
            "before_capture_id": self.before_capture_id,
            "observation_count": self.observation_count,
            "observation_uids": self.observation_uids,
            "capture_created": self.capture_created,
            "error": self.error,
        }


class EventIngestor:
    """把 change_events + 双图识别结果写进 v8 业务链。"""

    def __init__(
        self,
        db: Database,
        cfg: Any,
        store: Any,
        *,
        data_dir: str | Path = "data",
        regions: list | None = None,
        engine: V8ObservationEngine | None = None,
        zones_file: str | Path | None = None,
    ) -> None:
        self.db = db
        self.cfg = cfg
        self.store = store
        self.data_dir = Path(data_dir)
        # 分区（左侧/中央/右侧）：不给的话回答里永远是"未分区"。
        # 优先用显式传入的 regions；其次按 zones_file 加载；都没有就空（不猜）。
        if regions is None:
            regions = self._load_zones(zones_file)
        self.engine = engine or V8ObservationEngine(cfg, db, regions)

    @staticmethod
    def _load_zones(zones_file: str | Path | None) -> list:
        if zones_file is None:
            return []
        try:
            from ..zones import load_regions

            return load_regions(zones_file)
        except Exception:  # noqa: BLE001 - 分区缺失不应阻断入库
            log.warning("加载分区配置失败：%s", zones_file, exc_info=True)
            return []

    # ------------------------------------------------------------------
    def _resolve(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        path = Path(rel)
        if not path.is_absolute():
            path = self.data_dir / rel
        return path if path.is_file() else None

    def _capture_record(self, event: dict, path: Path, *, kind: str) -> dict[str, Any]:
        raw = path.read_bytes()
        with Image.open(path) as im:
            width, height = im.size
        return {
            "camera_id": int(event["camera_id"]),
            "device_seq": _stable_seq(f"{event['event_uid']}:{kind}"),
            "captured_at_utc": event.get("confirmed_at_utc") or event.get("started_at_utc") or _utc_now(),
            # captures 表要求这些列非空（时间同步信息）；边端没有可信时钟，
            # 时间取自事件确认时刻，并显式标记 time_source=edge、time_synced=0
            "time_synced": 0,
            "time_source": "edge",
            "received_at_utc": _utc_now(),
            "epoch_s": _epoch_s(event),
            "file_path": self._relative(path),
            "image_width": width,
            "image_height": height,
            "image_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "source_kind": "edge",
            "source_ref": f"edge-event:{event['event_uid']}:{kind}",
            "status": "ok",
            "privacy_status": event.get("privacy_status") or "unknown",
            "processing_status": "captured",
            "vlm_upload_authorized": 1 if event.get("upload_authorized") else 0,
        }

    def _relative(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(REPO_ROOT))
        except ValueError:
            return str(path)

    # ------------------------------------------------------------------
    def ingest(self, event: dict, vision: dict) -> IngestReport:
        """一次事件 → 一条 capture + 若干 observations。

        ``vision`` 需为 :func:`analyze_pair` 的成功结果（``ok=True``）。
        """
        uid = str(event.get("event_uid") or "")
        report = IngestReport(ok=False, event_uid=uid)

        if not uid:
            report.error = "事件缺少 event_uid"
            return report
        if not vision.get("ok"):
            report.error = f"识别结果不可用：{vision.get('error') or vision.get('stage')}"
            return report

        after_path = self._resolve(event.get("after_path"))
        if after_path is None:
            report.error = f"after 关键帧不存在：{event.get('after_path')}"
            return report

        try:
            record = self._capture_record(event, after_path, kind="after")
            capture_id, created = self.db.add_capture(record)
            report.after_capture_id = int(capture_id)
            report.capture_created = bool(created)
        except Exception as exc:  # noqa: BLE001
            log.exception("写入 capture 失败")
            report.error = f"写入 capture 失败：{type(exc).__name__}: {exc}"
            return report

        # before 帧只登记，不生成 observation
        before_path = self._resolve(event.get("before_path"))
        if before_path is not None:
            try:
                b_record = self._capture_record(event, before_path, kind="before")
                before_id, _ = self.db.add_capture(b_record)
                report.before_capture_id = int(before_id)
            except Exception:  # noqa: BLE001
                log.warning("写入 before capture 失败（不阻断）", exc_info=True)

        # 观察：复用 v8 引擎（裁切、颜色特征、区域归属、识别状态判定）
        try:
            capture_row = self._capture_row(report.after_capture_id)
            with Image.open(after_path) as im:
                image = im.convert("RGB")
            observations = self.engine.create_many(
                capture=capture_row,
                vision={
                    "detections": vision.get("detections") or [],
                    "prompt_version": vision.get("prompt_version") or "pair-v1",
                    "model_version": vision.get("model_id") or vision.get("provider") or "",
                },
                image=image,
            )
            report.observation_count = len(observations)
            report.observation_uids = [str(o.get("observation_uid")) for o in observations]
        except Exception as exc:  # noqa: BLE001
            log.exception("生成 observation 失败")
            report.error = f"生成 observation 失败：{type(exc).__name__}: {exc}"
            return report

        # 回写事件：关联 capture、标记完成
        try:
            self.store.mark_ingested(
                uid,
                after_capture_id=report.after_capture_id,
                before_capture_id=report.before_capture_id,
                vision_result_uid=vision.get("event_uid") or new_uid("vr"),
            )
        except Exception:  # noqa: BLE001
            log.warning("回写 change_events 失败（不阻断）", exc_info=True)

        report.ok = True
        return report

    def _capture_row(self, capture_id: int | None) -> dict:
        if capture_id is None:
            raise ValueError("capture_id 为空")
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM captures WHERE id=?", (int(capture_id),)).fetchone()
        if row is None:
            raise ValueError(f"capture {capture_id} 不存在")
        return dict(row)