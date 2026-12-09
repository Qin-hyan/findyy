"""FastAPI 应用：HTTP API + 单页界面。"""

from __future__ import annotations

import io
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np

from urllib.parse import quote
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from .acceptance import (
    EVALUATOR_VERSION,
    AcceptanceRecorder,
    build_export,
    evaluate_run,
    normalize_base_url,
    public_run,
    summarize_device_status,
)
from .classes import load_catalog
from .backup import BackupError, BackupManager
from .cloud_sync import CloudSyncClient
from .config import REPO_ROOT, Config, load_config
from .db import Database
from .detector import MockDetector, Owlv2Detector
from .devices import DeviceRegistry
from .duplicates import find_duplicate_candidates
from .embedder import HashEmbedder, create_embedder
from .imaging import color_features
from .memory_events import MemoryEventTracker
from .lifecycle import LifecycleManager
from .pipeline import FindyPipeline
from .continuous import ContinuousObservationService
from .history_lab import HistoryLab
from .identity import IdentityService
from .position_memory import PositionMemoryStore
from .recorder import FrameRecorder
from .refactor.api import build_v2_router
from .refactor.runtime import V8Runtime
from . import long_status, unknowns, vlm_capture, vlm_ui
from .query import answer as answer_query
from .query import parse_query
from .service import AutoCaptureService
from .sources import CaptureMeta, Esp32Source, SourceError
from .user_logs import UserLogStore
from .util import to_iso, utc_now, utc_now_iso
from .zones import load_regions

log = logging.getLogger(__name__)
WEB_DIR = REPO_ROOT / "web"
PUBLIC_DIR = WEB_DIR / "public"
THUMB_DIR = REPO_ROOT / "data" / "cache" / "thumbs"


class QueryRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=200)


class LabelRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=40)


class MergeRequest(BaseModel):
    source_track_id: int
    target_track_id: int


class FeedbackRequest(BaseModel):
    action: str
    detection_id: int | None = None
    track_id: int | None = None
    payload: dict | None = None


class ProbeRequest(BaseModel):
    base_url: str | None = Field(default=None, max_length=250)


class ConnectRequest(BaseModel):
    base_url: str = Field(..., min_length=1, max_length=250)


class AcceptanceStartRequest(BaseModel):
    mode: Literal["real_device", "replay_demo"]


class PendingConfirmRequest(BaseModel):
    """确认灰区挂起观测：track_id 为空时用它自己的最优候选。"""

    track_id: int | None = None


class PendingRejectRequest(BaseModel):
    """拒绝灰区关联：默认把该观测落成新物品档案（用户断言这不是历史物品）。"""

    create_new: bool = True


class MemoryStorageRequest(BaseModel):
    max_storage_bytes: int


class HistoryBatchRequest(BaseModel):
    name: str = "历史图片预览"
    time_from: str | None = None
    time_to: str | None = None
    limit: int = Field(default=20, ge=1, le=2000)
    concurrency: int = Field(default=1, ge=1, le=4)
    mode: Literal["preview", "mock_vlm", "cloud_vlm"] = "preview"
    authorize_cloud: bool = False


class VisionSettingsRequest(BaseModel):
    auto_vlm_enabled: bool | None = None
    vlm_min_interval_seconds: float | None = Field(default=None, ge=0, le=3600)
    scene_change_threshold: float | None = Field(default=None, ge=0, le=1)


class ObjectUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    class_zh: str | None = None


class DeviceRegisterRequest(BaseModel):
    device_id: str
    label: str | None = None
    source_type: str = "android"


class UnknownUpdateRequest(BaseModel):
    name: str | None = None
    log: str | None = None
    object_id: int | None = None
    backfill: bool = True


class IdentityClaimRequest(BaseModel):
    pending_link_id: int | None = None
    detection_id: int | None = None
    name: str | None = Field(default=None, max_length=60)
    object_id: int | None = None
    description: str | None = Field(default=None, max_length=2000)
    log: str | None = Field(default=None, max_length=2000)
    backfill: bool = True


class IdentitySplitRequest(BaseModel):
    detection_ids: list[int] = Field(..., min_length=1, max_length=200)
    label: str | None = Field(default=None, max_length=60)


class ObservePauseRequest(BaseModel):
    paused: bool


class LogUpdateRequest(BaseModel):
    title: str | None = None
    body: str | None = None
    related_event_id: int | None = None
    is_pinned: bool | None = None


