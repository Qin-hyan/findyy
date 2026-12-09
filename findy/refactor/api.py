"""HTTP API for the v8 contract (``/api/v2``).

The legacy ``/api/*`` surface stays available for compatibility, but the
frontend should use these routes for Object/Observation/Identity operations.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from ..sources import CaptureMeta
from ..util import utc_now_iso
from .migrate import migration_status, run_shadow_migration
from .runtime import V8Runtime


class ClaimRequest(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    object_uid: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    backfill: bool = True


class CandidateDecision(BaseModel):
    reason: str = ""


class ObjectPatch(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=120)


class MergeRequest(BaseModel):
    source_object_uid: str


class SplitRequest(BaseModel):
    observation_uids: list[str] = Field(..., min_length=1)
    name: str | None = Field(default=None, max_length=80)


class ReassignRequest(BaseModel):
    object_uid: str
    reason: str = ""


class ArchiveRequest(BaseModel):
    archive: bool = True


class PrivacyRegionsBody(BaseModel):
    regions: list[dict[str, Any]] = Field(default_factory=list)


class CameraSettingsBody(BaseModel):
    device_name: str | None = Field(default=None, max_length=200)
    device_index: int | None = Field(default=None, ge=0, le=9)
    width: int | None = Field(default=None, ge=320, le=1920)
    height: int | None = Field(default=None, ge=240, le=1080)


def build_v2_router(runtime: V8Runtime, device_link=None) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["v8"])

    @router.get("/health")
    def health():
        return {"ok": runtime.db.ping(), "architecture": "v8", "time": utc_now_iso()}

    @router.get("/status")
    def status():
        return {"ok": True, **runtime.status()}

    # ---------------- capture ----------------
    @router.post("/captures")
    def capture_current(
        authorize_cloud: bool = Query(False, description="显式授权本帧整图上传云端 VLM"),
        process: bool = Query(True, description="同步执行 VLM/观察；false 时仅入队"),
        retain_original: bool = Query(False),
    ):
        try:
            frame = runtime.service.source().capture()
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"采集失败: {type(exc).__name__}: {exc}") from exc
        result = runtime.capture.capture(
            frame.jpeg,
            frame.meta,
            enqueue=False,
            retain_original=retain_original,
            cloud_authorized=authorize_cloud,
        )
        payload: dict[str, Any] = {"ok": bool(result.get("ok")), "capture": result.get("capture")}
        if result.get("ok") and process:
            payload["vision"] = runtime.vision.process_capture(int(result["capture_id"]))
        return payload

    @router.post("/captures/upload")
    async def upload_capture(
        file: UploadFile = File(...),
        captured_at_utc: str | None = Form(None),
        captured_at_local: str | None = Form(None),
        source_type: str = Form("upload"),
        device_id: str | None = Form(None),
        authorize_cloud: bool = Form(False),
        process: bool = Form(True),
        retain_original: bool = Form(False),
    ):
        if source_type not in {"upload", "android"}:
            raise HTTPException(status_code=400, detail="source_type 只支持 upload/android")
        data = await file.read()
        if not data:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(data) > 20 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="图片超过 20MB")
        meta = CaptureMeta(
            source=source_type,
            source_ref=(device_id or file.filename or source_type)[:200],
            camera_name=device_id or source_type,
            time_synced=bool(captured_at_utc),
            time_source="client" if captured_at_utc else "client_unsynced",
            captured_at_utc=captured_at_utc,
            captured_at_local=captured_at_local,
            device_id=(device_id or "").strip()[:64] or None,
        )
        try:
            result = runtime.capture.capture(
                data, meta, enqueue=False, retain_original=retain_original,
                cloud_authorized=authorize_cloud,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"图片无效: {exc}") from exc
        payload = {"ok": bool(result.get("ok")), "capture": result.get("capture"),
                   "privacy": result.get("privacy")}
        if result.get("ok") and process:
            payload["vision"] = runtime.vision.process_capture(int(result["capture_id"]))
        return payload

    @router.post("/captures/{capture_id}/process")
    def process_capture(capture_id: int, sync: bool = Query(True)):
        capture = runtime.db.get_capture(int(capture_id))
        if capture is None:
            raise HTTPException(status_code=404, detail="capture 不存在")
        if not sync:
            job = runtime.store.enqueue_vision_job(int(capture_id))
            runtime.db.update_capture_processing(int(capture_id), processing_status="v2_queued")
            return {"ok": True, "queued": True, "job": job}
        result = runtime.vision.process_capture(int(capture_id))
        return {"ok": bool(result.get("ok")), "result": result}

    @router.post("/vision/authorize")
    def authorize_vision(enabled: bool = Body(..., embed=True)):
        # 用户显式授权后才允许把已通过隐私校验的图像上传云端 VLM。
        # 持久化到 data/device_link.json，重启后保持用户选择。
        runtime.cfg.vision.v2_cloud_upload_authorized = bool(enabled)
        persisted = False
        if device_link is not None:
            try:
                device_link.set_upload_authorized(bool(enabled))
                persisted = True
            except Exception:
                persisted = False
        return {"ok": True, "authorized": bool(enabled), "persisted": persisted,
                "note": "仅上传已通过设备端隐私处理与主机校验的图像；未处理帧一律拒绝"}

    @router.get("/captures")
    def captures(limit: int = Query(20, ge=1, le=100)):
        rows = [r for r in runtime.db.list_captures(limit * 4) if str(r.get("pipeline_version")) == "v8"][:limit]
        out = []
        for row in rows:
            with runtime.db.connect() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) AS n FROM observations WHERE capture_id=?", (row["id"],)
                ).fetchone()["n"]
            out.append(
                {
                    **row,
                    "detections_count": int(count or 0),
                    "image_url": f"/api/v2/captures/{row['id']}/image",
                    "thumbnail_url": f"/api/v2/captures/{row['id']}/image?thumb=1",
                    "observations_count": int(count or 0),
                }
            )
        return {"ok": True, "captures": out}

    @router.get("/captures/{capture_id}")
    def capture_detail(capture_id: int):
        capture = runtime.db.get_capture(int(capture_id))
        if capture is None:
            raise HTTPException(status_code=404, detail="capture 不存在")
        vision = runtime.store.vision_result_for_capture(int(capture_id))
        observations = runtime.store.list_observations(limit=500)
        observations = [o for o in observations if int(o["capture_id"]) == int(capture_id)]
        cap = {
            **capture,
            "width": capture.get("image_width"),
            "height": capture.get("image_height"),
            "source": capture.get("source_ref"),
            "image_url": f"/api/v2/captures/{capture_id}/image",
            "thumbnail_url": f"/api/v2/captures/{capture_id}/image?thumb=1",
            "enhanced_image_url": (
                f"/api/v2/captures/{capture_id}/image?enhanced=1"
                if capture.get("enhanced_path") else None
            ),
        }
        detections = []
        for obs in observations:
            try:
                bbox = [float(v) for v in str(obs.get("bbox_norm") or "").split(",")]
            except ValueError:
                bbox = [0.0, 0.0, 1.0, 1.0]
            detections.append(
                {
                    "detection_id": obs["observation_uid"],
                    "observation_uid": obs["observation_uid"],
                    "track_id": obs.get("object_uid"),
                    "object_uid": obs.get("object_uid"),
                    "class": obs.get("category"),
                    "category": obs.get("category"),
                    "confidence": obs.get("confidence"),
                    "bbox_norm": bbox,
                    "bbox_px": None,
                    "region": obs.get("region_name"),
                    "link_status": obs.get("identity_status"),
                    "link_method": "v8",
                    "description": obs.get("description"),
                    "crop_url": f"/api/v2/observations/{obs['observation_uid']}/crop",
                    "source_kind": capture.get("source_kind"),
                }
            )
        return {
            "ok": True,
            "capture": cap,
            "vision": vision,
            "observations": observations,
            "detections": detections,
        }

    @router.get("/captures/{capture_id}/image")
    def capture_image(capture_id: int, thumb: int = 0, enhanced: int = 0):
        # 复用既有文件服务语义，但只允许 v8 capture 走此路径。
        from fastapi.responses import FileResponse
        from ..config import REPO_ROOT

        capture = runtime.db.get_capture(int(capture_id))
        if capture is None:
            raise HTTPException(status_code=404, detail="capture 不存在")
        raw = capture.get("enhanced_path") if enhanced and capture.get("enhanced_path") else capture.get("file_path")
        if not raw:
            raise HTTPException(status_code=404, detail="图像不存在")
        p = Path(raw)
        if not p.is_absolute():
            p = REPO_ROOT / p
        if not p.exists():
            raise HTTPException(status_code=404, detail="图像文件不存在")
        return FileResponse(p, media_type="image/jpeg")

    @router.get("/observations/{observation_uid}/crop")
    def observation_crop(observation_uid: str):
        from fastapi.responses import FileResponse
        from ..config import REPO_ROOT

        observation = runtime.store.get_observation(observation_uid)
        if observation is None or not observation.get("image_path"):
            raise HTTPException(status_code=404, detail="Observation 图像不存在")
        p = Path(observation["image_path"])
        if not p.is_absolute():
            p = REPO_ROOT / p
        if not p.exists():
            raise HTTPException(status_code=404, detail="裁剪图文件不存在")
        return FileResponse(p, media_type="image/jpeg")

    # ---------------- legacy-shaped read models for current UI ----------------
    def _object_card(obj: dict) -> dict:
        last = obj.get("last_observation") or {}
        return {
            "track_id": obj["object_uid"],
            "object_id": obj["object_id"],
            "object_uid": obj["object_uid"],
            "label": obj.get("display_name"),
            "name": obj.get("display_name"),
            "class_zh": obj.get("category"),
            "category": obj.get("category"),
            "description": obj.get("description"),
            "zone": last.get("region_name") or "未知",
            "time_local": last.get("observed_at_utc"),
            "time_synced": bool(last.get("observed_at_utc")),
            "sightings": obj.get("observation_count", 0),
            "observation_count": obj.get("observation_count", 0),
            "first_observed_at_utc": obj.get("first_observed_at_utc"),
            "last_observed_at_utc": obj.get("last_observed_at_utc"),
            "crop_url": f"/api/v2/observations/{last['observation_uid']}/crop" if last else None,
            "image_url": f"/api/v2/captures/{last['capture_id']}/image" if last else None,
            "capture_id": last.get("capture_id"),
            "detection_id": last.get("observation_uid"),
            "bbox_norm": (
                [float(v) for v in str(last.get("bbox_norm") or "").split(",")]
                if last.get("bbox_norm") else None
            ),
            "object_uid_stable": obj["object_uid"],
            "user_confirmed": bool(obj.get("user_confirmed")),
            "lifecycle_status": "ACTIVE" if obj.get("status") == "ACTIVE" else "INACTIVE",
            "movement_status": "UNKNOWN",
        }

    @router.get("/observe-items")
    def observe_items(limit: int = Query(100, ge=1, le=500)):
        summaries = runtime.memory.list_summaries(limit=limit)
        items = []
        for summary in summaries:
            obj = summary["object"]
            last = summary.get("last_observation") or {}
            first = summary.get("first_observation") or {}
            items.append(
                {
                    "object_id": obj["object_uid"],
                    "object_uid": obj["object_uid"],
                    "label": obj.get("display_name"),
                    "class_zh": obj.get("category"),
                    "lifecycle_status": "ACTIVE" if obj.get("status") == "ACTIVE" else "INACTIVE",
                    "movement_status": "MOVED_STABLE" if summary.get("move_count") else "NEVER_MOVED",
                    "sightings": summary.get("observation_count", 0),
                    "first_observation": {
                        "observation_uid": first.get("observation_uid"),
                        "capture_id": first.get("capture_id"),
                        "captured_at_utc": first.get("observed_at_utc"),
                        "captured_at_local": first.get("observed_at_utc"),
                        "time_synced": True,
                        "region": first.get("region_name"),
                        "bbox_norm": first.get("bbox_norm"),
                        "image_url": f"/api/v2/captures/{first['capture_id']}/image" if first else None,
                        "crop_url": f"/api/v2/observations/{first['observation_uid']}/crop" if first else None,
                    } if first else None,
                    "last_observation": {
                        "observation_uid": last.get("observation_uid"),
                        "capture_id": last.get("capture_id"),
                        "captured_at_utc": last.get("observed_at_utc"),
                        "captured_at_local": last.get("observed_at_utc"),
                        "time_synced": True,
                        "region": last.get("region_name"),
                        "bbox_norm": last.get("bbox_norm"),
                        "image_url": f"/api/v2/captures/{last['capture_id']}/image" if last else None,
                        "crop_url": f"/api/v2/observations/{last['observation_uid']}/crop" if last else None,
                    } if last else None,
                    "move_count": summary.get("move_count", 0),
                    "moves": summary.get("moves", []),
                    "last_move": summary.get("moves", [])[-1] if summary.get("moves") else None,
                }
            )
        return {"ok": True, "items": items, "pending_identity_count": runtime.status()["pending"]}

    # ---------------- 秩序卡（整理后对照） ----------------
    from .order_card import OrderCardService

    @router.post("/order-cards")
    def create_order_card(payload: dict = Body(default={})):
        service = OrderCardService(runtime.db)
        card = service.snapshot(
            name=str(payload.get("name") or ""),
            note=payload.get("note"),
        )
        return {"ok": True, "card": card}

    @router.get("/order-cards")
    def list_order_cards(limit: int = Query(20, ge=1, le=200)):
        service = OrderCardService(runtime.db)
        return {"ok": True, "cards": service.list_cards(limit=limit)}

    @router.get("/order-cards/{card_uid}")
    def get_order_card(card_uid: str):
        service = OrderCardService(runtime.db)
        card = service.get(card_uid)
        if card is None:
            raise HTTPException(status_code=404, detail="秩序卡不存在")
        return {"ok": True, "card": card}

    @router.get("/order-cards/{card_uid}/diff")
    def order_card_diff(card_uid: str):
        service = OrderCardService(runtime.db)
        try:
            diff = service.diff(card_uid)
        except KeyError:
            raise HTTPException(status_code=404, detail="秩序卡不存在") from None
        return {"ok": True, **diff.to_dict()}

    @router.get("/summary/today")
    def summary_today():
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(runtime.cfg.app.tz)
        now = datetime.now(tz)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        end = (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(timezone.utc)
        with runtime.db.connect() as conn:
            captures = conn.execute(
                "SELECT COUNT(*) AS n FROM captures WHERE received_at_utc >= ? AND received_at_utc < ?",
                (start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")),
            ).fetchone()["n"]
            observations = conn.execute(
                "SELECT COUNT(*) AS n FROM observations o JOIN captures c ON c.id=o.capture_id"
                " WHERE c.received_at_utc >= ? AND c.received_at_utc < ?",
                (start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")),
            ).fetchone()["n"]
            objects = conn.execute(
                "SELECT COUNT(DISTINCT o.object_uid) AS n FROM observations o"
                " JOIN objects ob ON ob.object_uid=o.object_uid"
                " WHERE o.object_uid IS NOT NULL AND ob.status='ACTIVE'"
            ).fetchone()["n"]
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM observations WHERE object_uid IS NULL"
                " AND identity_status IN ('unresolved','candidate','rejected')"
            ).fetchone()["n"]
            latest_rows = conn.execute(
                "SELECT o.object_uid, ob.display_name, o.observation_uid, o.capture_id,"
                " o.observed_at_utc, o.region_name, o.category,"
                " (SELECT image_path FROM observations x WHERE x.observation_uid=o.observation_uid) AS image_path"
                " FROM observations o JOIN objects ob ON ob.object_uid=o.object_uid"
                " JOIN captures c ON c.id=o.capture_id"
                " WHERE c.received_at_utc >= ? AND c.received_at_utc < ?"
                " AND o.object_uid IS NOT NULL AND ob.status='ACTIVE'"
                " ORDER BY o.observed_at_utc DESC, o.id DESC LIMIT 3",
                (start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")),
            ).fetchall()
            event_rows = conn.execute(
                "SELECT event_uid,event_type,object_uid,observation_uid,created_at_utc"
                " FROM identity_events ORDER BY id DESC LIMIT 5"
            ).fetchall()
        return {
            "ok": True,
            "date_local": now.date().isoformat(),
            "captures": int(captures),
            "detections": int(observations),
            "items_seen": int(objects),
            "new_items": 0,
            "pending_links": int(pending),
            "latest_items": [
                {
                    "track_id": r["object_uid"],
                    "object_uid": r["object_uid"],
                    "label": r["display_name"],
                    "class_zh": r["category"],
                    "time_local": r["observed_at_utc"],
                    "source_kind": (last.get("source_kind") if isinstance(last, dict) else None) or "edge",
                    "crop_url": f"/api/v2/observations/{r['observation_uid']}/crop",
                }
                for r in latest_rows
            ],
            "recent_events": [
                {
                    "id": r["event_uid"],
                    "kind": r["event_type"],
                    "track_id": r["object_uid"],
                    "label": r["object_uid"],
                    "created_at_utc": r["created_at_utc"],
                }
                for r in event_rows
            ],
            "note": "v8：按入库时间统计 capture/observation；未被确认的观察不冒充 Object",
        }

    @router.get("/search")
    def search(q: str = Query(..., min_length=1, max_length=200), limit: int = Query(20, ge=1, le=100)):
        needle = q.strip()
        with runtime.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM objects WHERE status='ACTIVE' AND (display_name LIKE ? OR category LIKE ?"
                " OR description LIKE ?) ORDER BY updated_at_utc DESC LIMIT ?",
                (f"%{needle}%", f"%{needle}%", f"%{needle}%", int(limit)),
            ).fetchall()
        return {"ok": True, "objects": [_object_card(runtime.store._object_view(dict(r))) for r in rows]}

    @router.post("/claims/{claim_uid}/undo")
    def undo_claim(claim_uid: str):
        try:
            return runtime.identity.undo_claim(claim_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # ---------------- service controls ----------------
    @router.get("/service/status")
    def service_status():
        return {"ok": True, "service": runtime.service.status()}

    @router.post("/service/start")
    def service_start():
        result = runtime.service.start()
        return {"ok": True, **result}

    @router.post("/service/stop")
    def service_stop():
        result = runtime.service.stop()
        return {"ok": True, **result}

    @router.post("/service/pause")
    def service_pause():
        return {"ok": True, **runtime.service.pause()}

    @router.post("/service/resume")
    def service_resume():
        return {"ok": True, **runtime.service.resume()}

    # ---------------- observations ----------------
    @router.get("/observations")
    def observations(
        object_uid: str | None = None,
        identity_status: str | None = None,
        recognition_status: str | None = None,
        limit: int = Query(50, ge=1, le=500),
        before_id: int | None = None,
    ):
        rows = runtime.store.list_observations(
            object_uid=object_uid,
            identity_status=identity_status,
            recognition_status=recognition_status,
            limit=limit,
            before_id=before_id,
        )
        for row in rows:
            row["candidates"] = runtime.store.list_candidates(row["observation_uid"])
        return {"ok": True, "items": rows, "count": len(rows)}

    @router.get("/observations/{observation_uid}")
    def observation_detail(observation_uid: str):
        row = runtime.store.get_observation(observation_uid)
        if row is None:
            raise HTTPException(status_code=404, detail="Observation 不存在")
        row["candidates"] = runtime.store.list_candidates(observation_uid, status=None)
        return {"ok": True, "observation": row}

    # ---------------- 语音（本地唤醒 + 提问） ----------------
    @router.get("/voice/status")
    def voice_status():
        if runtime.voice is None:
            raise HTTPException(status_code=503, detail="语音未启用（config.voice.enabled）")
        return {"ok": True, **runtime.voice.status()}

    @router.post("/voice/start")
    def voice_start():
        if runtime.voice is None:
            raise HTTPException(status_code=503, detail="语音未启用（config.voice.enabled）")
        try:
            return {"ok": True, **runtime.voice.start()}
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/voice/stop")
    def voice_stop():
        if runtime.voice is None:
            raise HTTPException(status_code=503, detail="语音未启用（config.voice.enabled）")
        return {"ok": True, **runtime.voice.stop()}

    @router.get("/voice/last")
    def voice_last():
        if runtime.voice is None:
            raise HTTPException(status_code=503, detail="语音未启用（config.voice.enabled）")
        return {"ok": True, "last": runtime.voice.last(), **runtime.voice.status()}

    # ---------------- 手动录入（把物品在镜头前转一圈） ----------------
    @router.post("/enroll/start")
    def enroll_start(payload: dict = Body(default={})):
        try:
            session = runtime.enrollment.start(
                name=str(payload.get("name") or ""),
                category=payload.get("category"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **session}

    @router.post("/enroll/capture")
    def enroll_capture(payload: dict = Body(default={})):
        session_id = str(payload.get("session_id") or "")
        try:
            return {"ok": True, **runtime.enrollment.capture_frame(session_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/enroll/capture_sequence")
    def enroll_capture_sequence(payload: dict = Body(default={})):
        """视频模式：连续录一小段，自动挑清晰、角度分散的帧。"""
        session_id = str(payload.get("session_id") or "")
        try:
            return {
                "ok": True,
                **runtime.enrollment.capture_sequence(
                    session_id,
                    seconds=float(payload.get("seconds") or 5.0),
                    max_frames=int(payload.get("max_frames") or 8),
                ),
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/enroll/finish")
    def enroll_finish(payload: dict = Body(default={})):
        session_id = str(payload.get("session_id") or "")
        try:
            return {"ok": True, **runtime.enrollment.finish(session_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/enroll/{session_id}")
    def enroll_status(session_id: str):
        try:
            session = runtime.enrollment.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, **session.to_dict()}

    # ---------------- 物品去重（同一件被起了不同名字） ----------------
    @router.get("/objects/duplicates")
    def object_duplicates(min_score: float = Query(0.68, ge=0.3, le=1.0), limit: int = Query(50, ge=1, le=200)):
        pairs = runtime.identity.find_duplicate_objects(min_score=min_score, limit=limit)
        return {
            "ok": True,
            "count": len(pairs),
            "pairs": [
                {
                    "source_uid": p["source"]["object_uid"],
                    "source_name": p["source"].get("display_name"),
                    "source_count": p["source"].get("observation_count"),
                    "target_uid": p["target"]["object_uid"],
                    "target_name": p["target"].get("display_name"),
                    "target_count": p["target"].get("observation_count"),
                    "score": p["score"],
                    "embedding_max": p["embedding_max"],
                    "name_overlap": p["name_overlap"],
                }
                for p in pairs
            ],
        }

    @router.post("/objects/cleanup-same-frame")
    def cleanup_same_frame(dry_run: bool = Query(True), limit: int = Query(2000, ge=1, le=10000)):
        """清理"同一物品同一帧多个框"的历史脏数据。"""
        return runtime.identity.cleanup_same_frame_duplicates(dry_run=dry_run, limit=limit)

    @router.get("/objects/{object_uid}/similar")
    def object_similar(object_uid: str, limit: int = Query(10, ge=1, le=50)):
        try:
            return {"ok": True, "items": runtime.identity.similar_objects(object_uid, limit=limit)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/objects/dedupe")
    def object_dedupe(
        min_score: float = Query(0.68, ge=0.3, le=1.0),
        dry_run: bool = Query(True),
        limit: int = Query(50, ge=1, le=200),
    ):
        return runtime.identity.dedupe_objects(min_score=min_score, dry_run=dry_run, limit=limit)

    @router.post("/objects/{source_uid}/merge-into/{target_uid}")
    def merge_into(source_uid: str, target_uid: str):
        try:
            return {"ok": True, **runtime.identity.merge_objects(source_uid, target_uid)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # ---------------- 局域网发现（桌面端自动连接用） ----------------
    @router.get("/diagnostics")
    def diagnostics():
        """体检：离开一段时间后回来，一条请求看清采集/记忆/机器状态。"""
        from .diagnostics import build_diagnostics

        return {"ok": True, **build_diagnostics(runtime.cfg, runtime.db)}

    @router.get("/discover/announce")
    def discover_announce():
        return {"ok": True, **runtime.announcer.status()}

    # ---------------- 网络配置（像手机一样记 Wi-Fi，不用烧系统） ----------------
    @router.get("/net/status")
    def net_status():
        from ..netcfg import network_status

        return {"ok": True, **network_status()}

    @router.get("/net/wifi")
    def net_wifi_scan():
        from ..netcfg import wifi_scan

        try:
            return {"ok": True, "networks": wifi_scan()}
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/net/wifi/connect")
    def net_wifi_connect(payload: dict = Body(default={})):
        from ..netcfg import connect_wifi

        try:
            return connect_wifi(
                str(payload.get("ssid") or ""),
                str(payload.get("password") or ""),
                priority=int(payload.get("priority") or 10),
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/net/ap-fallback")
    def net_ap_fallback():
        from ..netcfg import ensure_ap_fallback

        try:
            return ensure_ap_fallback()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    # ---------------- 离线补识别 ----------------
    @router.get("/maintenance/retry/status")
    def retry_status():
        return {"ok": True, **runtime.retry.status()}

    @router.post("/maintenance/retry/run")
    def retry_run(max_n: int = Query(3, ge=1, le=50), force: bool = Query(False)):
        return {"ok": True, **runtime.retry.run(max_n=max_n, force=force)}

    # ---------------- 运维：保留策略 / 备份 ----------------
    @router.get("/maintenance/status")
    def maintenance_status():
        return {
            "ok": True,
            "retention": runtime.retention.status(),
            "backup": runtime.backup.status(),
        }

    @router.post("/maintenance/retention/plan")
    def retention_plan():
        return {"ok": True, **runtime.retention.plan()}

    @router.post("/maintenance/retention/run")
    def retention_run(dry_run: bool = Query(True)):
        try:
            return {"ok": True, **runtime.retention.run(dry_run=dry_run)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/maintenance/backup/run")
    def backup_run():
        try:
            return {"ok": True, **runtime.backup.run()}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/observations/{observation_uid}/dismiss")
    def dismiss_observation(observation_uid: str):
        """删除一条误检的待确认观察（软删除）。"""
        try:
            return runtime.identity.dismiss_observation(observation_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/pending/dismiss")
    def dismiss_pending(payload: dict = Body(default={})):
        """批量删除误检观察：{"observation_uids": [...]}"""
        uids = payload.get("observation_uids") or []
        dismissed = 0
        failed: list[str] = []
        for uid in uids:
            try:
                runtime.identity.dismiss_observation(str(uid))
                dismissed += 1
            except (KeyError, ValueError):
                failed.append(str(uid))
        return {"ok": True, "dismissed": dismissed, "failed": failed}

    @router.post("/pending/dismiss-non-objects")
    def dismiss_non_objects(dry_run: bool = Query(True), limit: int = Query(500, ge=1, le=5000)):
        """批量清理"肯定不是物品"的待确认观察（桌面/背景/未知等）。"""
        return runtime.identity.dismiss_non_objects(dry_run=dry_run, limit=limit)

    @router.post("/pending/group-identical")
    def group_identical(min_group: int = Query(2, ge=2, le=50), dry_run: bool = Query(False)):
        """把待确认里同类多条自动收敛成一件（认领同款的人类操作自动化）。"""
        return runtime.identity.group_identical_pending(min_group=min_group, dry_run=dry_run)

    @router.post("/objects/{object_uid}/merge-identical")
    def merge_identical(object_uid: str):
        """把同类别的待确认观察一次性并入该物品（认领后自动调用，也可手动补跑）。"""
        try:
            return runtime.identity.merge_identical_pending(object_uid, allow_category_only=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/observations/auto-assign")
    def auto_assign_observations(limit: int = Query(500, ge=1, le=5000)):
        """把已存在但未归属的观察按"自动建物品"规则补处理一遍。

        用途：开启 `v2_auto_create_enabled` 之前产生的历史观察（例如 Pi 上
        110 条未归属）不必人工点，跑一次即可自动建物品/关联同类。
        """
        assigned = created = linked = skipped = 0
        for obs in runtime.store.unassigned_observations(limit=limit):
            try:
                result = runtime.identity.evaluate_observation(obs["observation_uid"])
            except Exception:  # noqa: BLE001 - 单条失败不影响整批
                skipped += 1
                continue
            status = result.get("status")
            if status == "auto_created":
                created += 1
            elif status == "auto_linked":
                linked += 1
            elif status in ("linked",):
                assigned += 1
            else:
                skipped += 1
        return {
            "ok": True,
            "created": created,
            "linked": linked,
            "assigned": assigned,
            "skipped": skipped,
            "objects": len(runtime.store.list_objects(status="ACTIVE", limit=2000)),
        }

    @router.get("/pending")
    def pending(limit: int = Query(100, ge=1, le=500)):
        items = runtime.identity.pending_items(limit=limit)
        return {"ok": True, "items": items, "count": len(items),
                "source": "v8_observations_unresolved"}

    @router.post("/observations/{observation_uid}/claim")
    def claim_observation(observation_uid: str, req: ClaimRequest):
        try:
            if req.object_uid:
                result = runtime.identity.claim_existing(
                    observation_uid,
                    req.object_uid,
                    user_name=req.name,
                    backfill=req.backfill,
                )
            else:
                if not req.name:
                    raise ValueError("新建 Object 必须提供名称")
                result = runtime.identity.create_object_from_observation(
                    observation_uid,
                    name=req.name,
                    description=req.description,
                    backfill=req.backfill,
                )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if result.get("object_uid"):
            runtime.memory.refresh_object(result["object_uid"])
        return result

    @router.post("/observations/{observation_uid}/reject")
    def reject_observation(observation_uid: str):
        try:
            return runtime.identity.reject_observation(observation_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/candidates/{candidate_uid}/accept")
    def accept_candidate(candidate_uid: str):
        try:
            result = runtime.identity.accept_candidate(candidate_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        runtime.memory.refresh_object(result["object_uid"])
        return result

    @router.post("/candidates/{candidate_uid}/reject")
    def reject_candidate(candidate_uid: str, req: CandidateDecision | None = None):
        try:
            return runtime.identity.reject_candidate(candidate_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/observations/{observation_uid}/reassign")
    def reassign(observation_uid: str, req: ReassignRequest):
        try:
            result = runtime.identity.reassign_observation(
                observation_uid, req.object_uid, reason=req.reason
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        runtime.memory.refresh_object(req.object_uid)
        return result

    # ---------------- objects ----------------
    @router.get("/objects")
    def list_objects(
        status: str = "ACTIVE",
        limit: int = Query(200, ge=1, le=2000),
        include_legacy: bool = False,
        q: str = Query("", description="按名称/类别/描述模糊搜索"),
    ):
        items = runtime.store.list_objects(status=status, limit=limit, include_legacy=include_legacy)
        keyword = (q or "").strip().casefold()
        if keyword:
            items = [
                item
                for item in items
                if keyword in str(item.get("display_name") or "").casefold()
                or keyword in str(item.get("category") or "").casefold()
                or keyword in str(item.get("description") or "").casefold()
            ]
        return {"ok": True, "objects": items, "count": len(items)}

    @router.get("/objects/{object_uid}")
    def object_detail(object_uid: str):
        try:
            data = runtime.identity.object_detail(object_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        memory = runtime.memory.summary(object_uid) or {}
        return {"ok": True, **data, "memory": memory}

    @router.patch("/objects/{object_uid}")
    def update_object(object_uid: str, req: ObjectPatch):
        obj = runtime.store.get_object(object_uid)
        if obj is None:
            raise HTTPException(status_code=404, detail="Object 不存在")
        runtime.store.update_object(
            object_uid,
            display_name=(req.name.strip() if req.name is not None else None),
            description=req.description,
            category=req.category,
        )
        runtime.store.add_event(event_type="object_edited", object_uid=object_uid,
                                actor="user", payload=req.model_dump(exclude_none=True))
        return {"ok": True, "object": runtime.store.get_object(object_uid)}

    @router.post("/objects/{object_uid}/archive")
    def archive_object(object_uid: str, req: ArchiveRequest):
        obj = runtime.store.get_object(object_uid)
        if obj is None:
            raise HTTPException(status_code=404, detail="Object 不存在")
        status = "ARCHIVED" if req.archive else "ACTIVE"
        runtime.store.update_object(object_uid, status=status)
        runtime.store.add_event(event_type="object_archived" if req.archive else "object_restored",
                                object_uid=object_uid, actor="user", payload={"status": status})
        return {"ok": True, "object_uid": object_uid, "status": status}

    @router.get("/objects/{object_uid}/timeline")
    def object_timeline(object_uid: str, limit: int = Query(500, ge=1, le=2000)):
        try:
            return {"ok": True, **runtime.identity.object_timeline(object_uid, limit=limit)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/objects/{object_uid}/profile")
    def object_profile(object_uid: str):
        """物品档案：首次出现位置/时间、移动次数、最近三次回忆帧。"""
        summary = runtime.memory.summary(object_uid)
        if summary is None:
            raise HTTPException(status_code=404, detail="Object 不存在")
        return {
            "ok": True,
            "object_uid": object_uid,
            "name": (summary.get("object") or {}).get("display_name"),
            "first_seen_at_utc": summary.get("first_seen_at_utc"),
            "first_seen_region": summary.get("first_seen_region"),
            "first_seen_evidence": summary.get("first_seen_evidence"),
            "last_seen_at_utc": summary.get("last_seen_at_utc"),
            "last_seen_region": summary.get("last_seen_region"),
            "observation_count": summary.get("observation_count"),
            "move_count": summary.get("move_count"),
            "recent_frames": summary.get("recent_frames") or [],
        }

    @router.get("/objects/{object_uid}/last-seen")
    def last_seen(object_uid: str):
        summary = runtime.memory.summary(object_uid)
        if summary is None:
            raise HTTPException(status_code=404, detail="Object 不存在")
        return {"ok": True, **summary}

    @router.post("/objects/{object_uid}/backfill")
    def backfill(object_uid: str):
        try:
            return runtime.identity.backfill(object_uid, actor="user")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/objects/{object_uid}/merge")
    def merge(object_uid: str, req: MergeRequest):
        try:
            return runtime.identity.merge_objects(req.source_object_uid, object_uid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/objects/{object_uid}/split")
    def split(object_uid: str, req: SplitRequest):
        try:
            result = runtime.identity.split_object(
                object_uid, req.observation_uids, name=req.name or "拆分物品"
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        runtime.memory.refresh_object(result["new_object_uid"])
        return result

    @router.get("/objects/{object_uid}/events")
    def object_events(object_uid: str, limit: int = Query(100, ge=1, le=500)):
        if runtime.store.get_object(object_uid) is None:
            raise HTTPException(status_code=404, detail="Object 不存在")
        return {"ok": True, "events": runtime.store.list_events(object_uid, limit=limit)}

    # ---------------- migration / audit ----------------
    @router.get("/migration/status")
    def migration_status_api():
        return {"ok": True, **migration_status(runtime.db)}

    @router.post("/migration/run")
    def migration_run(confirm: str = Query("", description="必须显式传 YES")):
        if confirm != "YES":
            raise HTTPException(status_code=400, detail="迁移需要显式 confirm=YES")
        try:
            result = run_shadow_migration(runtime.db, make_backup=True)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc
        return {"ok": True, **result}


    # ---------------- M2 real hardware: USB camera + ESP32 serial privacy ----------------
    @router.get("/device/status")
    def device_status(probe: bool = Query(True, description="是否现场向 ESP32 握手确认")):
        if device_link is None:
            return {
                "ok": True,
                "device": {"supported": False, "transport": "usb_serial", "online": False,
                           "error": "后端未启用串口硬件链路（capture.source != esp32_serial）"},
                "camera": {"supported": False, "online": False, "error": "未启用"},
                "privacy": {"config_version": 0, "regions": [], "device_synced": False,
                            "device_config_version": -1, "upload_authorized": bool(
                                runtime.cfg.vision.v2_cloud_upload_authorized),
                            "fail_closed": True, "preview_available": False},
            }
        return device_link.status(probe=probe)

    @router.get("/device/cameras")
    def device_cameras():
        if device_link is None:
            return {"ok": True, "cameras": []}
        try:
            return {"ok": True, "cameras": device_link.camera_devices()}
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"无法枚举摄像头: {exc}") from exc

    @router.put("/device/privacy")
    def device_privacy(req: PrivacyRegionsBody):
        if device_link is None:
            raise HTTPException(status_code=404, detail="后端未启用串口硬件链路")
        try:
            result = device_link.set_regions(req.regions)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **result}

    @router.put("/device/camera")
    def device_camera(req: CameraSettingsBody):
        if device_link is None:
            raise HTTPException(status_code=404, detail="后端未启用串口硬件链路")
        try:
            device_link.set_camera(req.device_name, req.width, req.height, req.device_index)
            device_link.start_camera()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}") from exc
        return {"ok": True, "camera": device_link.status(probe=False)["camera"]}

    @router.post("/device/test-capture")
    def device_test_capture():
        if device_link is None:
            raise HTTPException(status_code=404, detail="后端未启用串口硬件链路")
        return device_link.test_capture()

    @router.get("/device/preview")
    def device_preview():
        if device_link is None:
            raise HTTPException(status_code=404, detail="后端未启用串口硬件链路")
        jpeg = device_link.preview_jpeg()
        if not jpeg:
            raise HTTPException(status_code=404, detail="尚无设备处理后的预览图")
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})

    return router
