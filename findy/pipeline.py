"""抓拍 → 检测 → 关联 → 入库 的主流水线。"""

from __future__ import annotations

import io
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import ImageDraw

from .classes import ObjectCatalog
from .config import Config
from .db import Database
from .detector import Detection, Detector
from .embedder import Embedder
from .imaging import (
    ImageQuality,
    assess_image_quality,
    bbox_area_ratio,
    color_features,
    color_similarity,
    crop_with_margin,
    load_image,
    save_bytes,
)
from .matcher import (
    bbox_iou,
    combined_score,
    cosine_similarity,
    decide_with_margin,
    decide_with_small_object_protection,
    recency_score,
    zone_prior,
)
from .memory_events import MemoryEventTracker
from .position_memory import PositionMemoryStore
from .sources import CaptureMeta
from .util import fmt_bbox, parse_bbox, sha256_bytes, to_iso, utc_now, utc_now_iso
from .zones import Region, assign_region

log = logging.getLogger(__name__)

_QUALITY_FLAG_ZH = {
    "low_resolution": "分辨率不足",
    "overexposed": "过曝",
    "underexposed": "欠曝",
    "too_dark": "画面偏暗",
    "too_bright": "画面过亮",
    "blurry": "画面模糊",
    "covered_or_black_frame": "疑似完全遮挡/黑帧",
}


def _quality_warnings(quality: ImageQuality) -> list[str]:
    """把质量 flags 变成对用户可读的提示（不改变检测结论）。"""
    out: list[str] = []
    for flag in quality.flags:
        out.append(
            f"抓拍质量提示：{_QUALITY_FLAG_ZH.get(flag, flag)}"
            f"（亮度 {quality.brightness:.0f}，清晰度 {quality.laplacian_var:.0f}，"
            f"过曝 {quality.overexposure_ratio * 100:.1f}%）"
        )
    return out


def _parse_quality(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


def _crop_bytes(crop) -> bytes | None:
    """把裁剪图编码为 JPEG 字节（位置学习样本归本模块所有，可被 FIFO 清理）。"""
    try:
        buf = io.BytesIO()
        crop.convert("RGB").save(buf, format="JPEG", quality=88)
        return buf.getvalue()
    except Exception:
        return None


@dataclass
class ObserveResult:
    ok: bool
    capture_id: int
    duplicate: bool
    capture: dict = field(default_factory=dict)
    detections: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    quality: dict | None = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "capture_id": self.capture_id,
            "duplicate": self.duplicate,
            "capture": self.capture,
            "detections": self.detections,
            "warnings": self.warnings,
            "error": self.error,
            "quality": self.quality,
        }


