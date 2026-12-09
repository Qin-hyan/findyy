"""事件上传 worker（R3）：把已确认事件送双图识别，并记录结果。

职责边界
--------
* 从 ``change_events`` 取出"已授权 + 隐私通过 + 到重试时间"的事件；
* 用 :func:`findy.edge.pair_vision.analyze_pair` 做 before/after 双图识别；
* 结果写入 ``<event_dir>/vision_result.json`` 并通过 :class:`ResultSink` 交给上层；
* 用 ``UploadScheduler`` 做授权/限速/预算，用 ``EventStore.record_attempt`` 记重试。

**本模块不创建 Object、不改 Observation/Identity/Memory**。
把 pair 结果落成 v8 的 observations 需要先确定映射规则（after 帧的 detections 如何
转成 observation、before 帧的差异如何表达），那一步留到 R3.2，避免在半确定的契约上写死。

未验证声明
----------
只经过假 provider + 临时目录的单元测试；**没有对真实云端发起过请求**（省钱）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .events import EventStore, UploadScheduler
from .pair_vision import analyze_pair


class ResultSink(Protocol):
    """把一次双图识别的结果交给上层（默认写 JSON 旁车文件）。"""

    def write(self, event: dict, result: dict) -> None: ...


@dataclass
class JsonFileSink:
    """默认实现：把结果写到事件关键帧同目录的 ``vision_result.json``。"""

    data_dir: Path | str
    written: list[str] = field(default_factory=list)

    def _event_dir(self, event: dict) -> Path | None:
        after = event.get("after_path") or event.get("before_path")
        if not after:
            return None
        path = Path(after)
        if not path.is_absolute():
            path = Path(self.data_dir) / after
        return path.parent

    def write(self, event: dict, result: dict) -> None:
        folder = self._event_dir(event)
        payload = {
            "event_uid": event.get("event_uid"),
            "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "result": {k: v for k, v in result.items() if k != "raw_text"},
            "raw_text": (result.get("raw_text") or "")[:20000],
        }
        if folder is None:
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / "vision_result.json"
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            self.written.append(str(target))
        except OSError:
            return


@dataclass
class WorkerReport:
    scanned: int = 0
    uploaded: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "uploaded": self.uploaded,
            "skipped": self.skipped,
            "failed": self.failed,
            "errors": self.errors[:10],
            "details": self.details[:20],
        }


class UploadWorker:
    """单次 tick 处理至多 ``batch`` 个事件；由外部循环/定时器驱动。"""

    def __init__(
        self,
        store: EventStore,
        scheduler: UploadScheduler,
        *,
        cfg: Any,
        sink: ResultSink | None = None,
        data_dir: str | Path = "data",
        max_attempts: int = 3,
        retry_backoff_s: float = 60.0,
        pair_callable: Callable[..., dict] | None = None,
        clock: Callable[[], float] = time.time,
        ingestor: Any | None = None,
        zones_file: str | Path | None = None,
    ) -> None:
        self.store = store
        self.scheduler = scheduler
        self.cfg = cfg
        self.sink = sink or JsonFileSink(data_dir)
        self.max_attempts = int(max_attempts)
        self.retry_backoff_s = float(retry_backoff_s)
        self._pair = pair_callable or analyze_pair
        self._clock = clock
        # 可选：把识别结果落成 observations（R3 接线）。为 None 时只写旁车 JSON。
        self.ingestor = ingestor
        if self.ingestor is None and zones_file is not None:
            # 默认把分区配置带进入库引擎，避免回答里永远是"未分区"
            try:
                from .event_ingest import EventIngestor

                self.ingestor = EventIngestor(
                    store.db, cfg, store, data_dir=data_dir, zones_file=zones_file
                )
            except Exception:  # noqa: BLE001
                self.ingestor = None

    # ------------------------------------------------------------------
    def _load_image(self, rel_path: str | None) -> bytes | None:
        if not rel_path:
            return None
        path = Path(rel_path)
        if not path.is_absolute():
            path = Path(self.sink.data_dir) / rel_path  # type: ignore[attr-defined]
        try:
            return path.read_bytes()
        except OSError:
            return None

    def tick(self, *, batch: int = 5) -> WorkerReport:
        report = WorkerReport()
        due = self.store.due_for_upload(limit=batch)
        for event in due:
            report.scanned += 1
            uid = str(event.get("event_uid"))
            decision = self.scheduler.check(event)
            if not decision.allowed:
                report.skipped += 1
                report.details.append({"event_uid": uid, "skip": decision.reason})
                continue

            before = self._load_image(event.get("before_path"))
            after = self._load_image(event.get("after_path"))
            if not before or not after:
                report.failed += 1
                report.errors.append(f"{uid}: 关键帧缺失")
                self.store.record_attempt(uid, ok=False, error="关键帧缺失",
                                          retry_after_s=self.retry_backoff_s,
                                          max_attempts=self.max_attempts)
                self.scheduler.note_failure()
                continue

            self.store.set_state(uid, "uploading", processing_status="running")
            try:
                result = self._pair(before, after, self.cfg, event_uid=uid)
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响其他事件
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

            if result.get("ok"):
                self.store.record_attempt(uid, ok=True, max_attempts=self.max_attempts)
                try:
                    self.sink.write(event, result)
                except Exception as exc:  # noqa: BLE001
                    report.errors.append(f"{uid}: sink 写入失败 {exc}")
                if self.ingestor is not None:
                    try:
                        ingest_report = self.ingestor.ingest(event, result)
                        report.details.append({"event_uid": uid, "ingest": ingest_report.to_dict()})
                    except Exception as exc:  # noqa: BLE001
                        report.errors.append(f"{uid}: 入库失败 {type(exc).__name__}: {exc}")
                self.scheduler.note_success(cost_cny=float(result.get("cost_cny") or 0.0))
                report.uploaded += 1
                report.details.append({
                    "event_uid": uid, "status": "uploaded",
                    "latency_ms": result.get("latency_ms"),
                    "detections": len(result.get("detections") or []),
                    "same_object": result.get("same_object"),
                    "position_changed": result.get("position_changed"),
                })
            else:
                self.store.record_attempt(uid, ok=False,
                                          error=str(result.get("error") or "识别失败"),
                                          retry_after_s=self.retry_backoff_s,
                                          max_attempts=self.max_attempts)
                self.scheduler.note_failure()
                report.failed += 1
                report.errors.append(f"{uid}: {result.get('stage')} {result.get('error')}")
                report.details.append({"event_uid": uid, "status": "failed",
                                       "stage": result.get("stage"), "error": result.get("error")})
        return report

    def run_for(self, *, seconds: float, batch: int = 5,
                sleep: Callable[[float], None] = time.sleep,
                interval_s: float = 5.0) -> dict[str, Any]:
        """在给定秒数内循环 tick（给 systemd/cron 或调试用）。"""
        started = self._clock()
        total = WorkerReport()
        while self._clock() - started < seconds:
            rep = self.tick(batch=batch)
            total.scanned += rep.scanned
            total.uploaded += rep.uploaded
            total.skipped += rep.skipped
            total.failed += rep.failed
            total.errors.extend(rep.errors)
            total.details.extend(rep.details)
            sleep(interval_s)
        return total.to_dict()