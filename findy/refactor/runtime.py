"""Composition root for the v8 architecture."""

from __future__ import annotations

from ..config import Config
from ..db import Database
from .capture import V8CaptureEngine
from .backup import BackupService
from .enrollment import EnrollmentService
from .retention import RetentionService
from .retry import RetryService
from ..net_announce import LanAnnouncer
from ..voice.service import VoiceService
from .identity import ObjectIdentityEngine
from .memory import V8MemoryEngine
from .observations import V8ObservationEngine
from .pipeline import V8CaptureService, V8VisionPipeline, V8VisionWorker
from .store import V8Store


class V8Runtime:
    def __init__(self, cfg: Config, db: Database, *, regions=None, camera_id: int | None = None):
        self.cfg = cfg
        self.db = db
        self.store = V8Store(db)
        self.capture = V8CaptureEngine(cfg, db, camera_id=camera_id)
        self.observations = V8ObservationEngine(cfg, db, regions=regions or [])
        self.identity = ObjectIdentityEngine(cfg, db)
        self.memory = V8MemoryEngine(cfg, db)
        self.vision = V8VisionPipeline(
            cfg, db,
            capture_engine=self.capture,
            observation_engine=self.observations,
            identity_engine=self.identity,
            memory_engine=self.memory,
        )
        self.worker = V8VisionWorker(self.vision)
        self.service = V8CaptureService(cfg, db, capture_engine=self.capture)
        # 局域网广播：桌面端靠它自动发现本机，不用记 IP
        self.announcer = LanAnnouncer(int(getattr(cfg.app, "port", 8765)))
        self.retry = RetryService(cfg, db, self.vision)
        self.retention = RetentionService(cfg, db, store=self.store)
        self.backup = BackupService(cfg, db)
        # 语音：只在配置启用时创建（否则不占线程/内存）
        self.voice = VoiceService(cfg, query_fn=self._voice_query) if getattr(cfg, "voice", None) else None
        # 手动录入：从同一个采集服务取帧，保证与自动链路用同一相机/同样的隐私处理
        self.enrollment = EnrollmentService(
            cfg, db, self.store, self.capture, self.observations, self.service.source
        )

    def _voice_query(self, question: str) -> dict:
        """语音问题复用同一个查询引擎（需要 catalog/regions）。"""
        from ..classes import load_catalog
        from ..query import answer
        from ..zones import load_regions

        catalog = load_catalog(self.cfg.objects_file)
        try:
            regions = load_regions(self.cfg.zones_file)
        except Exception:  # noqa: BLE001 - 分区缺失不影响查询
            regions = []
        return answer(self.db, self.cfg, catalog, regions, question)

    def start_worker(self) -> None:
        self.worker.recover()
        self.worker.start()
        # 局域网广播：让桌面端在换网段后也能自动找到本机
        self.announcer.start()
        # 保留策略与备份：长时间插电运行时自动清理/快照
        self.retry.start()
        self.retention.start(float(getattr(self.cfg.retention, "run_interval_seconds", 3600.0)))
        self.backup.start(float(getattr(self.cfg.backup, "run_interval_seconds", 21600.0)))

    def stop(self) -> None:
        try:
            self.service.stop()
            self.announcer.stop()
            self.retry.stop()
            self.retention.stop()
            self.backup.stop()
        finally:
            self.worker.stop()

    def status(self) -> dict:
        with self.db.connect() as conn:
            jobs = {
                str(r["status"]): int(r["n"])
                for r in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM vision_jobs GROUP BY status"
                ).fetchall()
            }
            objects = conn.execute("SELECT COUNT(*) AS n FROM objects WHERE status='ACTIVE'").fetchone()["n"]
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM observations WHERE object_uid IS NULL"
                " AND identity_status IN ('unresolved','candidate','rejected')"
            ).fetchone()["n"]
            observations = conn.execute("SELECT COUNT(*) AS n FROM observations").fetchone()["n"]
        return {
            "architecture": "v8",
            "worker": "RUNNING" if self.worker._thread and self.worker._thread.is_alive() else "STOPPED",
            "capture": self.service.status(),
            "jobs": jobs,
            "objects": int(objects),
            "pending": int(pending),
            "observations": int(observations),
            "upload_authorized": bool(self.cfg.vision.v2_cloud_upload_authorized),
        }