class FindyPipeline:
    def __init__(
        self,
        cfg: Config,
        db: Database,
        catalog: ObjectCatalog,
        detector: Detector,
        embedder: Embedder,
        regions: list[Region],
    ):
        self.cfg = cfg
        self.db = db
        self.catalog = catalog
        self.detector = detector
        self.embedder = embedder
        self.regions = regions
        self.camera_id = 0
        self.region_ids: dict[str, int] = {}
        self.class_ids: dict[str, int] = {}
        self.class_group_ids: dict[str, list[int]] = {}
        self.model_errors: list[str] = []
        self.memory_events = MemoryEventTracker(db, cfg)
        self.position_memory = PositionMemoryStore(db, cfg.data_dir, cfg)

    # ---------------- 初始化 ----------------
    def initialize(self) -> None:
        self.cfg.ensure_dirs()
        self.db.init_schema()
        self.class_ids = self.db.sync_catalog(self.catalog)
        self.camera_id = self.db.ensure_camera(
            name="default",
            source=self.cfg.capture.source,
            model="ESP32-S3-EYE v2.2 + OV2640" if self.cfg.capture.source == "esp32" else self.cfg.capture.source,
            width=0,
            height=0,
            tz_name=self.cfg.app.tz,
        )
        self.region_ids = self.db.sync_regions(self.camera_id, self.regions)
        self._build_class_groups()

    def _build_class_groups(self) -> None:
        """构建身份关联候选池的类别组：默认每类只有自己，再按配置合并可混淆类别。"""
        self.class_group_ids = {zh: [cid] for zh, cid in self.class_ids.items()}
        for group in getattr(self.cfg.matching, "class_groups", None) or []:
            ids = [self.class_ids[zh] for zh in group if zh in self.class_ids]
            if len(ids) < 2:
                continue
            for zh in group:
                if zh in self.class_ids:
                    self.class_group_ids[zh] = ids

    def warmup(self) -> None:
        """提前加载本地模型；VLM 主链路不依赖它们，可选模型失败不阻塞服务。"""
        mode = getattr(self.cfg.vision, "detector_mode", "optional") if hasattr(self.cfg, "vision") else "active"
        embedder_mode = getattr(self.cfg.vision, "embedder_mode", "optional") if hasattr(self.cfg, "vision") else "active"
        for component, component_mode in (
            (self.detector, mode),
            (self.embedder, embedder_mode),
        ):
            if component_mode in {"optional", "shadow", "deprecated", "disabled"}:
                continue
            load = getattr(component, "load", None)
            if load is None:
                continue
            try:
                load()
            except Exception as exc:
                self.model_errors.append(f"{component.name}: {type(exc).__name__}: {exc}")

    def status(self) -> dict:
        return {
            "camera_id": self.camera_id,
            "detector": self.detector.status(),
            "embedder": self.embedder.status(),
            "model_errors": self.model_errors,
            "stats": self.db.stats(),
        }

    # ---------------- 主流程 ----------------
    def observe(self, jpeg: bytes, meta: CaptureMeta) -> ObserveResult:
        started_at = time.perf_counter()
        image = load_image(jpeg)
        width, height = image.size
        received = utc_now_iso()
        sha = sha256_bytes(jpeg)
        source_kind = meta.source if meta.source in {"esp32", "replay", "upload", "android", "webcam"} else "unknown"

        # 本地隐私遮罩：ESP32 固定机位可能拍到人/手/手机；在质量评估和检测前涂黑，
        # 原图不落盘，后续存储/网页都只看到遮罩后的图。
        masks = list(getattr(self.cfg.capture, "privacy_masks", []) or [])
        if source_kind == "esp32" and masks:
            redacted = image.copy()
            draw = ImageDraw.Draw(redacted)
            for rect in masks:
                if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                    continue
                x1, y1, x2, y2 = [float(v) for v in rect]
                draw.rectangle(
                    (
                        max(0, int(x1 * width)),
                        max(0, int(y1 * height)),
                        min(width, int(x2 * width)),
                        min(height, int(y2 * height)),
                    ),
                    fill=(0, 0, 0),
                )
            image = redacted
            buf = io.BytesIO()
            image.convert("RGB").save(buf, format="JPEG", quality=90)
            jpeg = buf.getvalue()
            width, height = image.size
            sha = sha256_bytes(jpeg)

        quality_cfg = getattr(self.cfg, "quality", None)
        quality: ImageQuality | None = None
        warnings: list[str] = []
        if quality_cfg is not None and quality_cfg.enabled:
            quality = assess_image_quality(
                image,
                blur_threshold=quality_cfg.blur_threshold,
                overexposed_ratio=quality_cfg.overexposed_ratio,
                underexposed_ratio=quality_cfg.underexposed_ratio,
            )
            warnings.extend(_quality_warnings(quality))
        quality_flags = quality.flags if quality is not None else []
        skip_unusable = bool(
            quality_cfg is not None
            and quality_cfg.enabled
            and quality_cfg.skip_unusable
            and quality is not None
            and not quality.usable
        )

        day = (meta.captured_at_utc or received)[:10].replace("-", "/")
        stamp = (meta.captured_at_utc or received).replace(":", "").replace("-", "")
        image_path = self.cfg.images_dir / day / f"{stamp}_{sha[:8]}.jpg"
        save_bytes(image_path, jpeg)

        capture_id, created = self.db.add_capture(
            {
                "camera_id": self.camera_id,
                "device_seq": meta.device_seq,
                "captured_at_utc": meta.captured_at_utc,
                "captured_at_local": meta.captured_at_local,
                "epoch_s": meta.epoch_s,
                "time_synced": int(meta.time_synced),
                "time_source": meta.time_source,
                "uptime_ms": meta.uptime_ms,
                "received_at_utc": received,
                "file_path": str(image_path.relative_to(Path.cwd()) if image_path.is_relative_to(Path.cwd()) else image_path),
                "image_width": width,
                "image_height": height,
                "image_bytes": len(jpeg),
                "sha256": sha,
                "source_ref": meta.source_ref,
                "source_kind": source_kind,
                "device_id": meta.device_id,
                "status": "low_quality" if skip_unusable else "ok",
                "quality_json": json.dumps(quality.to_dict(), ensure_ascii=False) if quality else None,
            }
        )
        if not created:
            existing = self.db.get_capture(capture_id) or {}
            dets = self.db.detections_for_capture(capture_id)
            return ObserveResult(
                ok=True,
                capture_id=capture_id,
                duplicate=True,
                capture=self._capture_view(existing, dets),
                detections=[self._detection_view(d) for d in dets],
                warnings=["同一设备 seq 的抓拍已存在，未重复入库（幂等）"],
            )

        if skip_unusable:
            # 质量门控：明确不可用（疑似全遮挡/黑帧/低分辨率）时跳过重模型推理，节省算力，
            # 如实把捕获标记为 low_quality；这不等于"画面上没有物品"。
            process_ms = int((time.perf_counter() - started_at) * 1000)
            self.db.set_capture_metrics(
                capture_id,
                detect_ms=0,
                embed_ms=0,
                process_ms=process_ms,
                detect_error=None,
            )
            warnings.append("图像质量不可用（疑似完全遮挡/黑帧或分辨率不足），已跳过检测；不代表画面没有物品")
            self._record_opportunity(
                capture_id,
                observed_at_utc=meta.captured_at_utc,
                source_kind=source_kind,
                valid=False,
                invalid_reason="low_quality_or_occluded",
            )
            return ObserveResult(
                ok=True,
                capture_id=capture_id,
                duplicate=False,
                capture=self._capture_view(self.db.get_capture(capture_id) or {}, []),
                detections=[],
                warnings=warnings,
                quality=quality.to_dict() if quality else None,
            )

        # 检测（真实计时，用于界面展示“处理耗时”，慢不等于失败）
        detect_started = time.perf_counter()
        try:
            detections = sorted(
                self.detector.detect(image),
                key=lambda d: (d.class_zh, -d.confidence, d.bbox_px[0]),
            )
        except Exception as exc:
            detect_ms = int((time.perf_counter() - detect_started) * 1000)
            process_ms = int((time.perf_counter() - started_at) * 1000)
            error_text = f"检测失败: {type(exc).__name__}: {exc}"
            log.exception("检测失败")
            self.db.set_capture_status(capture_id, "detect_failed")
            self.db.set_capture_metrics(
                capture_id,
                detect_ms=detect_ms,
                embed_ms=None,
                process_ms=process_ms,
                detect_error=error_text,
            )
            self._record_opportunity(
                capture_id,
                observed_at_utc=meta.captured_at_utc,
                source_kind=source_kind,
                valid=False,
                invalid_reason="detect_failed",
            )
            return ObserveResult(
                ok=False,
                capture_id=capture_id,
                duplicate=False,
                capture=self._capture_view(self.db.get_capture(capture_id) or {}, []),
                error=error_text,
            )
        detect_ms = int((time.perf_counter() - detect_started) * 1000)

        crops = []
        crop_boxes: list[tuple] = []
        for det in detections:
            crop = crop_with_margin(image, det.bbox_px)
            crops.append(crop if crop is not None else image.resize((64, 64)))
            crop_boxes.append(det.bbox_px)

        embed_started = time.perf_counter()
        embeddings = self.embedder.embed(crops) if crops else np.zeros((0, 1), dtype=np.float32)
        embed_ms = int((time.perf_counter() - embed_started) * 1000)

        used_track_ids: set[int] = set()
        track_cache: dict[str, list[dict]] = {}
        view_cache: dict[str, dict[int, list[dict]]] = {}
        results: list[dict] = []
        pending_count = 0
        crop_dir = self.cfg.crops_dir / str(capture_id)
        crop_dir.mkdir(parents=True, exist_ok=True)

        for idx, (det, crop, emb) in enumerate(zip(detections, crops, embeddings)):
            if crop is None:
                continue
            cur_bbox_norm = det.bbox_norm(width, height)
            cur_bbox_text = fmt_bbox(cur_bbox_norm)
            color_hex, color_name, color_hist = color_features(crop)
            region = assign_region(det.bbox_px, width, height, self.regions)
            region_id = self.region_ids.get(region.name) if region else None
            region_name = region.name if region else self._fallback_position(det.bbox_px, width, height)

            class_id = self.class_ids[det.class_zh]
            if det.class_zh not in track_cache:
                # 候选池 = 同类 ∪ 可混淆类别组（类别只降权，不硬切身份候选池）
                group_ids = self.class_group_ids.get(det.class_zh) or [class_id]
                track_cache[det.class_zh] = self.db.active_tracks_for_classes(group_ids)
                view_cache[det.class_zh] = self.db.track_views_for_classes(group_ids)

            scored: list[tuple[int, float, str, float]] = []
            for track in track_cache[det.class_zh]:
                if int(track["id"]) in used_track_ids:
                    continue
                proto = (
                    np.frombuffer(track["prototype"], dtype=np.float32)
                    if track.get("prototype")
                    else None
                )
                if proto is None or proto.size != emb.size:
                    continue
                hist = (
                    np.frombuffer(track["color_hist"], dtype=np.float32)
                    if track.get("color_hist")
                    else None
                )
                emb_sim = cosine_similarity(proto, emb)
                view_sim = 0.0
                view_color_sim = 0.0
                for view in view_cache.get(det.class_zh, {}).get(int(track["id"]), []):
                    view_emb = (
                        np.frombuffer(view["embedding"], dtype=np.float32)
                        if view.get("embedding")
                        else None
                    )
                    view_sim = max(view_sim, cosine_similarity(view_emb, emb))
                    view_hist = (
                        np.frombuffer(view["color_hist"], dtype=np.float32)
                        if view.get("color_hist")
                        else None
                    )
                    view_color_sim = max(view_color_sim, color_similarity(view_hist, color_hist))
                # 多视角身份：主原型或任一历史视图命中即可，避免角度变化导致身份断裂。
                identity_sim = max(emb_sim, view_sim)
                c_sim = max(color_similarity(hist, color_hist), view_color_sim)
                z_prior = zone_prior(track.get("last_region_id"), region_id)
                r_prior = recency_score(track.get("last_seen_utc"), self.cfg.matching.recency_tau_hours)
                spatial = bbox_iou(
                    parse_bbox(track["last_bbox_norm"]) if track.get("last_bbox_norm") else None,
                    cur_bbox_norm,
                )
                score = combined_score(
                    identity_sim,
                    c_sim,
                    z_prior,
                    r_prior,
                    self.cfg.matching.weights.__dict__,
                    spatial_iou=spatial,
                    spatial_bonus=self.cfg.matching.spatial_bonus,
                )
                cross_class = int(track["class_id"]) != class_id
                if cross_class:
                    # 跨可混淆类别：允许匹配，但外观需要更强，避免类别抖动直接变成身份断裂
                    score = min(1.0, score * float(self.cfg.matching.cross_class_factor))
                view_note = f"/多视角 {view_sim:.2f}" if view_sim > emb_sim else ""
                reason = (
                    f"外观 {emb_sim:.2f}{view_note} / 颜色 {c_sim:.2f} / 空间 {spatial:.2f} / "
                    f"区域 {'同区' if z_prior == 1.0 else ('异区' if z_prior == 0.35 else '未知')} / "
                    f"时间 {r_prior:.2f}" + (" / 跨类" if cross_class else "")
                )
                scored.append((int(track["id"]), score, reason, identity_sim))

            ranked = sorted(scored, key=lambda x: x[1], reverse=True)
            best_id: int | None = None
            best_score = ranked[0][1] if ranked else 0.0
            second_score = ranked[1][1] if len(ranked) > 1 else None
            best_reason = ranked[0][2] if ranked else "没有同类历史物品"
            area_ratio = bbox_area_ratio(det.bbox_px, width, height)
            status = (
                decide_with_small_object_protection(
                    best_score,
                    second_score,
                    accept_threshold=self.cfg.matching.accept_threshold,
                    uncertain_threshold=self.cfg.matching.uncertain_threshold,
                    margin=self.cfg.matching.match_margin,
                    area_ratio=area_ratio,
                    small_area_ratio=self.cfg.matching.small_object_area_ratio,
                    small_uncertain_threshold=self.cfg.matching.small_object_uncertain_threshold,
                )
                if ranked
                else "new"
            )
            # 位置不变性保护：同一物品被移动后区域先验下降，但外观仍极强且 top-2
            # 有足够间距时，不应仅因位置变化拆成新物品或长期挂起。
            if (
                status == "ambiguous"
                and ranked
                and ranked[0][3] >= self.cfg.matching.strong_reid_embedding
                and best_score >= self.cfg.matching.strong_reid_min_score
                and (
                    second_score is None
                    or best_score - second_score >= self.cfg.matching.match_margin
                )
            ):
                status = "matched"
                best_reason += " / 强外观重识别（位置变化）"
            candidates = [
                {"track_id": int(tid), "score": round(float(s), 4)}
                for tid, s, _, _ in ranked
                if s >= self.cfg.matching.uncertain_threshold
            ][:3]

            crop_path = crop_dir / f"d{idx:02d}_{det.class_zh}.jpg"
            crop.save(crop_path, format="JPEG", quality=90)

            pending_link_id: int | None = None
            if status == "matched" and ranked:
                best_id = ranked[0][0]
                used_track_ids.add(best_id)
                method, link_status = "prototype", "matched"
                self.db.update_track(
                    best_id,
                    emb,
                    color_hist,
                    color_name,
                    color_hex,
                    meta.captured_at_utc,
                    capture_id,
                    region_id,
                    bbox_norm=cur_bbox_text,
                    alpha=self.cfg.matching.prototype_alpha,
                )
            elif status == "ambiguous" and ranked:
                # 灰区：不新建物品、也不强行匹配。先落 detection（track_id=NULL），再挂起。
                method, link_status = "pending", "ambiguous"
                best_id = None
            else:
                label = self._track_label(det.class_zh, color_name, class_id)
                new_track_id = self.db.create_track(
                    class_id=class_id,
                    label=label,
                    color=color_name,
                    color_hex=color_hex,
                    prototype=emb,
                    color_hist=color_hist,
                    seen_iso=meta.captured_at_utc,
                    capture_id=capture_id,
                    region_id=region_id,
                    bbox_norm=cur_bbox_text,
                    first_region_name=region_name,
                )
                track_cache.setdefault(det.class_zh, []).append(self.db.get_track(new_track_id) or {})
                used_track_ids.add(new_track_id)
                best_id = new_track_id
                method, link_status = "new", "new"

            detection_id = self.db.add_detection(
                {
                    "capture_id": capture_id,
                    "track_id": best_id,
                    "class_id": class_id,
                    "region_id": region_id,
                    "region_name": region_name,
                    "bbox_norm": fmt_bbox(det.bbox_norm(width, height)),
                    "bbox_px": fmt_bbox(det.bbox_px),
                    "conf": det.confidence,
                    "crop_path": str(crop_path),
                    "embedding": emb.astype(np.float32).tobytes(),
                    "color_hist": color_hist.astype(np.float32).tobytes(),
                    "color_hex": color_hex,
                    "link_score": best_score,
                    "link_method": method,
                    "link_status": link_status,
                    "captured_at_utc": meta.captured_at_utc,
                    "created_at_utc": received,
                }
            )

            if link_status == "new" and best_id is not None:
                self.db.set_first_observation(
                    int(best_id),
                    capture_id=capture_id,
                    detection_id=detection_id,
                    region_id=region_id,
                    region_name=region_name,
                    bbox_norm=cur_bbox_text,
                )
            if best_id is not None:
                self._remember_view(
                    int(best_id),
                    emb,
                    color_hist,
                    detection_id=detection_id,
                    bbox_norm=cur_bbox_text,
                    region_id=region_id,
                    observed_at_utc=meta.captured_at_utc,
                )

            if link_status == "ambiguous":
                pending_count += 1
                pending_link_id = self.db.add_pending_link(
                    detection_id=detection_id,
                    capture_id=capture_id,
                    class_id=class_id,
                    best_track_id=ranked[0][0] if ranked else None,
                    best_score=best_score,
                    second_score=second_score,
                    margin=round(best_score - second_score, 4) if second_score is not None else None,
                    reason=best_reason,
                )
                for cand in candidates:
                    self.db.add_link_candidate(detection_id, int(cand["track_id"]), float(cand["score"]))
                self.db.add_track_event(
                    "pending",
                    detection_id=detection_id,
                    capture_id=capture_id,
                    score=best_score,
                    detail={
                        "class_zh": det.class_zh,
                        "best_track_id": ranked[0][0] if ranked else None,
                        "second_score": second_score,
                        "pending_link_id": pending_link_id,
                    },
                )
                warnings.append(
                    f"{det.class_zh} 可能与已有物品重复（最高相似度 {best_score:.2f}），"
                    "已挂起待确认，未新建物品"
                )
            elif link_status == "matched":
                for cand in candidates[:2]:
                    self.db.add_link_candidate(detection_id, int(cand["track_id"]), float(cand["score"]))
                self.db.add_track_event(
                    "matched",
                    track_id=best_id,
                    detection_id=detection_id,
                    capture_id=capture_id,
                    score=best_score,
                    detail={"class_zh": det.class_zh, "best_reason": best_reason},
                )
                corroborated = self._corroborate_pending(int(best_id), best_score)
                if corroborated:
                    warnings.append(
                        f"已用本次强匹配自动确认 {corroborated} 条灰区挂起观测（可在物品详情审计）"
                    )
                self.record_confirmed_observation(
                    track_id=int(best_id),
                    detection_id=detection_id,
                    capture_id=capture_id,
                    region_id=region_id,
                    region_name=region_name,
                    observed_at_utc=meta.captured_at_utc,
                    confidence=det.confidence,
                    roi_image=_crop_bytes(crop),
                    feature_bytes=int(emb.nbytes),
                )
            else:
                self.db.add_track_event(
                    "created",
                    track_id=best_id,
                    detection_id=detection_id,
                    capture_id=capture_id,
                    score=best_score,
                    detail={"class_zh": det.class_zh},
                )
                self.record_confirmed_observation(
                    track_id=int(best_id),
                    detection_id=detection_id,
                    capture_id=capture_id,
                    region_id=region_id,
                    region_name=region_name,
                    observed_at_utc=meta.captured_at_utc,
                    confidence=det.confidence,
                    roi_image=_crop_bytes(crop),
                    feature_bytes=int(emb.nbytes),
                )

            results.append(
                {
                    "detection_id": detection_id,
                    "track_id": best_id,
                    "pending_link_id": pending_link_id,
                    "class": det.class_zh,
                    "confidence": round(det.confidence, 4),
                    "bbox_norm": [round(v, 4) for v in det.bbox_norm(width, height)],
                    "bbox_px": [round(v, 1) for v in det.bbox_px],
                    "color": color_name,
                    "color_hex": color_hex,
                    "region": region_name,
                    "link_status": link_status,
                    "link_method": method,
                    "link_score": round(best_score, 4),
                    "link_reason": best_reason,
                    "candidates": candidates,
                    "crop_url": f"/api/detections/{detection_id}/crop",
                    "area_ratio": round(bbox_area_ratio(det.bbox_px, width, height), 5),
                }
            )

        process_ms = int((time.perf_counter() - started_at) * 1000)
        self.db.set_capture_detections_count(capture_id, len(results))
        self.db.set_capture_metrics(
            capture_id,
            detect_ms=detect_ms,
            embed_ms=embed_ms,
            process_ms=process_ms,
            detect_error=None,
        )
        valid_sources = set(getattr(self.cfg.lifecycle, "valid_sources", []) or [])
        opportunity_valid = bool(meta.time_synced) and source_kind in valid_sources
        self._record_opportunity(
            capture_id,
            observed_at_utc=meta.captured_at_utc,
            source_kind=source_kind,
            valid=opportunity_valid,
            invalid_reason=None if opportunity_valid else (
                "time_unsynced" if not meta.time_synced else f"source_not_real:{source_kind}"
            ),
        )
        capture = self.db.get_capture(capture_id) or {}
        return ObserveResult(
            ok=True,
            capture_id=capture_id,
            duplicate=False,
            capture=self._capture_view(capture, []),
            detections=results,
            warnings=warnings,
            quality=quality.to_dict() if quality else None,
        )

    def _record_opportunity(
        self,
        capture_id: int,
        *,
        observed_at_utc: str | None,
        source_kind: str,
        valid: bool,
        invalid_reason: str | None,
    ) -> None:
        try:
            self.db.record_opportunity(
                camera_id=self.camera_id,
                capture_id=capture_id,
                observed_at_utc=observed_at_utc,
                source_kind=source_kind,
                valid=valid,
                invalid_reason=invalid_reason,
            )
        except Exception:
            log.exception("记录有效观察机会失败（已忽略，不影响抓拍）")

    def _remember_view(
        self,
        track_id: int,
        embedding: np.ndarray,
        color_hist: np.ndarray | None,
        *,
        detection_id: int | None,
        bbox_norm: str | None,
        region_id: int | None,
        observed_at_utc: str | None,
    ) -> None:
        """按外观多样性保存多视角身份样本，避免同角度重复样本挤占原型。"""
        try:
            views = self.db.track_views(track_id, limit=12)
            if len(views) >= 12:
                return
            for view in views:
                old = (
                    np.frombuffer(view["embedding"], dtype=np.float32)
                    if view.get("embedding")
                    else None
                )
                if cosine_similarity(old, embedding) >= 0.985:
                    return
            self.db.add_track_view(
                track_id,
                embedding,
                color_hist,
                detection_id=detection_id,
                bbox_norm=bbox_norm,
                region_id=region_id,
                observed_at_utc=observed_at_utc,
            )
        except Exception:
            # 多视角是识别增强项，不影响已确认观测入库。
            log.exception("保存多视角身份样本失败（已忽略）")

    def record_confirmed_observation(
        self,
        *,
        track_id: int,
        detection_id: int | None,
        capture_id: int | None,
        region_id: int | None,
        region_name: str | None,
        observed_at_utc: str | None,
        confidence: float | None,
        roi_image: bytes | None = None,
        feature_bytes: int = 0,
    ) -> dict | None:
        """把一次“已确认身份”的观测写入位置学习样本与长期移动事件。

        仅由 matched / new / 用户确认触发；ambiguous/pending 不调用。
        任何异常只记录日志，不影响抓拍主流程。
        """
        if not getattr(self.cfg.memory, "record_observations", True):
            return None
        try:
            self.position_memory.record_sample(
                object_id=int(track_id),
                detection_id=detection_id,
                capture_id=capture_id,
                region_id=region_id,
                region_name=region_name,
                observed_at_utc=observed_at_utc,
                roi_image=roi_image,
                feature_bytes=int(feature_bytes),
            )
        except Exception:
            log.exception("写入位置学习样本失败（已忽略，不影响抓拍）")
        try:
            return self.memory_events.on_confirmed_observation(
                object_id=int(track_id),
                detection_id=detection_id,
                capture_id=capture_id,
                region_id=region_id,
                region_name=region_name,
                observed_at_utc=observed_at_utc,
                confidence=confidence,
            )
        except Exception:
            log.exception("写入长期移动事件失败（已忽略，不影响抓拍）")
            return None

    def _corroborate_pending(self, track_id: int, score: float) -> int:
        """灰区自动落定（保守）：本次强匹配同一物品后，确认该物品名下同类的挂起观测。

        约束：仅同类、score >= max(accept, auto_corroborate_min_score)、每帧最多 2 条；
        被确认的观测会用其外观更新原型并写 track_events（method=auto_corroborated），
        不静默合并、不跨类别猜测。
        """
        cfg = self.cfg.matching
        if not getattr(cfg, "auto_corroborate", False):
            return 0
        min_score = max(float(cfg.accept_threshold), float(cfg.auto_corroborate_min_score))
        if score < min_score:
            return 0
        track = self.db.get_track(track_id)
        if not track:
            return 0
        confirmed = 0
        for pending in self.db.pending_links_for_track(track_id, limit=2):
            det = self.db.get_detection(int(pending["detection_id"]))
            if det is None:
                continue
            if int(det["class_id"]) != int(track["class_id"]):
                continue  # 保守：不跨类别自动确认
            emb = (
                np.frombuffer(det["embedding"], dtype=np.float32) if det.get("embedding") else None
            )
            hist = (
                np.frombuffer(det["color_hist"], dtype=np.float32)
                if det.get("color_hist")
                else None
            )
            if emb is None or hist is None or emb.size == 0:
                continue
            self.db.update_track(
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
            self.db.attach_detection(
                int(det["id"]),
                track_id,
                float(pending.get("best_score") or 0.0),
                "auto_corroborated",
                "manual",
            )
            self.db.resolve_pending_link(int(pending["id"]), "confirmed", track_id)
            self.db.add_track_event(
                "link_confirmed",
                track_id=track_id,
                detection_id=int(det["id"]),
                capture_id=int(det["capture_id"]),
                score=float(pending.get("best_score") or 0.0),
                detail={
                    "method": "auto_corroborated",
                    "pending_link_id": int(pending["id"]),
                    "corroborating_score": round(float(score), 4),
                },
            )
            confirmed += 1
        return confirmed

    # ---------------- 视图辅助 ----------------
    def _track_label(self, class_zh: str, color_name: str | None, class_id: int) -> str:
        base = f"{color_name}{class_zh}" if color_name and color_name != "灰色" else class_zh
        return base

    def _fallback_position(self, bbox_px, width: int, height: int) -> str:
        x1, y1, x2, y2 = bbox_px
        cx = ((x1 + x2) / 2) / max(width, 1)
        cy = ((y1 + y2) / 2) / max(height, 1)
        horiz = "左侧" if cx < 1 / 3 else ("右侧" if cx > 2 / 3 else "中央")
        vert = "上方" if cy < 1 / 3 else ("下方" if cy > 2 / 3 else "")
        return f"画面{vert}{horiz}"

    def _capture_view(self, capture: dict, detections: list[dict]) -> dict:
        from .util import humanize_delta, local_display

        cid = capture.get("id")
        return {
            "id": cid,
            "captured_at_utc": capture.get("captured_at_utc"),
            "captured_at_local": capture.get("captured_at_local")
            or local_display(capture.get("captured_at_utc"), self.cfg.app.tz),
            "received_at_utc": capture.get("received_at_utc"),
            "time_synced": bool(capture.get("time_synced")),
            "time_source": capture.get("time_source"),
            "time_ago": humanize_delta(capture.get("captured_at_utc"), self.cfg.app.tz)
            if capture.get("time_synced")
            else None,
            "width": capture.get("image_width"),
            "height": capture.get("image_height"),
            "detections_count": capture.get("detections_count", len(detections)),
            "source": capture.get("source_ref"),
            "source_kind": capture.get("source_kind") or "unknown",
            "device_id": capture.get("device_id"),
            "device_seq": capture.get("device_seq"),
            "device_seq_raw": capture.get("device_seq_raw"),
            "status": capture.get("status"),
            "detect_ms": capture.get("detect_ms"),
            "embed_ms": capture.get("embed_ms"),
            "process_ms": capture.get("process_ms"),
            "detect_error": capture.get("detect_error"),
            "quality": _parse_quality(capture.get("quality_json")),
            "image_url": f"/api/captures/{cid}/image",
            "thumbnail_url": f"/api/captures/{cid}/image?thumb=1",
        }

    def _detection_view(self, row: dict) -> dict:
        return {
            "detection_id": row.get("id"),
            "track_id": row.get("track_id"),
            "class": row.get("name_zh") or row.get("class_name"),
            "confidence": row.get("conf"),
            "bbox_norm": row.get("bbox_norm"),
            "bbox_px": row.get("bbox_px"),
            "region": row.get("region_name"),
            "color_hex": row.get("color_hex"),
            "source_kind": row.get("source_kind") or "unknown",
            "link_status": row.get("link_status"),
            "link_method": row.get("link_method"),
            "link_score": row.get("link_score"),
            "crop_url": f"/api/detections/{row.get('id')}/crop",
        }