def create_app(config_path: str | None = None) -> FastAPI:
    cfg = load_config(config_path)
    cfg.ensure_dirs()
    vision_runtime_path = Path(cfg.data_dir) / "vision_runtime.json"
    if vision_runtime_path.exists():
        try:
            runtime = json.loads(vision_runtime_path.read_text(encoding="utf-8"))
            if isinstance(runtime, dict):
                if "auto_vlm_enabled" in runtime:
                    cfg.vision.auto_vlm_enabled = bool(runtime["auto_vlm_enabled"])
                if "vlm_min_interval_seconds" in runtime:
                    cfg.vision.vlm_min_interval_seconds = max(0.0, float(runtime["vlm_min_interval_seconds"]))
                if "scene_change_threshold" in runtime:
                    cfg.vision.scene_change_threshold = min(1.0, max(0.0, float(runtime["scene_change_threshold"])))
        except (OSError, ValueError, TypeError):
            log.exception("读取 vision_runtime.json 失败，使用配置默认值")
    catalog = load_catalog(cfg.objects_file)
    regions = load_regions(cfg.zones_file)
    db = Database(cfg.db_path)

    if not cfg.architecture.legacy_api_enabled:
        # v8 正式运行路径不初始化 OWLv2/DINOv2，也不加载任何权重。
        # 旧 API 仍保留读接口，但写入口在下方统一返回 410。
        detector = MockDetector(catalog, [])
        embedder = HashEmbedder()
    elif cfg.detector.backend == "mock":
        annotations = None
        raw_annotations = os.environ.get("FINDY_MOCK_ANNOTATIONS")
        if raw_annotations:
            try:
                annotations = json.loads(raw_annotations)
            except json.JSONDecodeError:
                log.warning("FINDY_MOCK_ANNOTATIONS 不是合法 JSON，按空注释处理")
        detector = MockDetector(catalog, annotations)
    elif cfg.detector.backend in {"owlv2", "auto"}:
        detector = Owlv2Detector(cfg.detector, catalog, REPO_ROOT)
    else:
        raise ValueError(f"未知检测后端: {cfg.detector.backend}")
    embedder = create_embedder(cfg.embedder, REPO_ROOT) if cfg.architecture.legacy_api_enabled else HashEmbedder()

    pipeline = FindyPipeline(cfg, db, catalog, detector, embedder, regions)
    pipeline.initialize()
    service = AutoCaptureService(pipeline, cfg.capture.interval_seconds)
    continuous = ContinuousObservationService(pipeline, cfg, catalog)
    identity_service = IdentityService(pipeline, cfg)
    history_lab = HistoryLab(cfg, db)
    # 历史手动抓拍链路仍保留；持续观察走 continuous（采集/处理解耦）。
    recorder = AcceptanceRecorder(db, cfg)
    frame_recorder = FrameRecorder(cfg)
    cloud_sync = CloudSyncClient(cfg, db)
    memory_events = MemoryEventTracker(db, cfg)
    position_memory = PositionMemoryStore(db, cfg.data_dir, cfg)
    lifecycle = LifecycleManager(db, cfg)
    user_logs = UserLogStore(db, cfg.data_dir, cfg)
    backups = BackupManager(cfg.db_path, cfg.data_dir, keep=5)
    devices = DeviceRegistry(db)
    v8 = (
        V8Runtime(cfg, db, regions=regions, camera_id=pipeline.camera_id)
        if cfg.architecture.enabled else None
    )
    # M2 真实硬件链路：USB 摄像头 + ESP32-S3 串口本地隐私处理（进程内单例）。
    device_link = None
    if cfg.architecture.enabled or cfg.capture.source == "esp32_serial":
        from .serial_bridge import get_device_link

        device_link = get_device_link(
            port=cfg.capture.esp32_serial.port,
            ffmpeg_path=cfg.capture.esp32_serial.ffmpeg_path or None,
            data_dir=cfg.data_dir,
            camera_backend=cfg.capture.esp32_serial.camera_backend,
            camera_index=cfg.capture.esp32_serial.camera_index,
            daemon_url=cfg.capture.esp32_serial.daemon_url,
        )
        if device_link.upload_authorized:
            cfg.vision.v2_cloud_upload_authorized = True
    # 自动采集循环：先写验收事件，再尽力同步到云端（失败不影响采集）
    def _on_capture_result(result, elapsed_ms: int) -> None:
        try:
            recorder.record_capture(result, elapsed_ms)
        except Exception:
            log.exception("写入验收事件失败")
        if getattr(result, "ok", False) and not getattr(result, "duplicate", False):
            try:
                cloud_sync.sync_capture(int(result.capture_id))
            except Exception:
                log.exception("云端同步失败（已记录到本地发件箱状态）")

    service.on_result = _on_capture_result
    # 启动时配置文件里的采集源（用于“恢复配置采集源”，会话级切换不改文件）
    original_capture = {
        "source": cfg.capture.source,
        "esp32_url": cfg.capture.esp32.base_url,
    }

    app = FastAPI(title="Findy 物品记忆助手", version="0.1.0")

    @app.middleware("http")
    async def _legacy_write_middleware(request, call_next):
        if not bool(getattr(cfg.architecture, "legacy_api_enabled", True)):
            path = request.url.path
            write_prefixes = (
                "/api/capture",
                "/api/observe",
                "/api/identity/",
                "/api/record/analyze-latest",
                "/api/service/start",
                "/api/observe/pause",
            )
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and path.startswith(write_prefixes):
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "旧写接口已停用",
                        "detail": "请使用 /api/v2 的 Capture/Observation/Object 接口",
                    },
                    status_code=410,
                )
        return await call_next(request)

    app.state.cfg = cfg
    app.state.catalog = catalog
    app.state.regions = regions
    app.state.db = db
    app.state.pipeline = pipeline
    app.state.service = service
    app.state.continuous = continuous
    app.state.identity = identity_service
    app.state.recorder = recorder
    app.state.original_capture = original_capture
    app.state.last_probe = None
    app.state.warmup_done = threading.Event()
    app.state.warmup_error = None
    app.state.auto_observe_stop = threading.Event()
    app.state.auto_start_error = None
    app.state.device_online = False
    app.state.v8 = v8
    app.state.device_link = device_link
    if v8 is not None:
        app.include_router(build_v2_router(v8, device_link))



    @app.on_event("shutdown")
    def _shutdown_device_link() -> None:
        if device_link is not None:
            try:
                device_link.stop_camera()
                device_link.close()
            except Exception:
                log.exception("关闭串口硬件链路失败")

    def _legacy_write_allowed() -> None:
        if not bool(getattr(cfg.architecture, "legacy_api_enabled", False)):
            raise HTTPException(
                status_code=410,
                detail="旧写接口已停用；请使用 /api/v2 的 Capture/Observation/Object 接口",
            )

    def _camera_error(message: str | None) -> bool:
        text = str(message or "").lower()
        return any(
            token in text
            for token in ("无法连接设备", "抓拍失败", "connection", "timed out", "timeout")
        )

    def _warmup() -> None:
        try:
            pipeline.warmup()
        finally:
            app.state.warmup_done.set()
        if (
            cfg.architecture.legacy_api_enabled
            and cfg.capture.source in {"esp32", "webcam", "esp32_serial"}
            and db.meta_get("identity.visual_rebuild_at") is None
        ):
            try:
                result = identity_service.rebuild_missing_visuals(limit=500)
                log.info("首次身份特征修复: %s", result)
            except Exception:
                log.exception("首次身份特征修复失败（不影响采集）")

    def _auto_observe_loop() -> None:
        """安装即用：真实摄像头在线后自动进入观察；replay 永不冒充自动观察。"""
        if not bool(getattr(cfg.capture, "auto_observe", True)):
            if v8 is not None:
                v8.service.state = "STOPPED"
            continuous.state.state = "STOPPED"
            continuous.state.degraded_reason = "自动观察已在配置中关闭"
            return
        if v8 is not None and not cfg.architecture.legacy_api_enabled:
            if cfg.capture.source not in {"esp32", "webcam", "esp32_serial"}:
                v8.service.state = "STOPPED"
                return
            retry = max(3.0, float(getattr(cfg.capture, "auto_observe_retry_seconds", 15.0)))
            while not app.state.auto_observe_stop.is_set():
                if db.meta_get("observe.paused", "0") == "1":
                    v8.service.pause()
                    return
                try:
                    source = v8.service.source()
                    probe = getattr(source, "probe", None)
                    if callable(probe):
                        app.state.last_probe = probe()
                    app.state.device_online = True
                    app.state.auto_start_error = None
                    result = v8.service.start()
                    if result.get("started") or result.get("service", {}).get("running"):
                        return
                except Exception as exc:
                    app.state.device_online = False
                    app.state.auto_start_error = str(exc)
                    v8.service.state = "WAITING_DEVICE"
                    log.warning("v8 自动观察等待设备: %s", exc)
                app.state.auto_observe_stop.wait(retry)
            return
        if cfg.capture.source not in {"esp32", "webcam", "esp32_serial"}:
            continuous.state.state = "STOPPED"
            continuous.state.degraded_reason = "当前为回放/非真实采集源，不会自动启动"
            return
        if db.meta_get("observe.paused", "0") == "1":
            continuous.state.state = "PAUSED"
            continuous.state.degraded_reason = "用户已暂停观察；不会继续采集"
            return
        retry = max(3.0, float(getattr(cfg.capture, "auto_observe_retry_seconds", 15.0)))
        while not app.state.auto_observe_stop.is_set():
            if db.meta_get("observe.paused", "0") == "1":
                continuous.state.state = "PAUSED"
                continuous.state.degraded_reason = "用户已暂停观察；不会继续采集"
                return
            try:
                source = continuous.source()
                probe = getattr(source, "probe", None)
                if callable(probe):
                    app.state.last_probe = probe()
                app.state.device_online = True
                app.state.auto_start_error = None
                result = continuous.start()
                if result.get("started") or result.get("service", {}).get("running"):
                    return
            except Exception as exc:
                app.state.device_online = False
                app.state.auto_start_error = str(exc)
                continuous.state.state = "WAITING_DEVICE"
                continuous.state.degraded_reason = f"等待摄像头连接：{exc}"
                log.warning("自动观察等待设备: %s", exc)
            app.state.auto_observe_stop.wait(retry)

    @app.on_event("startup")
    def _startup() -> None:
        threading.Thread(target=_warmup, name="findy-model-warmup", daemon=True).start()
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        try:
            db.recover_capture_tasks()
            continuous.restore_latest_task()
            if cfg.architecture.legacy_api_enabled:
                continuous.worker.start()
        except Exception:
            log.exception("恢复连续观察处理队列失败")
        if v8 is not None:
            try:
                v8.start_worker()
            except Exception:
                log.exception("启动 v8 视觉处理队列失败")
        threading.Thread(
            target=_auto_observe_loop, name="findy-auto-observe-supervisor", daemon=True
        ).start()

    @app.on_event("shutdown")
    def _shutdown() -> None:
        try:
            app.state.auto_observe_stop.set()
        except Exception:
            pass
        try:
            if cfg.architecture.legacy_api_enabled:
                continuous.stop()
                continuous.worker.stop()
        except Exception:
            log.exception("停止旧连续观察失败")
        try:
            if v8 is not None:
                v8.stop()
        except Exception:
            log.exception("停止 v8 运行时失败")
        try:
            history_lab.stop()
        except Exception:
            log.exception("停止历史实验室失败")

    # ---------------- 页面与静态资源 ----------------
    if (WEB_DIR / "static").exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
    if (PUBLIC_DIR / "brand").exists():
        app.mount("/brand", StaticFiles(directory=str(PUBLIC_DIR / "brand")), name="brand")

    no_cache_headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    def _page_response(page: Path) -> FileResponse:
        return FileResponse(
            page,
            media_type="text/html; charset=utf-8",
            headers=no_cache_headers,
        )

    @app.get("/sw.js")
    def service_worker():
        # Service Worker 必须从根路径提供，作用域才会覆盖所有页面
        path = PUBLIC_DIR / "sw.js"
        if not path.exists():
            raise HTTPException(status_code=404, detail="sw.js 不存在")
        return FileResponse(
            path,
            media_type="application/javascript",
            headers={
                **no_cache_headers,
                "Service-Worker-Allowed": "/",
            },
        )

    @app.get("/manifest.webmanifest")
    def manifest():
        path = PUBLIC_DIR / "manifest.webmanifest"
        if not path.exists():
            raise HTTPException(status_code=404, detail="manifest.webmanifest 不存在")
        return FileResponse(
            path,
            media_type="application/manifest+json",
            headers=no_cache_headers,
        )

    @app.get("/")
    def index():
        page = WEB_DIR / "index.html"
        if not page.exists():
            return JSONResponse({"ok": False, "error": "web/index.html 不存在"}, status_code=500)
        return _page_response(page)

    def _static_page(filename: str, label: str):
        page = WEB_DIR / filename
        if not page.exists():
            return JSONResponse(
                {"ok": False, "error": f"{label}页面文件不存在（{filename}）"},
                status_code=500,
            )
        return _page_response(page)

    @app.get("/observe")
    def observe_page():
        return _static_page("observe.html", "最近观察")

    @app.get("/search")
    def search_page(request: Request):
        # 独立搜索页已合并到 /items；保留重定向以兼容旧书签，
        # 但必须把 q 参数带过去（之前直接丢参，用户搜索必然空结果）。
        q = request.query_params.get("q", "")
        target = f"/items?q={quote(q)}" if q else "/items"
        return RedirectResponse(url=target, status_code=307)

    @app.get("/items")
    def items_page():
        return _static_page("items.html", "我的物品")

    @app.get("/enroll")
    def enroll_page():
        return _static_page("enroll.html", "录入物品")

    @app.get("/setup")
    def setup_page():
        return _static_page("setup.html", "网络设置")

    @app.get("/voice")
    def voice_page():
        return _static_page("voice.html", "语音问答")

    @app.get("/order-cards")
    def order_cards_page():
        return _static_page("order_cards.html", "秩序卡")

    @app.get("/unknown")
    def unknown_page():
        return _static_page("unknown.html", "待认物品")

    @app.get("/experiments")
    def experiments_page():
        return RedirectResponse(url="/workbench", status_code=307)

    @app.get("/timeline")
    def timeline_page():
        # 观察时间线已并入“最近观察”的物品移动记录，保留旧书签兼容。
        return RedirectResponse(url="/observe", status_code=307)

    @app.get("/settings")
    def settings_page():
        return _static_page("settings.html", "存储与记忆设置")

    @app.get("/mobile")
    def mobile_page():
        return _static_page("mobile.html", "手机采集端")

    @app.get("/logs")
    def logs_page():
        return _static_page("logs.html", "物品日志")

    @app.get("/lab")
    def history_lab_page():
        return _static_page("lab.html", "历史图片实验室")

    @app.get("/vlm-config")
    def vlm_config_page():
        return _static_page("vlm_config.html", "VLM 模型接入")

    @app.get("/api/cameras")
    def cameras(max_index: int = 5):
        from .sources import list_cameras

        return {"ok": True, "cameras": list_cameras(max(0, min(max_index, 10)))}

    @app.get("/api/vlm/providers")
    def vlm_providers():
        store_path = Path(cfg.data_dir) / "vlm_providers.json"
        return {"ok": True, **vlm_ui.public_store(vlm_ui.load_store(store_path))}

    @app.post("/api/vlm/providers/{name}")
    def vlm_provider_update(name: str, payload: dict = Body(...)):
        store_path = Path(cfg.data_dir) / "vlm_providers.json"
        data = vlm_ui.load_store(store_path)
        try:
            vlm_ui.update_provider(
                data,
                name,
                base_url=payload.get("base_url"),
                model_id=payload.get("model_id"),
                api_key=payload.get("api_key"),
                enabled=payload.get("enabled"),
                api_style=payload.get("api_style"),
                timeout_seconds=payload.get("timeout_seconds"),
            )
        except KeyError:
            raise HTTPException(status_code=404, detail=f"未知 Provider: {name}")
        # 多线路排序字段（primary/fallback + priority），供 findy/vlm/chain.py 使用
        entry = data["providers"].get(name) or {}
        role = payload.get("role")
        if role is not None and str(role).lower() in {"primary", "fallback"}:
            entry["role"] = str(role).lower()
        if payload.get("priority") is not None:
            try:
                entry["priority"] = int(payload.get("priority"))
            except (TypeError, ValueError):
                pass
        data["providers"][name] = entry
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        vlm_ui.save_store(store_path, data)
        return {"ok": True, "provider": vlm_ui.public_provider(name, data["providers"].get(name))}

    @app.post("/api/vlm/providers/{name}/test")
    def vlm_provider_test(name: str):
        store_path = Path(cfg.data_dir) / "vlm_providers.json"
        data = vlm_ui.load_store(store_path)
        entry = (data.get("providers") or {}).get(name)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Provider {name} 尚未保存配置")
        try:
            return vlm_ui.test_provider(name, entry)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"未知 Provider: {name}")

    @app.get("/workbench")
    def workbench():
        page = WEB_DIR / "workbench.html"
        if not page.exists():
            return JSONResponse(
                {"ok": False, "error": "web/workbench.html 不存在（工作台尚未部署）"},
                status_code=500,
            )
        return _page_response(page)

    # ---------------- 状态 ----------------
    @app.get("/api/health")
    def health():
        return {"ok": True, "db": db.ping(), "time": to_iso(utc_now())}

    @app.get("/api/vision/settings")
    def vision_settings():
        return {
            "ok": True,
            "settings": {
                "auto_vlm_enabled": cfg.vision.auto_vlm_enabled,
                "vlm_min_interval_seconds": cfg.vision.vlm_min_interval_seconds,
                "scene_change_threshold": cfg.vision.scene_change_threshold,
                "provider_configured": vlm_capture._pick(cfg) is not None,
            },
        }

    @app.put("/api/vision/settings")
    def update_vision_settings(req: VisionSettingsRequest):
        if req.auto_vlm_enabled is not None:
            if req.auto_vlm_enabled and vlm_capture._pick(cfg) is None:
                raise HTTPException(status_code=409, detail="未配置可用的 VLM Provider，不能启用自动 VLM")
            cfg.vision.auto_vlm_enabled = bool(req.auto_vlm_enabled)
        if req.vlm_min_interval_seconds is not None:
            cfg.vision.vlm_min_interval_seconds = float(req.vlm_min_interval_seconds)
        if req.scene_change_threshold is not None:
            cfg.vision.scene_change_threshold = float(req.scene_change_threshold)
        payload = {
            "auto_vlm_enabled": cfg.vision.auto_vlm_enabled,
            "vlm_min_interval_seconds": cfg.vision.vlm_min_interval_seconds,
            "scene_change_threshold": cfg.vision.scene_change_threshold,
        }
        vision_runtime_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "settings": payload}

    @app.get("/api/summary/today")
    def summary_today():
        """首页“今天”：按入库时间统计今天处理过的观察与变化（口径在 note 中如实说明）。"""
        tz = ZoneInfo(cfg.app.tz)
        now_local = datetime.now(tz)
        start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(days=1)

        def _utc_iso(dt: datetime) -> str:
            return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

        data = db.summary_received_between(_utc_iso(start_local), _utc_iso(end_local))
        suspects = db.duplicate_track_suspects(
            float(cfg.matching.duplicate_suspect_threshold)
        )
        return {
            "ok": True,
            "date_local": now_local.date().isoformat(),
            "window": {
                "kind": "received_at_utc",
                "start_utc": _utc_iso(start_local),
                "end_utc": _utc_iso(end_local),
            },
            "note": "按入库时间统计今天处理过的观察；回放演示数据的拍摄时间可能是历史时间，不代表今天真实看到",
            **data,
            "duplicate_suspects": len(suspects),
        }

    @app.post("/api/cloud/flush")
    def cloud_flush(limit: int = 20):
        """手动重试本地发件箱中的云端同步（默认关闭/未授权时只返回状态）。"""
        try:
            return {"ok": True, **cloud_sync.flush(limit=max(1, min(limit, 100)))}
        except Exception as exc:
            log.exception("手动云端同步失败")
            return JSONResponse(
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                status_code=500,
            )

    @app.post("/api/cloud/logs/flush")
    def cloud_logs_flush(limit: int = 20):
        """手动同步用户日志；需 include_logs + 用户令牌，默认关闭。"""
        try:
            return {"ok": True, **cloud_sync.sync_logs(limit=max(1, min(limit, 100)))}
        except Exception as exc:
            log.exception("手动日志云同步失败")
            return JSONResponse(
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                status_code=500,
            )

    @app.get("/api/status")
    def status():
        pipe = pipeline.status()
        runtime_override = (
            cfg.capture.source != original_capture["source"]
            or cfg.capture.esp32.base_url != original_capture["esp32_url"]
        )
        return {
            "ok": True,
            "app": {"name": "Findy", "version": "0.1.0", "time": to_iso(utc_now())},
            "config": cfg.public_dict(),
            "pipeline": pipe,
            "identity": {
                "pending_links": (
                    (v8.status().get("pending") if v8 is not None else None)
                    or (pipe.get("stats") or {}).get("pending_links", 0)
                ),
                "duplicate_suspects": db.duplicate_track_suspects(
                    float(cfg.matching.duplicate_suspect_threshold)
                ),
                "match_margin": cfg.matching.match_margin,
                "class_groups": cfg.matching.class_groups,
                "multi_view": True,
                "strong_reid": {
                    "embedding_min": cfg.matching.strong_reid_embedding,
                    "score_min": cfg.matching.strong_reid_min_score,
                },
            },
            "lifecycle": {
                "config": cfg.public_dict().get("lifecycle"),
                "last_opportunity": db.last_opportunity(cfg.lifecycle.valid_sources),
            },
            "service": continuous.status(),
            "v8": v8.status() if v8 is not None else None,
            "observe": {
                "auto_observe": bool(getattr(cfg.capture, "auto_observe", True)),
                "paused": db.meta_get("observe.paused", "0") == "1",
                "device_online": bool(app.state.device_online)
                and not _camera_error(continuous.state.last_error),
                "auto_start_error": app.state.auto_start_error,
                "state": continuous.state.state,
            },
            "vision": {
                "primary": cfg.vision.primary,
                "auto_vlm_enabled": cfg.vision.auto_vlm_enabled,
                "detector_mode": cfg.vision.detector_mode,
                "embedder_mode": cfg.vision.embedder_mode,
                "privacy": cfg.public_dict().get("privacy"),
                "superres": cfg.public_dict().get("superres"),
                "processing": db.processing_stats(),
                "models": [
                    {
                        "name": "VLM",
                        "role": "ACTIVE",
                        "enabled": cfg.vision.auto_vlm_enabled,
                        "detail": cfg.vision.primary,
                    },
                    {"name": "OWLv2", "role": cfg.vision.detector_mode.upper(), "detail": "本地可选检测/对照"},
                    {"name": "DINOv2", "role": cfg.vision.embedder_mode.upper(), "detail": "可选视觉特征"},
                    {"name": "Privacy", "role": "ACTIVE" if cfg.privacy.enabled else "DISABLED", "detail": "YOLO person/phone + Haar/HOG 回退"},
                    {"name": "FSRCNN", "role": "ACTIVE" if cfg.superres.enabled else "DISABLED", "detail": "x2 真实超分"},
                ],
            },
            "source": {
                "type": cfg.capture.source,
                "configured_type": original_capture["source"],
                "runtime_override": runtime_override,
                "esp32_url": cfg.capture.esp32.base_url if cfg.capture.source == "esp32" else None,
                "configured_esp32_url": original_capture["esp32_url"],
                "replay_remaining": _replay_remaining(continuous),
                "provenance": (pipe.get("stats") or {}).get("captures_by_source") or {},
            },
            "device": {
                "configured_url": cfg.capture.esp32.base_url,
                "last_probe": app.state.last_probe,
            },
            "cloud": cloud_sync.status(),
            "limits": {
                "capture_timeout_seconds": 240,
                "model_latency_note": "OWLv2 CPU 单帧检测约 6.2–10.6 秒，属正常速度",
                "auto_interval_seconds": cfg.capture.interval_seconds,
            },
            "classes": [
                {"zh": c.zh, "en": c.en, "threshold": c.threshold, "context_only": c.context_only}
                for c in catalog.classes
            ],
            "zones": [{"name": r.name, "kind": r.kind} for r in regions if len(r.polygon) >= 3],
            "examples": catalog.example_queries,
            "warmup_done": app.state.warmup_done.is_set(),
        }

    # ---------------- 抓拍 ----------------
    @app.post("/api/captures/{capture_id}/process")
    def reprocess_capture(capture_id: int):
        _legacy_write_allowed()
        row = db.get_capture(capture_id)
        if row is None:
            raise HTTPException(status_code=404, detail="抓拍不存在")
        if row.get("privacy_status") != "passed":
            raise HTTPException(status_code=409, detail="该帧未通过隐私门，禁止进入 VLM")
        with db.connect() as conn:
            conn.execute(
                "UPDATE processing_jobs SET status='queued', error=NULL, skip_reason=NULL,"
                " finished_at_utc=NULL WHERE capture_id=? AND status IN ('done','failed','skipped')",
                (capture_id,),
            )
        db.update_capture_processing(capture_id, processing_status="queued", skip_reason=None)
        db.enqueue_processing(capture_id, row.get("task_id"))
        if not (continuous.worker._thread and continuous.worker._thread.is_alive()):
            continuous.worker.start()
        return {"ok": True, "capture_id": capture_id, "queued": True}

    @app.post("/api/captures/{capture_id}/cloud-analyze")
    def cloud_analyze_capture(capture_id: int):
        _legacy_write_allowed()
        try:
            return {"ok": False, **vlm_capture.analyze_capture(db, cfg, capture_id)}
        except Exception as exc:
            log.exception("云端 VLM 识别失败")
            return JSONResponse(
                {"ok": False, "stage": "exception", "error": f"{type(exc).__name__}: {exc}"},
                status_code=500,
            )

    @app.post("/api/capture/vlm")
    def capture_vlm():
        """旧手动快速路径；v8 前端使用 /api/v2/captures。"""
        _legacy_write_allowed()
        started = time.perf_counter()
        try:
            frame = continuous.source().capture()
        except SourceError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)
        except Exception as exc:
            return JSONResponse(
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=503
            )
        stored = continuous.store.capture(frame.jpeg, frame.meta, enqueue=False)
        if not stored.get("ok"):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "隐私门未通过，已拒绝上传",
                    "capture_id": stored.get("capture_id"),
                    "privacy": stored.get("privacy"),
                },
                status_code=409,
            )
        capture_id = int(stored["capture_id"])
        row = db.get_capture(capture_id) or {}
        prepared = continuous.processor.prepare_for_recognition(row)
        if not prepared.get("ok"):
            return JSONResponse(
                {
                    "ok": False,
                    "error": prepared.get("error") or "增强图隐私校验失败",
                    "capture_id": capture_id,
                    "stage": prepared.get("stage"),
                    "superres": prepared.get("superres"),
                },
                status_code=409,
            )
        image_bytes = prepared["bytes"]
        image = prepared["image"]
        vlm = vlm_capture.analyze_bytes(image_bytes, cfg, capture_id=capture_id)
        db.add_vlm_observation(
            {
                "capture_id": capture_id,
                "provider": vlm.get("provider"),
                "model_id": vlm.get("model_id"),
                "status": "ok" if vlm.get("ok") else "error",
                "detections_json": json.dumps(vlm.get("detections") or [], ensure_ascii=False),
                "latency_ms": vlm.get("latency_ms"),
                "cost_cny": vlm.get("cost_cny"),
                "error": vlm.get("error"),
                "raw_text": vlm.get("raw_text"),
                "created_at_utc": utc_now_iso(),
            }
        )
        warnings: list[str] = []
        detections: list[dict] = []
        ingest = None
        if vlm.get("ok"):
            ingest = continuous.processor.ingestor.ingest(
                capture_id=capture_id,
                image=image,
                vlm_result=vlm,
                provider=vlm.get("provider"),
                model_id=vlm.get("model_id"),
            )
            detections = ingest.to_dict()["detections"]
            db.update_capture_processing(
                capture_id,
                processing_status="done",
                status="ok",
                processing_finished_at_utc=utc_now_iso(),
                vlm_provider=vlm.get("provider"),
                vlm_model=vlm.get("model_id"),
                detections_count=len(detections),
                skip_reason=None,
            )
            db.record_opportunity(
                camera_id=int(row["camera_id"]),
                capture_id=capture_id,
                observed_at_utc=row.get("captured_at_utc"),
                source_kind=str(row.get("source_kind") or "unknown"),
                valid=str(row.get("source_kind") or "") in set(cfg.lifecycle.valid_sources),
            )
        else:
            warnings.append(vlm.get("error") or "VLM 识别未完成；抓拍已保存")
            db.update_capture_processing(
                capture_id,
                processing_status="failed",
                processing_error=vlm.get("error"),
                processing_finished_at_utc=utc_now_iso(),
            )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": True,
            "capture_id": capture_id,
            "duplicate": False,
            "capture": pipeline._capture_view(db.get_capture(capture_id) or {}, []),
            "detections": detections,
            "warnings": warnings,
            "superres": prepared.get("superres"),
            "vlm": {
                "ok": bool(vlm.get("ok")),
                "provider": vlm.get("provider"),
                "model_id": vlm.get("model_id"),
                "latency_ms": vlm.get("latency_ms"),
                "error": vlm.get("error"),
                "detections": detections,
            },
            "elapsed_ms": elapsed_ms,
        }

    @app.post("/api/capture")
    def capture():
        _legacy_write_allowed()
        started = time.perf_counter()
        result = service.capture_once()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        try:
            recorder.record_capture(result, elapsed_ms)
        except Exception:
            log.exception("写入验收事件失败")
        if not result.ok:
            return JSONResponse(
                {
                    "ok": False,
                    "error": result.error,
                    "capture": result.capture,
                    "elapsed_ms": elapsed_ms,
                },
                status_code=503,
            )
        payload = result.to_dict()
        payload["elapsed_ms"] = elapsed_ms
        if result.ok and not result.duplicate:
            try:
                payload["cloud_sync"] = cloud_sync.sync_capture(result.capture_id)
            except Exception as exc:
                log.exception("云端同步失败")
                payload["cloud_sync"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return payload

    @app.post("/api/observe")
    async def observe(
        file: UploadFile = File(...),
        captured_at_utc: str | None = Form(None),
        captured_at_local: str | None = Form(None),
        source_type: str = Form("upload"),
        device_id: str | None = Form(None),
    ):
        _legacy_write_allowed()
        data = await file.read()
        if not data:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(data) > 20 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="图片超过 20MB 限制")
        if source_type not in {"upload", "android"}:
            raise HTTPException(status_code=400, detail="source_type 只支持 upload/android")
        device_id = (device_id or "").strip()[:64] or None
        synced = bool(captured_at_utc)
        meta = CaptureMeta(
            source=source_type,
            source_ref=device_id or file.filename or source_type,
            camera_name=device_id or source_type,
            time_synced=synced,
            time_source="client" if synced else "client_unsynced",
            captured_at_utc=captured_at_utc,
            captured_at_local=captured_at_local,
            epoch_s=None,
            device_id=device_id,
        )
        try:
            result = pipeline.observe(data, meta)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"图片无效: {exc}")
        payload = result.to_dict()
        if device_id:
            try:
                devices.touch(device_id)
            except Exception:
                log.exception("更新设备 last_seen 失败")
        if result.ok and not result.duplicate:
            try:
                payload["cloud_sync"] = cloud_sync.sync_capture(result.capture_id)
            except Exception as exc:
                log.exception("云端同步失败")
                payload["cloud_sync"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return payload

    # ---------------- 待认物品 ----------------
    # ---------------- 待认物品（身份挂起） ----------------
    @app.get("/api/unknown")
    def list_unknown():
        items = identity_service.pending_items(limit=100)
        return {
            "ok": True,
            "items": items,
            "count": len(items),
            "source": "identity_pending_links",
        }

    @app.get("/api/identity/pending")
    def identity_pending(limit: int = 100):
        items = identity_service.pending_items(limit=max(1, min(int(limit), 500)))
        return {"ok": True, "items": items, "count": len(items)}

    def _claim_response(req: IdentityClaimRequest) -> dict:
        try:
            result = identity_service.claim(
                pending_id=req.pending_link_id,
                detection_id=req.detection_id,
                name=req.name,
                object_id=req.object_id,
                description=req.description,
                backfill=bool(req.backfill),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if req.log:
            try:
                log_row = user_logs.create(
                    object_id=int(result["object_id"]),
                    body=req.log,
                    title=result.get("name"),
                )
                result["log_id"] = log_row.get("id")
            except Exception as exc:
                result.setdefault("warnings", []).append(f"日志保存失败：{exc}")
        return result

    @app.post("/api/identity/claim")
    def identity_claim(req: IdentityClaimRequest):
        _legacy_write_allowed()
        return _claim_response(req)

    @app.post("/api/identity/claims/{claim_id}/undo")
    def identity_undo(claim_id: str):
        try:
            return identity_service.undo_claim(claim_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/identity/objects/{object_id}/split")
    def identity_split(object_id: int, req: IdentitySplitRequest):
        try:
            return identity_service.split(object_id, req.detection_ids, req.label)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/identity/rebuild-visuals")
    def identity_rebuild_visuals(limit: int = 500):
        """开发/迁移入口：为旧 VLM 观测补 DINOv2 特征并重算物品原型。"""
        return identity_service.rebuild_missing_visuals(limit=max(1, min(int(limit), 2000)))

    @app.post("/api/identity/reconcile-pending")
    def identity_reconcile_pending(threshold: float = 0.72, limit: int = 300):
        """开发/迁移入口：低分挂起观测落成新物品，并回溯同一物品的历史观察。"""
        return identity_service.reconcile_low_confidence_pending(
            threshold=max(0.0, min(float(threshold), 1.0)),
            limit=max(1, min(int(limit), 1000)),
        )

    @app.get("/api/identity/claims/{claim_id}")
    def identity_claim_detail(claim_id: str):
        rows = db.track_events_for_claim(claim_id)
        if not rows:
            raise HTTPException(status_code=404, detail="认领记录不存在")
        return {"ok": True, "claim_id": claim_id, "events": rows}

    @app.patch("/api/unknown/{candidate_id}")
    def update_unknown(candidate_id: str, req: UnknownUpdateRequest):
        """兼容旧前端的“确认”动作；必须走身份认领，而不是只改显示名。"""
        if not candidate_id.startswith("p-"):
            raise HTTPException(
                status_code=410,
                detail="旧版独立候选已弃用；请刷新页面，从身份待确认记录中认领",
            )
        try:
            pending_id = int(candidate_id[2:])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="候选 ID 非法") from exc
        return _claim_response(
            IdentityClaimRequest(
                pending_link_id=pending_id,
                name=req.name,
                object_id=req.object_id,
                log=req.log,
                backfill=bool(req.backfill),
            )
        )

    def _pending_detection(candidate_id: str) -> tuple[dict, dict]:
        if not candidate_id.startswith("p-"):
            raise HTTPException(status_code=410, detail="旧版独立候选已弃用，请刷新页面")
        try:
            pending_id = int(candidate_id[2:])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="候选 ID 非法") from exc
        pending = db.get_pending_link(pending_id)
        if pending is None or pending["status"] != "pending":
            raise HTTPException(status_code=404, detail="待认物品不存在或已处理")
        det = db.get_detection(int(pending["detection_id"]))
        if det is None:
            raise HTTPException(status_code=404, detail="观测记录不存在")
        return pending, det

    @app.post("/api/unknown/{candidate_id}/photo")
    async def upload_unknown_photo(candidate_id: str, image: UploadFile = File(...)):
        _pending_detection(candidate_id)
        raw = await image.read()
        if len(raw) > 10 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="图片不能超过 10MB")
        try:
            from PIL import Image as PILImage

            with PILImage.open(io.BytesIO(raw)) as im:
                im = im.convert("RGB")
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=92)
                raw = buf.getvalue()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"不是有效图片: {exc}") from exc
        unknowns.PHOTO_DIR.mkdir(parents=True, exist_ok=True)
        path = unknowns.PHOTO_DIR / f"{candidate_id}.jpg"
        path.write_bytes(raw)
        return {"ok": True, "candidate_id": candidate_id, "photo_url": f"/api/unknown/{candidate_id}/photo"}

    @app.get("/api/unknown/{candidate_id}/image")
    def unknown_image(candidate_id: str):
        _, det = _pending_detection(candidate_id)
        row = db.get_capture(int(det["capture_id"])) or {}
        path = _capture_image_path(row, enhanced=True)
        if path is None:
            raise HTTPException(status_code=404, detail="抓拍图不可用")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/unknown/{candidate_id}/crop")
    def unknown_crop(candidate_id: str):
        _, det = _pending_detection(candidate_id)
        data = _enhanced_crop_bytes(det)
        if data is None:
            raise HTTPException(status_code=404, detail="裁剪图不可用")
        return Response(content=data, media_type="image/jpeg")

    @app.get("/api/unknown/{candidate_id}/photo")
    def unknown_photo(candidate_id: str):
        path = unknowns.PHOTO_DIR / f"{candidate_id}.jpg"
        if not path.exists():
            raise HTTPException(status_code=404, detail="物品照片不存在")
        return FileResponse(path, media_type="image/jpeg")

    # ---------------- 48h 连续观察状态 ----------------
    @app.get("/api/long-observe")
    def long_observe_status():
        return long_status.summary()

    @app.get("/api/long-observe/latest-image")
    def long_observe_latest_image():
        path = long_status.latest_image()
        if path is None:
            raise HTTPException(status_code=404, detail="还没有连续观察帧")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # ---------------- 历史图片实验室 ----------------
    @app.get("/api/history/stats")
    def history_stats():
        return {"ok": True, "stats": history_lab.scan().to_dict()}

    @app.get("/api/history/batches")
    def history_batches(limit: int = 20):
        return {"ok": True, "batches": history_lab.list_batches(max(1, min(limit, 100)))}

    @app.post("/api/history/batches")
    def create_history_batch(req: HistoryBatchRequest):
        try:
            batch = history_lab.create_batch(
                name=req.name,
                time_from=req.time_from,
                time_to=req.time_to,
                limit=req.limit,
                concurrency=req.concurrency,
                mode=req.mode,
                authorize_cloud=req.authorize_cloud,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        history_lab.resume(int(batch["id"]))
        return {"ok": True, "batch": history_lab.batch(int(batch["id"]))}

    @app.get("/api/history/batches/{batch_id}")
    def history_batch_detail(batch_id: int):
        batch = history_lab.batch(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="历史批次不存在")
        return {"ok": True, "batch": batch}

    @app.post("/api/history/batches/{batch_id}/pause")
    def pause_history_batch(batch_id: int):
        batch = history_lab.pause(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="历史批次不存在")
        return {"ok": True, "batch": batch}

    @app.post("/api/history/batches/{batch_id}/resume")
    def resume_history_batch(batch_id: int):
        batch = history_lab.resume(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="历史批次不存在")
        return {"ok": True, "batch": batch}

    @app.get("/api/history/items/{item_id}/image")
    def history_item_image(item_id: int, kind: str = "privacy"):
        with db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM history_batch_items WHERE id=?", (item_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="历史项不存在")
        try:
            payload = json.loads(row["result_json"] or "{}")
        except ValueError:
            payload = {}
        key = {"original": "original_image", "privacy": "privacy_image", "enhanced": "enhanced_image"}.get(
            kind, "privacy_image"
        )
        path = Path(str(payload.get(key) or ""))
        if kind == "original" and not str(payload.get(key) or ""):
            path = Path(str(row["source_path"]))
        if not str(path) or not path.is_file():
            raise HTTPException(status_code=404, detail="图像不存在")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # ---------------- 查询 ----------------
    @app.post("/api/query")
    def query(req: QueryRequest):
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="查询不能为空")
        try:
            payload = answer_query(db, cfg, catalog, regions, text)
        except Exception as exc:
            log.exception("查询失败")
            try:
                recorder.record_query_failure(text, f"{type(exc).__name__}: {exc}")
            except Exception:
                log.exception("写入查询失败验收事件失败")
            raise HTTPException(status_code=500, detail=f"查询失败: {type(exc).__name__}: {exc}")
        try:
            recorder.record_query(payload)
        except Exception:
            log.exception("写入查询验收事件失败")
        return payload

    @app.get("/api/query/parse")
    def parse(text: str = Query(..., min_length=1, max_length=200)):
        return parse_query(text, catalog, regions, cfg.app.tz).to_dict()

    # ---------------- 物品与历史 ----------------
    def _cover_url(track: dict) -> str | None:
        return f"/api/objects/{int(track['id'])}/cover" if track.get("cover_image_path") else None

    @app.post("/api/objects")
    async def create_object(
        name: str = Form(...),
        class_zh: str = Form(...),
        description: str = Form(""),
        image: UploadFile | None = File(None),
    ):
        name = (name or "").strip()
        class_zh = (class_zh or "").strip()
        description = (description or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="物品名称不能为空")
        if len(name) > 60:
            raise HTTPException(status_code=400, detail="物品名称过长（最多 60 字）")
        if len(description) > 1000:
            raise HTTPException(status_code=400, detail="描述过长（最多 1000 字）")
        class_id = pipeline.class_ids.get(class_zh)
        if class_id is None:
            raise HTTPException(
                status_code=400,
                detail=f"不支持的类别：{class_zh}；可用类别：{', '.join(sorted(pipeline.class_ids))}",
            )
        if image is None:
            raise HTTPException(status_code=400, detail="请至少上传一张物品照片，用于建立视觉身份")
        data = await image.read()
        if not data or len(data) > 10 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="图片为空或超过 10MB")
        if not (data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")):
            raise HTTPException(status_code=400, detail="图片必须是 JPEG 或 PNG")
        try:
            pil = Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:
            raise HTTPException(status_code=400, detail="图片无法解码")
        try:
            emb = pipeline.embedder.embed([pil])[0]
            color_hex, color_name, hist = color_features(pil)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"视觉特征模型不可用：{exc}")
        track_id = db.create_track(
            class_id=class_id,
            label=name,
            color=color_name,
            color_hex=color_hex,
            prototype=emb,
            color_hist=hist,
            seen_iso=utc_now_iso(),
            capture_id=None,
            region_id=None,
            user_confirmed=True,
        )
        cover_dir = Path(cfg.data_dir) / "object_covers"
        cover_dir.mkdir(parents=True, exist_ok=True)
        ext = "png" if data.startswith(b"\x89PNG") else "jpg"
        cover_path = cover_dir / f"{track_id}_{int(time.time())}.{ext}"
        cover_path.write_bytes(data)
        with db.connect() as conn:
            conn.execute(
                "UPDATE tracks SET user_created=1, description=?, cover_image_path=? WHERE id=?",
                (description or None, str(cover_path), track_id),
            )
        track = db.get_track(track_id) or {}
        return {
            "ok": True,
            "object": {
                "track_id": track_id,
                "label": name,
                "class_zh": class_zh,
                "description": description or None,
                "cover_url": f"/api/objects/{track_id}/cover",
                "user_created": True,
            },
        }

    @app.patch("/api/objects/{object_id}")
    def update_object(object_id: int, req: ObjectUpdateRequest):
        track = db.get_track(object_id)
        if track is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        sets: list[str] = []
        params: list[object] = []
        changes: dict[str, object] = {}
        if req.name is not None:
            name = req.name.strip()
            if not name or len(name) > 60:
                raise HTTPException(status_code=400, detail="名称不能为空且最多 60 字")
            sets.append("label=?")
            params.append(name)
            changes["name"] = name
        if req.description is not None:
            description = req.description.strip()
            if len(description) > 1000:
                raise HTTPException(status_code=400, detail="描述最多 1000 字")
            sets.append("description=?")
            params.append(description or None)
            changes["description"] = description or None
        if req.class_zh is not None:
            class_id = pipeline.class_ids.get(req.class_zh.strip())
            if class_id is None:
                raise HTTPException(status_code=400, detail="不支持的类别")
            sets.append("class_id=?")
            params.append(class_id)
            changes["class_zh"] = req.class_zh.strip()
        if not sets:
            return {"ok": True, "object": {"track_id": object_id}}
        params.append(int(object_id))
        with db.connect() as conn:
            conn.execute(f"UPDATE tracks SET {','.join(sets)} WHERE id=?", params)
        db.add_track_event("edited", track_id=object_id, detail={"fields": list(changes)})
        track = db.get_track(object_id) or {}
        return {
            "ok": True,
            "object": {
                "track_id": object_id,
                "label": track.get("label"),
                "description": track.get("description"),
                "class_zh": track.get("name_zh"),
                "cover_url": _cover_url(track),
                "status": track.get("status"),
            },
        }

    @app.delete("/api/objects/{object_id}")
    def archive_object(object_id: int):
        track = db.get_track(object_id)
        if track is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        if track.get("status") != "archived":
            with db.connect() as conn:
                conn.execute("UPDATE tracks SET status='archived' WHERE id=?", (int(object_id),))
            db.add_track_event("archived", track_id=object_id, detail={"from": track.get("status")})
        return {"ok": True, "object_id": object_id, "status": "archived"}

    @app.post("/api/objects/{object_id}/restore")
    def restore_object(object_id: int):
        track = db.get_track(object_id)
        if track is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        if track.get("status") != "active":
            with db.connect() as conn:
                conn.execute("UPDATE tracks SET status='active' WHERE id=?", (int(object_id),))
            db.add_track_event("restored", track_id=object_id, detail={"from": track.get("status")})
        return {"ok": True, "object_id": object_id, "status": "active"}

    @app.get("/api/objects/duplicates")
    def object_duplicates(limit: int = 20):
        limit = max(1, min(limit, 50))
        pairs = find_duplicate_candidates(db, cfg, limit=limit)
        return {"ok": True, "pairs": pairs, "note": "只提示，需用户确认后合并；不会自动合并"}

    @app.post("/api/devices/register")
    def register_device(req: DeviceRegisterRequest):
        try:
            device = devices.register(
                device_id=req.device_id, label=req.label, source_type=req.source_type
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "device": device, "auth": "local_registry_only"}

    @app.get("/api/devices")
    def list_devices(limit: int = 50):
        return {"ok": True, "devices": devices.list(limit=limit), "auth": "local_registry_only"}

    @app.get("/api/objects/{object_id}/cover")
    def object_cover(object_id: int):
        track = db.get_track(object_id)
        if track is None or not track.get("cover_image_path"):
            raise HTTPException(status_code=404, detail="物品建档照片不存在")
        path = Path(track["cover_image_path"])
        if not path.is_absolute():
            path = REPO_ROOT / path
        if not path.exists():
            raise HTTPException(status_code=404, detail="物品建档照片文件不存在")
        media = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        return FileResponse(path, media_type=media)

    @app.get("/api/objects")
    def objects(limit: int = 100, status: str = "active"):
        rows = db.list_tracks(status=status, limit=limit)
        out = []
        for track in rows:
            dets = db.detections_for_track(int(track["id"]), limit=1)
            last = dets[0] if dets else None
            from .query import _result_from_track

            out.append(_result_from_track(db, cfg, track, last) if last else {
                "track_id": track["id"], "label": track.get("label") or track.get("name_zh"),
                "class_zh": track.get("name_zh"), "zone": track.get("last_region_name") or "未分区",
                "time_local": None, "time_synced": False, "sightings": 0,
            })
            if out:
                out[-1]["description"] = track.get("description")
                out[-1]["cover_url"] = _cover_url(track)
                out[-1]["user_created"] = bool(track.get("user_created"))
                out[-1]["object_uid"] = track.get("object_uid")
                out[-1]["lifecycle_status"] = track.get("lifecycle_status") or "ACTIVE"
                out[-1]["movement_status"] = track.get("movement_status") or "UNKNOWN"
        return {"ok": True, "objects": out}

    @app.get("/api/tracks/{track_id}")
    def track_detail(track_id: int):
        track = db.get_track(track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        dets = db.detections_for_track(track_id, limit=50)
        det_rows = []
        for d in dets:
            row = {
                "detection_id": d["id"],
                "capture_id": d["capture_id"],
                "time_local": d.get("captured_at_local"),
                "time_utc": d.get("captured_at_utc"),
                "time_synced": bool(d.get("time_synced")),
                "zone": d.get("region_name"),
                "confidence": d.get("conf"),
                "link_score": d.get("link_score"),
                "link_status": d.get("link_status"),
                "source_kind": d.get("source_kind") or "unknown",
                "bbox_norm": [float(v) for v in str(d.get("bbox_norm") or "0,0,1,1").split(",")],
                "image_url": f"/api/captures/{d['capture_id']}/image",
                "crop_url": f"/api/detections/{d['id']}/crop?enhanced=1",
                "candidates": db.link_candidates(d["id"]),
                "track_events": db.track_events(int(d["track_id"]), limit=20)
                if d.get("track_id")
                else [],
            }
            pending = db.pending_link_for_detection(int(d["id"]))
            if pending is not None:
                row["pending_link_id"] = pending["id"]
            det_rows.append(row)
        source_kinds = sorted({str(r["source_kind"]) for r in det_rows})
        return {
            "ok": True,
            "track": {
                "id": track["id"],
                "label": track.get("label"),
                "class_zh": track.get("name_zh"),
                "color": track.get("color"),
                "status": track.get("status"),
                "first_seen_utc": track.get("first_seen_utc"),
                "last_seen_utc": track.get("last_seen_utc"),
                "sightings": db.track_sighting_count(track_id),
                "region_history": db.track_region_history(track_id),
                "source_kinds": source_kinds,
                "mixed_sources": len(source_kinds) > 1,
                "events": db.track_events(track_id, limit=50),
                "last_confirmed_seen_at": track.get("last_confirmed_seen_at"),
                "last_seen_location": track.get("last_seen_location"),
                "last_confirmed_move_at": track.get("last_confirmed_move_at"),
                "last_confirmed_move_location": track.get("last_confirmed_move_location"),
                "last_confirmed_move_event_id": track.get("last_confirmed_move_event_id"),
                "object_uid": track.get("object_uid"),
                "lifecycle_status": track.get("lifecycle_status") or "ACTIVE",
                "movement_status": track.get("movement_status") or "UNKNOWN",
                "first_observation": (lifecycle.object_history(track_id, move_limit=1) or {}).get("first_observation"),
                "lifecycle_events": db.lifecycle_events(track_id, limit=20),
                "habit_stats": lifecycle.habit_stats(track_id),
                "ai_inferences": lifecycle.ai_inferences(track_id),
                "memory_stats": position_memory.stats(track_id),
                "move_events": [
                    _event_public(e) for e in memory_events.list_events(object_id=track_id, limit=20)
                ],
                "logs": user_logs.list(track_id, limit=20),
                "description": track.get("description"),
                "cover_url": _cover_url(track),
                "user_created": bool(track.get("user_created")),
            },
            "detections": det_rows,
        }

    @app.post("/api/tracks/{track_id}/label")
    def set_label(track_id: int, req: LabelRequest):
        if db.get_track(track_id) is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        db.update_track_label(track_id, req.label.strip())
        return {"ok": True, "track_id": track_id, "label": req.label.strip()}

    @app.post("/api/tracks/merge")
    def merge_tracks(req: MergeRequest):
        if db.get_track(req.source_track_id) is None or db.get_track(req.target_track_id) is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        db.merge_tracks(req.source_track_id, req.target_track_id)
        db.add_feedback(None, req.target_track_id, "confirm", {"merged_from": req.source_track_id})
        return {"ok": True, "target_track_id": req.target_track_id}

    # ---------------- 位置记忆 / 长期移动事件 / 用户日志 ----------------
    def _event_public(event: dict) -> dict:
        item = dict(event)
        det_id = item.get("evidence_detection_id")
        cap_id = item.get("evidence_capture_id")
        if det_id:
            item["crop_url"] = f"/api/detections/{int(det_id)}/crop?enhanced=1"
        if cap_id:
            item["image_url"] = f"/api/captures/{int(cap_id)}/image"
        item.pop("evidence_crop_path", None)
        return item

    def _crop_bytes_for_detection(detection_id: int | None) -> bytes | None:
        if not detection_id:
            return None
        with db.connect() as conn:
            row = conn.execute(
                "SELECT crop_path FROM detections WHERE id=?", (int(detection_id),)
            ).fetchone()
        if not row or not row["crop_path"]:
            return None
        path = Path(row["crop_path"])
        if not path.is_absolute():
            path = REPO_ROOT / path
        try:
            return path.read_bytes() if path.exists() else None
        except OSError:
            return None

    @app.post("/api/backup")
    def create_backup():
        try:
            result = backups.create(label="manual")
        except BackupError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        return {"ok": True, "backup": result}

    @app.get("/api/backup/list")
    def list_backups():
        return {"ok": True, "backups": backups.list(), "keep": backups.keep}

    @app.get("/api/observe/items")
    def observe_items(limit: int = 100, move_limit: int = 3):
        """最近观察页下方：按物品身份归类的首见/最后观察/移动记录。"""
        data = lifecycle.grouped_objects(
            move_limit=max(1, min(move_limit, 50)),
            limit=max(1, min(limit, 500)),
        )
        return {"ok": True, **data}

    @app.get("/api/objects/{object_id}/movements")
    def object_movements(object_id: int, move_limit: int = 50):
        data = lifecycle.object_history(object_id, move_limit=max(1, min(move_limit, 500)))
        if data is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        return {"ok": True, **data}

    @app.get("/api/objects/{object_id}/habits")
    def object_habits(object_id: int):
        if db.get_track(object_id) is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        return {
            "ok": True,
            "habits": lifecycle.habit_stats(object_id),
            "ai_inferences": lifecycle.ai_inferences(object_id),
            "note": "AI 推断单独保存，不冒充最后一次真实观察",
        }

    @app.get("/api/diagnostics/consistency")
    def diagnostics_consistency():
        """统计口径诊断：不拼数字，直接读取各表真实状态。"""
        with db.connect() as conn:
            last_cap = conn.execute(
                "SELECT id, captured_at_utc, detections_count, status, privacy_status,"
                " processing_status FROM captures ORDER BY id DESC LIMIT 1"
            ).fetchone()
            legacy_recorded = conn.execute(
                "SELECT COUNT(*) AS n FROM captures WHERE status='recorded'"
            ).fetchone()["n"]
            system_events = conn.execute("SELECT COUNT(*) AS n FROM track_events").fetchone()["n"]
            user_logs_count = conn.execute(
                "SELECT COUNT(*) AS n FROM user_logs WHERE deleted_at_utc IS NULL"
            ).fetchone()["n"]
        grouped = lifecycle.grouped_objects(move_limit=3, limit=500)
        return {
            "ok": True,
            "latest_capture": dict(last_cap) if last_cap else None,
            "object_groups": len(grouped["items"]),
            "pending_identity": grouped["pending_identity_count"],
            "system_events": int(system_events),
            "user_logs": int(user_logs_count),
            "capture_only_frames": int(legacy_recorded),
            "notes": [
                "最近观察顶部是最后一张 capture，可能是 capture-only 帧，所以 detections_count=0 是真实状态",
                "下方物品记录按 Object ID 聚合，来自历史已识别 detection，不代表最新一帧",
                "物品日志把用户日志和系统观察事件分开读取，数量不同不是前端丢失",
            ],
        }

    @app.get("/api/lifecycle/status")
    def lifecycle_status():
        rows = []
        for track in db.list_tracks(status="active", limit=500):
            rows.append(
                {
                    "object_id": track["id"],
                    "object_uid": track.get("object_uid"),
                    "label": track.get("label") or track.get("name_zh"),
                    "lifecycle_status": track.get("lifecycle_status") or "ACTIVE",
                    "movement_status": track.get("movement_status") or "UNKNOWN",
                    "evidence": lifecycle.evidence_for(track),
                }
            )
        return {
            "ok": True,
            "config": cfg.public_dict().get("lifecycle"),
            "last_opportunity": db.last_opportunity(cfg.lifecycle.valid_sources),
            "objects": rows,
        }

    @app.post("/api/lifecycle/refresh")
    def lifecycle_refresh():
        return {"ok": True, **lifecycle.refresh()}

    @app.get("/api/memory/storage")
    def memory_storage():
        return {"ok": True, "storage": position_memory.storage_config()}

    @app.put("/api/memory/storage")
    def set_memory_storage(req: MemoryStorageRequest):
        try:
            storage = position_memory.set_max_storage_bytes(req.max_storage_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "storage": storage}

    @app.get("/api/memory/stats")
    def memory_stats(object_id: int | None = None):
        if object_id is not None and db.get_track(object_id) is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        return {
            "ok": True,
            "stats": position_memory.stats(object_id),
            "storage": position_memory.storage_config(),
        }

    @app.get("/api/memory/events/long-term")
    def long_term_events(limit: int = 10):
        events = memory_events.long_term_events(limit=max(1, min(limit, 50)))
        return {
            "ok": True,
            "threshold_days": float(cfg.memory.long_gap_threshold_days),
            "events": [_event_public(e) for e in events],
        }

    @app.get("/api/memory/events")
    def memory_event_list(
        limit: int = 30,
        object_id: int | None = None,
        min_gap_days: float | None = None,
        status: str = "active",
    ):
        events = memory_events.list_events(
            limit=max(1, min(limit, 100)),
            object_id=object_id,
            min_gap_days=min_gap_days,
            status=status or None,
        )
        return {"ok": True, "events": [_event_public(e) for e in events]}

    @app.get("/api/memory/events/{event_id}")
    def memory_event_detail(event_id: int):
        event = memory_events.event_detail(event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="长期记忆事件不存在")
        return {"ok": True, "event": _event_public(event)}

    @app.post("/api/memory/events/{event_id}/seen")
    def memory_event_seen(event_id: int):
        event = memory_events.mark_seen(event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="长期记忆事件不存在")
        return {"ok": True, "event": _event_public(event)}

    @app.post("/api/memory/events/{event_id}/dismiss")
    def memory_event_dismiss(event_id: int):
        event = memory_events.dismiss_event(event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="长期记忆事件不存在")
        return {"ok": True, "event": _event_public(event)}

    @app.get("/api/objects/{object_id}/logs")
    def list_user_logs(object_id: int, limit: int = 50):
        if db.get_track(object_id) is None:
            raise HTTPException(status_code=404, detail="物品不存在")
        return {
            "ok": True,
            "object_id": object_id,
            "logs": user_logs.list(object_id, limit=max(1, min(limit, 200))),
        }

    @app.post("/api/objects/{object_id}/logs")
    async def create_user_log(
        object_id: int,
        body: str = Form(...),
        title: str | None = Form(None),
        related_event_id: int | None = Form(None),
        is_pinned: bool = Form(False),
        image: UploadFile | None = File(None),
    ):
        image_bytes = await image.read() if image is not None else None
        try:
            log = user_logs.create(
                object_id=object_id,
                body=body,
                title=title,
                image=image_bytes,
                related_event_id=related_event_id,
                is_pinned=is_pinned,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="物品不存在")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "log": log}

    @app.get("/api/objects/{object_id}/logs/{log_id}/image")
    def user_log_image(object_id: int, log_id: int):
        log = user_logs.get(log_id, include_deleted=True)
        if log is None or int(log["object_id"]) != int(object_id):
            raise HTTPException(status_code=404, detail="日志不存在")
        path = user_logs.image_file(log_id)
        if path is None:
            raise HTTPException(status_code=404, detail="日志图片不存在")
        media = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        return FileResponse(path, media_type=media)

    @app.get("/api/logs")
    def all_user_logs(limit: int = 100):
        return {
            "ok": True,
            "logs": user_logs.list_all(limit=max(1, min(limit, 500))),
        }

    @app.get("/api/logs/stream")
    def logs_stream(limit: int = 100):
        """用户日志 + 系统观察事件分开返回；系统事件不冒充用户日志。"""
        limit = max(1, min(limit, 300))
        users = user_logs.list_all(limit=limit)
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT e.id, e.kind, e.track_id, e.detection_id, e.capture_id, e.score,"
                " e.created_at_utc, t.label, oc.name_zh"
                " FROM track_events e LEFT JOIN tracks t ON t.id=e.track_id"
                " LEFT JOIN object_classes oc ON oc.id=t.class_id"
                " ORDER BY e.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            life = conn.execute(
                "SELECT l.id, l.kind, l.object_id, l.event_at_utc, l.to_status,"
                " l.evidence_capture_id, t.label, oc.name_zh"
                " FROM lifecycle_events l LEFT JOIN tracks t ON t.id=l.object_id"
                " LEFT JOIN object_classes oc ON oc.id=t.class_id"
                " ORDER BY l.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            v8_events = conn.execute(
                "SELECT e.*, ob.display_name AS object_label"
                " FROM identity_events e LEFT JOIN objects ob ON ob.object_uid=e.object_uid"
                " ORDER BY e.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        events = []
        for r in rows:
            events.append(
                {
                    "id": f"track-{r['id']}",
                    "kind": "system",
                    "event_type": r["kind"],
                    "object_id": r["track_id"],
                    "object_label": r["label"] or r["name_zh"] or "物品",
                    "title": {
                        "created": "首次建立物品身份",
                        "matched": "再次观察到物品",
                        "pending": "身份待确认",
                        "link_confirmed": "确认历史挂起观测",
                        "merged": "合并重复身份",
                        "edited": "编辑物品档案",
                        "archived": "归档物品",
                        "restored": "恢复物品档案",
                    }.get(r["kind"], f"系统事件：{r['kind']}"),
                    "body": f"关联检测 #{r['detection_id']}" if r["detection_id"] else "",
                    "created_at_utc": r["created_at_utc"],
                    "capture_id": r["capture_id"],
                    "image_url": f"/api/captures/{r['capture_id']}/image" if r["capture_id"] else None,
                }
            )
        for r in life:
            events.append(
                {
                    "id": f"life-{r['id']}",
                    "kind": "system",
                    "event_type": r["kind"],
                    "object_id": r["object_id"],
                    "object_label": r["label"] or r["name_zh"] or "物品",
                    "title": "物品失效" if r["kind"] == "became_inactive" else "失效物品重新出现",
                    "body": f"状态：{r['to_status']}",
                    "created_at_utc": r["event_at_utc"],
                    "capture_id": r["evidence_capture_id"],
                    "image_url": f"/api/captures/{r['evidence_capture_id']}/image" if r["evidence_capture_id"] else None,
                }
            )
        for r in v8_events:
            events.append(
                {
                    "id": f"v8-{r['event_uid']}",
                    "kind": "system",
                    "event_type": r["event_type"],
                    "object_id": r["object_uid"],
                    "object_label": r["object_label"] or r["object_uid"] or "物品",
                    "title": {
                        "object_created": "创建正式 Object",
                        "observation_auto_linked": "观察自动关联已有 Object",
                        "history_backfill_linked": "历史观察回溯关联",
                        "identity_candidate_accepted": "接受身份候选",
                        "identity_candidate_rejected": "拒绝身份候选",
                        "objects_merged": "合并 Object",
                        "object_split": "拆分 Object",
                        "claim_undone": "撤销认领",
                        "observation_reassigned": "Observation 重新归属",
                        "object_edited": "编辑 Object",
                    }.get(r["event_type"], f"v8 身份事件：{r['event_type']}"),
                    "body": f"Observation {r['observation_uid'] or ''}".strip(),
                    "created_at_utc": r["created_at_utc"],
                    "capture_id": None,
                    "image_url": None,
                }
            )
        events.sort(key=lambda e: str(e.get("created_at_utc") or ""), reverse=True)
        return {
            "ok": True,
            "user_logs": users,
            "system_events": events[:limit],
            "note": "系统事件由本机观察链自动生成；用户日志由用户主动创建",
        }

    @app.get("/api/logs/{log_id}")
    def get_user_log(log_id: int):
        log = user_logs.get(log_id)
        if log is None:
            raise HTTPException(status_code=404, detail="日志不存在")
        return {"ok": True, "log": log}

    @app.patch("/api/logs/{log_id}")
    def update_user_log(log_id: int, req: LogUpdateRequest):
        try:
            log = user_logs.update(
                log_id,
                body=req.body,
                title=req.title,
                related_event_id=req.related_event_id,
                is_pinned=req.is_pinned,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="日志不存在")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "log": log}

    @app.delete("/api/logs/{log_id}")
    def delete_user_log(log_id: int, hard: bool = False):
        ok = user_logs.delete(log_id, hard=hard)
        if not ok:
            raise HTTPException(status_code=404, detail="日志不存在")
        return {"ok": True, "log_id": log_id, "hard": bool(hard)}

    @app.post("/api/feedback")
    def feedback(req: FeedbackRequest):
        if req.action not in {"confirm", "wrong_object", "wrong_region"}:
            raise HTTPException(status_code=400, detail="未知反馈类型")
        fid = db.add_feedback(req.detection_id, req.track_id, req.action, req.payload)
        return {"ok": True, "feedback_id": fid}

    # ---------------- 灰区挂起（身份关联待确认） ----------------
    def _pending_view(row: dict) -> dict:
        det = db.get_detection(int(row["detection_id"])) or {}
        return {
            "pending_link_id": row["id"],
            "detection_id": row["detection_id"],
            "capture_id": row["capture_id"],
            "class_zh": row.get("name_zh"),
            "status": row["status"],
            "best_track_id": row.get("best_track_id"),
            "best_score": row.get("best_score"),
            "second_score": row.get("second_score"),
            "margin": row.get("margin"),
            "reason": row.get("reason"),
            "created_at_utc": row.get("created_at_utc"),
            "source_kind": row.get("source_kind") or "unknown",
            "captured_at_local": row.get("captured_at_local"),
            "confidence": det.get("conf"),
            "bbox_norm": [float(v) for v in str(det.get("bbox_norm") or "0,0,1,1").split(",")],
            "crop_url": f"/api/detections/{row['detection_id']}/crop?enhanced=1",
            "image_url": f"/api/captures/{row['capture_id']}/image",
            "candidates": db.link_candidates(int(row["detection_id"])),
        }

    def _attach_detection_to_track(det: dict, track_id: int, method: str) -> None:
        """把一条已存在的观测挂到指定物品，并用它的外观更新物品原型。"""
        emb = (
            np.frombuffer(det["embedding"], dtype=np.float32) if det.get("embedding") else None
        )
        hist = (
            np.frombuffer(det["color_hist"], dtype=np.float32) if det.get("color_hist") else None
        )
        if emb is not None and hist is not None and emb.size > 0:
            db.update_track(
                track_id,
                emb,
                hist,
                None,
                det.get("color_hex"),
                det.get("captured_at_utc"),
                int(det["capture_id"]),
                det.get("region_id"),
                bbox_norm=det.get("bbox_norm"),
            )
            pipeline._remember_view(
                track_id,
                emb,
                hist,
                detection_id=int(det["id"]),
                bbox_norm=det.get("bbox_norm"),
                region_id=det.get("region_id"),
                observed_at_utc=det.get("captured_at_utc"),
            )
        db.attach_detection(
            int(det["id"]), track_id, float(det.get("link_score") or 0.0), method, "manual"
        )
        db.set_first_observation(
            track_id,
            capture_id=int(det["capture_id"]),
            detection_id=int(det["id"]),
            region_id=det.get("region_id"),
            region_name=det.get("region_name"),
            bbox_norm=det.get("bbox_norm"),
        )

    @app.get("/api/links/pending")
    def pending_links(limit: int = 50):
        rows = db.list_pending_links(limit=limit, status="pending")
        return {"ok": True, "pending": [_pending_view(r) for r in rows], "count": len(rows)}

    @app.post("/api/links/{pending_id}/confirm")
    def confirm_pending(pending_id: int, req: PendingConfirmRequest):
        row = db.get_pending_link(pending_id)
        if row is None:
            raise HTTPException(status_code=404, detail="待确认关联不存在")
        if row["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"该关联已处理（{row['status']}）")
        track_id = req.track_id if req.track_id is not None else row.get("best_track_id")
        if track_id is None:
            raise HTTPException(status_code=400, detail="没有可确认的候选物品，请指定 track_id")
        track_id = int(track_id)
        if db.get_track(track_id) is None:
            raise HTTPException(status_code=404, detail="目标物品不存在")
        det = db.get_detection(int(row["detection_id"]))
        if det is None:
            raise HTTPException(status_code=404, detail="观测记录不存在")
        _attach_detection_to_track(det, track_id, "pending_confirm")
        db.resolve_pending_link(pending_id, "confirmed", track_id)
        pipeline.record_confirmed_observation(
            track_id=track_id,
            detection_id=int(det["id"]),
            capture_id=int(det["capture_id"]),
            region_id=det.get("region_id"),
            region_name=det.get("region_name"),
            observed_at_utc=det.get("captured_at_utc"),
            confidence=det.get("conf"),
            roi_image=_crop_bytes_for_detection(int(det["id"])),
            feature_bytes=len(det.get("embedding") or b""),
        )
        db.add_track_event(
            "link_confirmed",
            track_id=track_id,
            detection_id=int(row["detection_id"]),
            capture_id=int(row["capture_id"]),
            score=row.get("best_score"),
            detail={"pending_link_id": pending_id, "method": "user_confirm"},
        )
        return {
            "ok": True,
            "pending_link_id": pending_id,
            "track_id": track_id,
            "status": "confirmed",
        }

    @app.post("/api/links/{pending_id}/reject")
    def reject_pending(pending_id: int, req: PendingRejectRequest):
        row = db.get_pending_link(pending_id)
        if row is None:
            raise HTTPException(status_code=404, detail="待确认关联不存在")
        if row["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"该关联已处理（{row['status']}）")
        det = db.get_detection(int(row["detection_id"]))
        if det is None:
            raise HTTPException(status_code=404, detail="观测记录不存在")
        new_track_id: int | None = None
        if req.create_new:
            emb = (
                np.frombuffer(det["embedding"], dtype=np.float32) if det.get("embedding") else None
            )
            hist = (
                np.frombuffer(det["color_hist"], dtype=np.float32)
                if det.get("color_hist")
                else np.zeros(0, dtype=np.float32)
            )
            if emb is None or emb.size == 0:
                raise HTTPException(status_code=409, detail="该观测缺少外观特征，无法建立物品档案")
            label = det.get("name_zh") or "物品"
            new_track_id = db.create_track(
                class_id=int(det["class_id"]),
                label=label,
                color=None,
                color_hex=det.get("color_hex"),
                prototype=emb,
                color_hist=hist,
                seen_iso=det.get("captured_at_utc"),
                capture_id=int(det["capture_id"]),
                region_id=det.get("region_id"),
                bbox_norm=det.get("bbox_norm"),
                user_confirmed=True,
                first_region_name=det.get("region_name"),
            )
            db.set_first_observation(
                new_track_id,
                capture_id=int(det["capture_id"]),
                detection_id=int(det["id"]),
                region_id=det.get("region_id"),
                region_name=det.get("region_name"),
                bbox_norm=det.get("bbox_norm"),
            )
            db.add_track_view(
                new_track_id,
                emb,
                hist,
                detection_id=int(det["id"]),
                bbox_norm=det.get("bbox_norm"),
                region_id=det.get("region_id"),
                observed_at_utc=det.get("captured_at_utc"),
            )
            db.attach_detection(
                int(det["id"]),
                new_track_id,
                float(det.get("link_score") or 0.0),
                "pending_reject_new",
                "manual",
            )
            db.add_track_event(
                "created",
                track_id=new_track_id,
                detection_id=int(det["id"]),
                capture_id=int(det["capture_id"]),
                score=0.0,
                detail={"source": "pending_reject", "pending_link_id": pending_id},
            )
            pipeline.record_confirmed_observation(
                track_id=new_track_id,
                detection_id=int(det["id"]),
                capture_id=int(det["capture_id"]),
                region_id=det.get("region_id"),
                region_name=det.get("region_name"),
                observed_at_utc=det.get("captured_at_utc"),
                confidence=det.get("conf"),
                roi_image=_crop_bytes_for_detection(int(det["id"])),
                feature_bytes=len(det.get("embedding") or b""),
            )
        db.resolve_pending_link(pending_id, "rejected", new_track_id)
        db.add_track_event(
            "link_rejected",
            track_id=new_track_id,
            detection_id=int(det["id"]),
            capture_id=int(det["capture_id"]),
            score=row.get("best_score"),
            detail={"pending_link_id": pending_id, "create_new": req.create_new},
        )
        return {
            "ok": True,
            "pending_link_id": pending_id,
            "status": "rejected",
            "new_track_id": new_track_id,
        }

    @app.get("/api/queries")
    def queries(limit: int = 10):
        rows = db.recent_queries(limit)
        for row in rows:
            row.pop("plan_json", None)
        return {"ok": True, "queries": rows}

    @app.get("/api/captures")
    def captures(limit: int = 20):
        rows = db.list_captures(limit)
        return {
            "ok": True,
            "captures": [
                {
                    "id": r["id"],
                    "captured_at_utc": r.get("captured_at_utc"),
                    "captured_at_local": r.get("captured_at_local"),
                    "time_synced": bool(r.get("time_synced")),
                    "time_source": r.get("time_source"),
                    "detections_count": r.get("det_count", r.get("detections_count")),
                    "image_url": f"/api/captures/{r['id']}/image",
                    "thumbnail_url": f"/api/captures/{r['id']}/image?thumb=1",
                    "status": r.get("status"),
                    "source_kind": r.get("source_kind") or "unknown",
                    "device_seq": r.get("device_seq"),
                    "device_seq_raw": r.get("device_seq_raw"),
                    "detect_ms": r.get("detect_ms"),
                    "process_ms": r.get("process_ms"),
                    "detect_error": r.get("detect_error"),
                    "task_id": r.get("task_id"),
                    "privacy_status": r.get("privacy_status"),
                    "processing_status": r.get("processing_status"),
                    "skip_reason": r.get("skip_reason"),
                    "enhanced_path": bool(r.get("enhanced_path")),
                }
                for r in rows
            ],
        }

    @app.get("/api/captures/{capture_id}")
    def capture_detail(capture_id: int):
        row = db.get_capture(capture_id)
        if row is None:
            raise HTTPException(status_code=404, detail="抓拍不存在")
        dets = db.detections_for_capture(capture_id)
        with db.connect() as conn:
            last_rec = conn.execute(
                "SELECT id, captured_at_local, captured_at_utc, detections_count"
                " FROM captures WHERE detections_count > 0 ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return {
            "ok": True,
            "last_recognized": dict(last_rec) if last_rec else None,
            "capture": {
                "id": row["id"],
                "captured_at_utc": row.get("captured_at_utc"),
                "captured_at_local": row.get("captured_at_local"),
                "time_synced": bool(row.get("time_synced")),
                "time_source": row.get("time_source"),
                "width": row.get("image_width"),
                "height": row.get("image_height"),
                "status": row.get("status"),
                "source_kind": row.get("source_kind") or "unknown",
                "source_ref": row.get("source_ref"),
                "device_seq": row.get("device_seq"),
                "device_seq_raw": row.get("device_seq_raw"),
                "detect_ms": row.get("detect_ms"),
                "embed_ms": row.get("embed_ms"),
                "process_ms": row.get("process_ms"),
                "detect_error": row.get("detect_error"),
                "quality": _quality_from_row(row),
                "task_id": row.get("task_id"),
                "privacy_status": row.get("privacy_status"),
                "privacy": _quality_from_row({"quality_json": row.get("privacy_json")}),
                "superres": _quality_from_row({"quality_json": row.get("superres_json")}),
                "processing_status": row.get("processing_status"),
                "processing_error": row.get("processing_error"),
                "skip_reason": row.get("skip_reason"),
                "phash": row.get("phash"),
                "scene_change_score": row.get("scene_change_score"),
                "vlm_provider": row.get("vlm_provider"),
                "vlm_model": row.get("vlm_model"),
                "vlm_observations": db.vlm_observations(capture_id, limit=5),
                "image_url": f"/api/captures/{capture_id}/image",
                "thumbnail_url": f"/api/captures/{capture_id}/image?thumb=1",
                "enhanced_image_url": f"/api/captures/{capture_id}/image?enhanced=1" if row.get("enhanced_path") else None,
                "enhanced_path": bool(row.get("enhanced_path")),
                "superres": _quality_from_row({"quality_json": row.get("superres_json")}),
            },
            "detections": [
                {
                    "detection_id": d["id"],
                    "track_id": d.get("track_id"),
                    "object_uid": d.get("object_uid"),
                    "pending_link_id": (db.pending_link_for_detection(int(d["id"])) or {}).get("id"),
                    "class_zh": d.get("track_label") or d.get("name_zh"),
                    "category": d.get("name_zh"),
                    "confidence": d.get("conf"),
                    "bbox_norm": [float(v) for v in str(d.get("bbox_norm") or "0,0,1,1").split(",")],
                    "region": d.get("region_name"),
                    "link_status": d.get("link_status"),
                    "link_score": d.get("link_score"),
                    "link_method": d.get("link_method"),
                    "candidates": db.link_candidates(int(d["id"])),
                    "source_kind": d.get("source_kind") or "unknown",
                    "crop_url": f"/api/detections/{d['id']}/crop?enhanced=1",
                    "original_crop_url": f"/api/detections/{d['id']}/crop",
                }
                for d in dets
            ],
        }

    # ---------------- 图像 ----------------
    def _quality_from_row(row: dict) -> dict | None:
        raw = row.get("quality_json")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except (TypeError, ValueError):
            return None

    def _capture_image_path(row: dict, *, enhanced: bool = False) -> Path | None:
        candidates = []
        if enhanced and row.get("enhanced_path"):
            candidates.append(row["enhanced_path"])
        if row.get("file_path"):
            candidates.append(row["file_path"])
        for raw in candidates:
            path = Path(str(raw))
            if not path.is_absolute():
                path = REPO_ROOT / path
            if path.exists():
                return path
        return None

    def _enhanced_crop_bytes(det: dict) -> bytes | None:
        """按归一化 bbox 从增强图重新裁剪；原图仍由 original_path 保留。"""
        row = db.get_capture(int(det["capture_id"])) if det.get("capture_id") else None
        if row is None:
            return None
        path = _capture_image_path(row, enhanced=True)
        if path is None:
            return None
        try:
            from PIL import Image as PILImage

            bbox = [float(v) for v in str(det.get("bbox_norm") or "0,0,1,1").split(",")]
            if len(bbox) != 4 or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
                return None
            with PILImage.open(path) as im:
                im = im.convert("RGB")
                w, h = im.size
                left = max(0, int(bbox[0] * w))
                top = max(0, int(bbox[1] * h))
                right = min(w, max(left + 1, int(bbox[2] * w)))
                bottom = min(h, max(top + 1, int(bbox[3] * h)))
                crop = im.crop((left, top, right, bottom))
                # 小目标在整图 2x 后仍可能只有一百多像素；展示层再做 ROI 2x，
                # 仅提升可读性，不改变识别已使用的整图增强证据。
                from .superres import enhance_if_needed

                for _ in range(2):
                    if max(crop.size) >= 480:
                        break
                    buf = io.BytesIO()
                    crop.save(buf, format="JPEG", quality=94)
                    data, _meta = enhance_if_needed(
                        buf.getvalue(), enabled=True, min_edge=1000,
                        quality_flags=[], max_scale=2,
                    )
                    with PILImage.open(io.BytesIO(data)) as up:
                        crop = up.convert("RGB")
                buf = io.BytesIO()
                crop.save(buf, format="JPEG", quality=92)
                return buf.getvalue()
        except Exception:
            log.exception("增强图裁剪失败")
            return None

    @app.get("/api/captures/{capture_id}/image")
    def capture_image(capture_id: int, thumb: int = 0, enhanced: int = 0):
        row = db.get_capture(capture_id)
        if row is None:
            raise HTTPException(status_code=404, detail="抓拍不存在")
        path = _capture_image_path(row, enhanced=bool(enhanced))
        if path is None:
            raise HTTPException(status_code=404, detail="图像文件已被清理")
        if thumb:
            cache = THUMB_DIR / f"{capture_id}{'_enhanced' if enhanced else ''}.jpg"
            if not cache.exists():
                try:
                    from PIL import Image

                    with Image.open(path) as im:
                        im.thumbnail((480, 480))
                        cache.parent.mkdir(parents=True, exist_ok=True)
                        im.convert("RGB").save(cache, format="JPEG", quality=82)
                except Exception:
                    return FileResponse(path, media_type="image/jpeg")
            return FileResponse(cache, media_type="image/jpeg")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/detections/{detection_id}/crop")
    def detection_crop(detection_id: int, enhanced: int = 0):
        det = db.get_detection(int(detection_id))
        if det is None:
            raise HTTPException(status_code=404, detail="裁剪图不存在")
        if enhanced:
            data = _enhanced_crop_bytes(det)
            if data:
                return Response(content=data, media_type="image/jpeg")
        path = Path(str(det.get("crop_path") or ""))
        if not path.is_absolute():
            path = REPO_ROOT / path
        if not path.exists():
            raise HTTPException(status_code=404, detail="裁剪图文件已被清理")
        return FileResponse(path, media_type="image/jpeg")

    # ---------------- 自动采集控制 ----------------
    @app.post("/api/record/start")
    def record_start(interval_seconds: float | None = None, max_frames: int | None = None):
        started = frame_recorder.start(interval_seconds=interval_seconds, max_frames=max_frames)
        return {"ok": True, "started": started, "status": frame_recorder.state.to_dict()}

    @app.post("/api/record/stop")
    def record_stop():
        stopped = frame_recorder.stop()
        return {"ok": True, "stopped": stopped, "status": frame_recorder.state.to_dict()}

    @app.get("/api/record/status")
    def record_status():
        latest = frame_recorder.latest()
        return {
            "ok": True,
            "status": frame_recorder.state.to_dict(),
            "latest": latest,
            "recent": frame_recorder.recent(),
        }

    @app.get("/api/record/latest/image")
    def record_latest_image():
        latest = frame_recorder.latest()
        if not latest:
            raise HTTPException(status_code=404, detail="还没有录制帧")
        path = Path(latest["file"])
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.exists():
            raise HTTPException(status_code=404, detail="录制帧文件不存在")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/api/record/analyze-latest")
    def record_analyze_latest():
        _legacy_write_allowed()
        latest = frame_recorder.latest()
        if not latest:
            raise HTTPException(status_code=404, detail="还没有录制帧")
        path = Path(latest["file"])
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.exists():
            raise HTTPException(status_code=404, detail="录制帧文件不存在")
        meta_dict = (latest.get("meta") or {}).copy()
        try:
            meta = CaptureMeta(**meta_dict)
        except TypeError as exc:
            raise HTTPException(status_code=500, detail=f"录制元数据损坏: {exc}") from exc
        result = pipeline.observe(path.read_bytes(), meta)
        return result.to_dict()

    @app.post("/api/service/start")
    def service_start():
        _legacy_write_allowed()
        if cfg.capture.source == "replay":
            try:
                continuous.source()
            except Exception as exc:
                raise HTTPException(status_code=503, detail=str(exc))
        db.meta_set("observe.paused", "0")
        result = continuous.start()
        app.state.auto_start_error = None
        try:
            recorder.record_service("service_start", result["service"])
        except Exception:
            log.exception("写入自动采集启动验收事件失败")
        return {"ok": True, "started": result["started"], "service": result["service"]}

    @app.post("/api/service/pause")
    def service_pause():
        result = continuous.pause()
        try:
            recorder.record_service("service_pause", result["service"])
        except Exception:
            log.exception("写入暂停观察验收事件失败")
        return {"ok": True, "paused": True, "service": result["service"]}

    @app.post("/api/service/resume")
    def service_resume():
        db.meta_set("observe.paused", "0")
        result = continuous.resume()
        app.state.auto_start_error = None
        try:
            recorder.record_service("service_start", result["service"])
        except Exception:
            log.exception("写入恢复观察验收事件失败")
        return {"ok": True, "started": result["started"], "service": result["service"]}

    @app.post("/api/observe/pause")
    def observe_pause(req: ObservePauseRequest):
        _legacy_write_allowed()
        if req.paused:
            result = continuous.pause()
        else:
            db.meta_set("observe.paused", "0")
            result = continuous.resume()
        return {"ok": True, "paused": bool(req.paused), "service": result["service"]}

    @app.post("/api/service/stop")
    def service_stop():
        result = continuous.stop()
        try:
            recorder.record_service("service_stop", result["service"])
        except Exception:
            log.exception("写入自动采集停止验收事件失败")
        return {"ok": True, "stopped": result["stopped"], "service": result["service"]}

    @app.get("/api/service/status")
    def service_status():
        return {"ok": True, "service": continuous.status()}

    @app.get("/api/tasks/latest")
    def latest_task():
        task = db.latest_capture_task()
        return {"ok": True, "task": task, "service": continuous.status()}

    @app.get("/api/tasks/{task_id}")
    def task_detail(task_id: str):
        task = db.get_capture_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="采集任务不存在")
        return {
            "ok": True,
            "task": task,
            "captures": db.captures_for_task(task_id, limit=50),
        }

    # ---------------- 真实设备探测 / 会话级切换 ----------------
    def _probe_device(url: str) -> dict:
        return Esp32Source(url, cfg.capture.esp32.timeout_seconds).probe()

    def _last_probe(ok: bool, url: str, summary: dict | None, error: str | None) -> dict:
        current = {
            "ok": bool(ok),
            "at": to_iso(utc_now()),
            "url": url,
            "summary": summary,
            "error": error,
        }
        app.state.last_probe = current
        if bool(ok):
            app.state.device_online = True
            app.state.auto_start_error = None
        else:
            app.state.device_online = False
            app.state.auto_start_error = error
        return current

    @app.post("/api/device/probe")
    def device_probe(req: ProbeRequest):
        if req.base_url:
            try:
                url = normalize_base_url(req.base_url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        elif cfg.capture.source != "esp32":
            raise HTTPException(
                status_code=400,
                detail=(
                    "当前采集源为图片回放（replay），没有可检查的真实设备。"
                    "请输入 ESP32 设备地址（例如 http://<设备IP>）后再检查连接，"
                    "或按页面“操作引导”配置 config/findy.local.yaml。"
                ),
            )
        else:
            try:
                url = normalize_base_url(cfg.capture.esp32.base_url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"配置的设备地址无效: {exc}")

        try:
            raw = _probe_device(url)
        except SourceError as exc:
            probe = _last_probe(False, url, None, str(exc))
            try:
                recorder.record_probe(False, url, None, str(exc))
            except Exception:
                log.exception("写入设备探测失败验收事件失败")
            return JSONResponse({"ok": False, "error": str(exc), "probe": probe}, status_code=503)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            probe = _last_probe(False, url, None, error)
            try:
                recorder.record_probe(False, url, None, error)
            except Exception:
                log.exception("写入设备探测失败验收事件失败")
            return JSONResponse({"ok": False, "error": error, "probe": probe}, status_code=503)

        summary = summarize_device_status(raw)
        probe = _last_probe(True, url, summary, None)
        try:
            recorder.record_probe(True, url, summary, None)
        except Exception:
            log.exception("写入设备探测验收事件失败")
        return {"ok": True, "probe": probe, "device": summary}

    @app.post("/api/device/connect")
    def device_connect(req: ConnectRequest):
        if continuous.state.state in {"STARTING","RUNNING","DEGRADED","STOPPING"}:
            raise HTTPException(status_code=409, detail="自动采集运行中，请先停止自动采集再切换设备")
        try:
            url = normalize_base_url(req.base_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        try:
            raw = _probe_device(url)
        except SourceError as exc:
            probe = _last_probe(False, url, None, str(exc))
            try:
                recorder.record_probe(False, url, None, str(exc))
                recorder.record_connect(False, url, None, str(exc))
            except Exception:
                log.exception("写入设备连接失败验收事件失败")
            return JSONResponse({"ok": False, "error": str(exc), "probe": probe}, status_code=503)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            probe = _last_probe(False, url, None, error)
            try:
                recorder.record_probe(False, url, None, error)
                recorder.record_connect(False, url, None, error)
            except Exception:
                log.exception("写入设备连接失败验收事件失败")
            return JSONResponse({"ok": False, "error": error, "probe": probe}, status_code=503)

        summary = summarize_device_status(raw)
        camera = summary.get("camera") or {}
        if camera.get("ready") is False:
            error = "设备可达，但摄像头未就绪（camera.ready=false），未切换采集源。"
            probe = _last_probe(False, url, summary, error)
            try:
                recorder.record_probe(False, url, summary, error)
                recorder.record_connect(False, url, summary, error)
            except Exception:
                log.exception("写入设备连接失败验收事件失败")
            return JSONResponse({"ok": False, "error": error, "probe": probe}, status_code=503)

        probe = _last_probe(True, url, summary, None)
        cfg.capture.source = "esp32"
        cfg.capture.esp32.base_url = url
        continuous.reset_source()
        service.reset_source()
        auto_started = False
        if (
            bool(getattr(cfg.capture, "auto_observe", True))
            and db.meta_get("observe.paused", "0") != "1"
            and not continuous.status().get("running")
        ):
            try:
                auto_started = bool(continuous.start().get("started"))
            except Exception:
                log.exception("设备连接后自动开始观察失败")
        try:
            recorder.record_probe(True, url, summary, None)
            recorder.record_connect(True, url, summary, None)
        except Exception:
            log.exception("写入设备连接验收事件失败")
        return {
            "ok": True,
            "probe": probe,
            "device": summary,
            "auto_started": auto_started,
            "source": {
                "type": cfg.capture.source,
                "esp32_url": cfg.capture.esp32.base_url,
                "configured_type": original_capture["source"],
                "runtime_override": True,
            },
            "note": (
                "已切换到真实设备采集，仅本次服务进程有效，不写入配置文件；"
                "重启服务后恢复 config/findy.yaml 的设置。"
            ),
        }

    @app.post("/api/source/reset")
    def source_reset():
        if continuous.state.state in {"STARTING", "RUNNING", "DEGRADED", "STOPPING"}:
            continuous.stop()
        cfg.capture.source = original_capture["source"]
        cfg.capture.esp32.base_url = original_capture["esp32_url"]
        continuous.reset_source()
        service.reset_source()
        return {
            "ok": True,
            "source": {
                "type": cfg.capture.source,
                "esp32_url": cfg.capture.esp32.base_url if cfg.capture.source == "esp32" else None,
                "configured_type": original_capture["source"],
                "runtime_override": False,
            },
            "note": "已恢复为启动时配置文件中的采集源。",
        }

    # ---------------- 端到端验收运行 ----------------
    def _system_snapshot() -> dict:
        pipe = pipeline.status()
        return {
            "warmup_done": app.state.warmup_done.is_set(),
            "detector": pipe.get("detector"),
            "embedder": pipe.get("embedder"),
            "model_errors": pipe.get("model_errors") or [],
            "db_ok": db.ping(),
            "service": continuous.status(),
            "observe": {
                "auto_observe": bool(getattr(cfg.capture, "auto_observe", True)),
                "paused": db.meta_get("observe.paused", "0") == "1",
                "device_online": bool(app.state.device_online)
                and not _camera_error(continuous.state.last_error),
                "auto_start_error": app.state.auto_start_error,
            },
            "source": {
                "type": cfg.capture.source,
                "configured_type": original_capture["source"],
                "esp32_url": cfg.capture.esp32.base_url,
                "runtime_override": (
                    cfg.capture.source != original_capture["source"]
                    or cfg.capture.esp32.base_url != original_capture["esp32_url"]
                ),
            },
            "device": {"last_probe": app.state.last_probe},
        }

    def _compute_overview(run: dict | None) -> dict:
        if not run:
            return evaluate_run(db, cfg, None, [])
        events = db.acceptance_events(int(run["id"]))
        pipe = pipeline.status()
        return evaluate_run(
            db,
            cfg,
            run,
            events,
            detector_status=pipe.get("detector"),
            embedder_status=pipe.get("embedder"),
            model_errors=pipe.get("model_errors") or [],
        )

    def _overview_for(run: dict | None) -> dict:
        if run and run.get("status") == "finished" and run.get("summary_json"):
            try:
                summary = json.loads(run["summary_json"])
                # 旧版本判定可能把 duplicate 旧帧误算为 PASS；版本不一致时重新计算，
                # 避免继续展示错误结论（历史 summary 仍保留在数据库中，不删除）。
                if summary.get("evaluator_version") == EVALUATOR_VERSION:
                    return summary
                log.info(
                    "验收运行 #%s 的判定版本为 %s，与当前 %s 不一致，重新计算",
                    run.get("id"),
                    summary.get("evaluator_version"),
                    EVALUATOR_VERSION,
                )
            except (TypeError, ValueError):
                log.warning("验收运行 #%s 的 summary_json 无法解析，改为实时计算", run.get("id"))
        return _compute_overview(run)

    def _acceptance_payload(run: dict | None = None) -> dict:
        current = run if run is not None else db.latest_acceptance_run()
        return {
            "ok": True,
            "run": public_run(current),
            "overview": _overview_for(current),
            "system": _system_snapshot(),
        }

    @app.get("/api/acceptance")
    def acceptance():
        return _acceptance_payload()

    @app.post("/api/acceptance/run/start")
    def acceptance_start(req: AcceptanceStartRequest):
        active = db.active_acceptance_run()
        if active:
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"已有进行中的验收运行 #{active['id']}，请先结束本轮验收。",
                    "run": public_run(active),
                },
                status_code=409,
            )
        if req.mode not in {"real_device", "replay_demo"}:
            raise HTTPException(status_code=400, detail=f"未知验收模式: {req.mode}")
        source_ref = (
            cfg.capture.esp32.base_url
            if cfg.capture.source == "esp32"
            else cfg.capture.replay.dir
        )
        run_id = db.create_acceptance_run(req.mode, cfg.capture.source, source_ref)
        run = db.get_acceptance_run(run_id)
        return _acceptance_payload(run)

    @app.post("/api/acceptance/run/{run_id}/finish")
    def acceptance_finish(run_id: int):
        run = db.get_acceptance_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="验收运行不存在")
        if run.get("status") == "running":
            overview = _compute_overview(run)
            db.finish_acceptance_run(run_id, overview)
            run = db.get_acceptance_run(run_id)
        return _acceptance_payload(run)

    @app.get("/api/acceptance/run/{run_id}/export")
    def acceptance_export(run_id: int):
        run = db.get_acceptance_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="验收运行不存在")
        events = db.acceptance_events(run_id)
        overview = _overview_for(run)
        payload = build_export(run, events, overview)
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        filename = f"findy-acceptance-run-{run_id}.json"
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return app


def _replay_remaining(service: AutoCaptureService) -> int | None:
    try:
        src = service.source()
        remaining = getattr(src, "remaining", None)
        return int(remaining()) if callable(remaining) else None
    except Exception:
        return None