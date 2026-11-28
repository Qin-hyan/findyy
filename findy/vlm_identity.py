"""VLM → 本地物品身份的适配层。

VLM 只提供整图类别/描述/属性/bbox；本模块负责：
- 类别归一到本地词表（可动态建开放类）；
- 文本外观 + 颜色 + 区域 + 时间 + IoU 的候选检索；
- MATCHED / AMBIGUOUS / NEW 三态；
- 写入 detections / tracks / pending_links / first observation / 生命周期事件。

DINOv2 不参与这条路径，因此 VLM 主链路不依赖 DINOv2。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from .classes import ObjectCatalog
from .config import Config
from .db import Database
from .imaging import color_features, color_similarity, crop_with_margin
from .matcher import bbox_iou, cosine_similarity, recency_score, zone_prior
from .pipeline import FindyPipeline
from .util import fmt_bbox, utc_now_iso
from .zones import assign_region

log = logging.getLogger(__name__)

UNCERTAINTY_CONF = {"low": 0.82, "medium": 0.62, "high": 0.42}


def _normalize_text(text: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", (text or "").lower())


def _text_tokens(text: str) -> set[str]:
    text = _normalize_text(text)
    if not text:
        return set()
    tokens = {text[i : i + 2] for i in range(max(0, len(text) - 1))}
    tokens.update(re.findall(r"[a-z0-9]+", text))
    return tokens


def text_similarity(a: str, b: str) -> float:
    ta, tb = _text_tokens(a), _text_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    # 重叠系数比 Jaccard 更适合“VLM 描述长短不一”的同一物品文本。
    return inter / float(max(1, min(len(ta), len(tb))))


def _track_text(track: dict) -> str:
    parts = [
        str(track.get("label") or ""),
        str(track.get("visual_description") or ""),
    ]
    try:
        attrs = json.loads(track.get("attributes_json") or "{}")
        if isinstance(attrs, dict):
            parts.extend(str(v) for v in attrs.values() if v)
    except (TypeError, ValueError):
        pass
    return " ".join(p for p in parts if p)


def _embed_crop(pipeline: FindyPipeline, crop) -> np.ndarray:
    """DINOv2 是可选的；失败时返回空向量，身份匹配退回文本/颜色，不阻塞 VLM。"""
    try:
        vectors = pipeline.embedder.embed([crop])
        if vectors is None or len(vectors) == 0:
            return np.zeros(0, dtype=np.float32)
        vector = np.asarray(vectors[0], dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm > 0 else np.zeros(0, dtype=np.float32)
    except Exception as exc:
        log.warning("DINOv2 外观特征不可用，退回文本/颜色匹配: %s", exc)
        return np.zeros(0, dtype=np.float32)


def _normalized_blob(blob, dim: int = 0) -> np.ndarray:
    if not blob:
        return np.zeros(0, dtype=np.float32)
    vector = np.frombuffer(blob, dtype=np.float32)
    if dim and vector.size != dim:
        return np.zeros(0, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else np.zeros(0, dtype=np.float32)


@dataclass
class VlmIngestResult:
    detections: list[dict]
    matched: int = 0
    new: int = 0
    ambiguous: int = 0
    elapsed_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "detections": self.detections,
            "matched": self.matched,
            "new": self.new,
            "ambiguous": self.ambiguous,
            "elapsed_ms": self.elapsed_ms,
        }


class VlmIdentityIngestor:
    def __init__(self, pipeline: FindyPipeline, cfg: Config, catalog: ObjectCatalog):
        self.pipeline = pipeline
        self.cfg = cfg
        self.catalog = catalog
        self.db = pipeline.db
        self._class_cache: dict[str, int] = {}

    def _resolve_class(self, category: str) -> tuple[int, str]:
        category = (category or "未知物品").strip()
        obj = self.catalog.match_alias(category)
        if obj is not None:
            return int(self.pipeline.class_ids[obj.zh]), obj.zh
        if category in self._class_cache:
            return self._class_cache[category], category
        class_id = self.db.ensure_object_class(category)
        self.pipeline.class_ids[category] = class_id
        self._class_cache[category] = class_id
        return class_id, category

    def _candidate_tracks(self, class_id: int, class_zh: str) -> list[dict]:
        # VLM 类别名会随角度/描述变化；身份候选池不能只看同名类别，
        # 否则同一物品会被不同 category 反复建档。最终由 DINOv2 + 文本 + 颜色决定。
        return self.db.list_tracks(status="active", limit=1000)

    # 兼容旧调用
    def ingest(
        self,
        *,
        capture_id: int,
        image,
        vlm_result: dict[str, Any],
        provider: str | None,
        model_id: str | None,
    ) -> VlmIngestResult:
        return self.ingest_vlm(
            capture_id=capture_id,
            image=image,
            vlm_result=vlm_result,
            provider=provider,
            model_id=model_id,
        )

    def ingest_vlm(
        self,
        *,
        capture_id: int,
        image,
        vlm_result: dict[str, Any],
        provider: str | None,
        model_id: str | None,
    ) -> VlmIngestResult:
        started = time.perf_counter()
        capture = self.db.get_capture(capture_id) or {}
        width, height = image.size
        uncertainty = str(vlm_result.get("uncertainty") or "high")
        base_conf = UNCERTAINTY_CONF.get(uncertainty, 0.42)
        results: list[dict] = []
        matched = new = ambiguous = 0
        crop_dir = self.cfg.crops_dir / str(capture_id)
        crop_dir.mkdir(parents=True, exist_ok=True)
        used_tracks: set[int] = set()
        try:
            view_cache = self.db.track_views_for_classes(
                list(self.pipeline.class_ids.values()), max_per_track=8
            )
        except Exception:
            log.exception("读取多视角身份特征失败，使用主原型")
            view_cache = {}
        visual_features = 0
        for idx, det in enumerate(vlm_result.get("detections") or []):
            bbox = det.get("bbox_norm")
            if not (isinstance(bbox, list) and len(bbox) == 4):
                continue
            try:
                x1, y1, x2, y2 = [float(v) for v in bbox]
            except (TypeError, ValueError):
                continue
            if x2 <= x1 or y2 <= y1:
                continue
            px = (x1 * width, y1 * height, x2 * width, y2 * height)
            crop = crop_with_margin(image, px)
            if crop is None:
                continue
            category = str(det.get("category") or "未知物品")
            class_id, class_zh = self._resolve_class(category)
            color_hex, color_name, color_hist = color_features(crop)
            embedding = _embed_crop(self.pipeline, crop)
            if embedding.size:
                visual_features += 1
            region = assign_region(px, width, height, self.pipeline.regions)
            region_id = self.pipeline.region_ids.get(region.name) if region else None
            region_name = region.name if region else self.pipeline._fallback_position(px, width, height)
            cur_bbox_norm = (x1, y1, x2, y2)
            cur_bbox_text = fmt_bbox(cur_bbox_norm)
            attrs = det.get("attributes") if isinstance(det.get("attributes"), dict) else {}
            description = str(det.get("description") or "")
            incoming_text = " ".join(
                [category, description, *(str(v) for v in attrs.values())]
            )
            candidates = self._candidate_tracks(class_id, class_zh)
            scored: list[tuple[int, float, str]] = []
            for track in candidates:
                if int(track["id"]) in used_tracks:
                    continue
                text_sim = text_similarity(incoming_text, _track_text(track))
                c_hist = (
                    np.frombuffer(track["color_hist"], dtype=np.float32)
                    if track.get("color_hist")
                    else None
                )
                c_sim = color_similarity(c_hist, color_hist)
                proto = _normalized_blob(track.get("prototype"))
                v_sim = cosine_similarity(proto, embedding) if embedding.size and proto.size else 0.0
                for view in view_cache.get(int(track["id"]), []):
                    view_emb = _normalized_blob(view.get("embedding"))
                    if view_emb.size and embedding.size:
                        v_sim = max(v_sim, cosine_similarity(view_emb, embedding))
                z = zone_prior(track.get("last_region_id"), region_id)
                r = recency_score(track.get("last_seen_utc"), self.cfg.matching.recency_tau_hours)
                iou = bbox_iou(
                    tuple(float(v) for v in str(track.get("last_bbox_norm") or "").split(","))
                    if track.get("last_bbox_norm")
                    else None,
                    cur_bbox_norm,
                )
                if embedding.size:
                    score = (
                        0.30 * text_sim
                        + 0.40 * v_sim
                        + 0.10 * c_sim
                        + 0.08 * z
                        + 0.07 * r
                        + 0.05 * iou
                    )
                    if int(track["class_id"]) != class_id:
                        score *= float(self.cfg.matching.cross_class_factor)
                    reason = (
                        f"外观 {v_sim:.2f} / VLM文本 {text_sim:.2f} / 颜色 {c_sim:.2f}"
                        f" / 区域 {z:.2f} / IoU {iou:.2f}"
                    )
                else:
                    score = (
                        0.42 * text_sim
                        + 0.18 * c_sim
                        + 0.20 * z
                        + 0.10 * r
                        + 0.10 * iou
                    )
                    if int(track["class_id"]) != class_id:
                        score *= float(self.cfg.matching.cross_class_factor)
                    reason = (
                        f"VLM文本 {text_sim:.2f} / 颜色 {c_sim:.2f}"
                        f" / 区域 {z:.2f} / IoU {iou:.2f}"
                    )
                scored.append((int(track["id"]), float(score), reason))
            scored.sort(key=lambda x: x[1], reverse=True)
            best = scored[0] if scored else None
            second = scored[1][1] if len(scored) > 1 else None
            status = "new"
            if best:
                score = best[1]
                margin_ok = second is None or score - second >= self.cfg.vision.vlm_match_margin
                if score >= self.cfg.vision.vlm_accept_threshold and margin_ok:
                    status = "matched"
                elif score >= self.cfg.vision.vlm_uncertain_threshold:
                    status = "ambiguous"
            track_id: int | None = None
            method = "vlm_new"
            link_status = "new"
            pending_link_id = None
            if status == "matched":
                track_id = best[0]
                used_tracks.add(track_id)
                method, link_status = "vlm_hybrid", "matched"
                if embedding.size:
                    self.db.update_track(
                        track_id,
                        embedding,
                        color_hist,
                        color_name,
                        color_hex,
                        capture.get("captured_at_utc"),
                        capture_id,
                        region_id,
                        bbox_norm=cur_bbox_text,
                        alpha=self.cfg.matching.prototype_alpha,
                    )
                    self.pipeline._remember_view(
                        track_id,
                        embedding,
                        color_hist,
                        detection_id=None,
                        bbox_norm=cur_bbox_text,
                        region_id=region_id,
                        observed_at_utc=capture.get("captured_at_utc"),
                    )
                self.db.update_track_visual(
                    track_id,
                    description=description or None,
                    attributes_json=json.dumps(attrs, ensure_ascii=False) if attrs else None,
                    seen_iso=capture.get("captured_at_utc"),
                    capture_id=capture_id,
                    region_id=region_id,
                    bbox_norm=cur_bbox_text,
                )
                matched += 1
            elif status == "ambiguous":
                method, link_status = "vlm_pending", "ambiguous"
                ambiguous += 1
            else:
                track_id = self.db.create_track(
                    class_id=class_id,
                    label=category,
                    color=color_name,
                    color_hex=color_hex,
                    prototype=embedding if embedding.size else np.zeros(8, dtype=np.float32),
                    color_hist=color_hist,
                    seen_iso=capture.get("captured_at_utc"),
                    capture_id=capture_id,
                    region_id=region_id,
                    bbox_norm=cur_bbox_text,
                    first_region_name=region_name,
                )
                self.db.update_track_visual(
                    track_id,
                    description=description or None,
                    attributes_json=json.dumps(attrs, ensure_ascii=False) if attrs else None,
                    seen_iso=capture.get("captured_at_utc"),
                    capture_id=capture_id,
                    region_id=region_id,
                    bbox_norm=cur_bbox_text,
                )
                used_tracks.add(track_id)
                new += 1
            crop_path = crop_dir / f"vlm{idx:02d}_{class_zh}.jpg"
            try:
                crop.save(crop_path, format="JPEG", quality=90)
            except Exception:
                crop_path = None
            detection_id = self.db.add_detection(
                {
                    "capture_id": capture_id,
                    "track_id": track_id,
                    "class_id": class_id,
                    "region_id": region_id,
                    "region_name": region_name,
                    "bbox_norm": cur_bbox_text,
                    "bbox_px": fmt_bbox(px),
                    "conf": base_conf,
                    "crop_path": str(crop_path) if crop_path else None,
                    "embedding": embedding.astype(np.float32).tobytes() if embedding.size else b"",
                    "color_hist": color_hist.astype(np.float32).tobytes(),
                    "color_hex": color_hex,
                    "link_score": best[1] if best else 0.0,
                    "link_method": method,
                    "link_status": link_status,
                    "captured_at_utc": capture.get("captured_at_utc"),
                    "created_at_utc": utc_now_iso(),
                }
            )
            if status == "new" and track_id:
                self.db.set_first_observation(
                    track_id,
                    capture_id=capture_id,
                    detection_id=detection_id,
                    region_id=region_id,
                    region_name=region_name,
                    bbox_norm=cur_bbox_text,
                )
                if embedding.size:
                    self.pipeline._remember_view(
                        track_id,
                        embedding,
                        color_hist,
                        detection_id=detection_id,
                        bbox_norm=cur_bbox_text,
                        region_id=region_id,
                        observed_at_utc=capture.get("captured_at_utc"),
                    )
            if status == "ambiguous" and best:
                pending_link_id = self.db.add_pending_link(
                    detection_id=detection_id,
                    capture_id=capture_id,
                    class_id=class_id,
                    best_track_id=best[0],
                    best_score=best[1],
                    second_score=second,
                    margin=round(best[1] - second, 4) if second is not None else None,
                    reason=best[2],
                )
                for cand_id, cand_score, _ in scored[:3]:
                    self.db.add_link_candidate(detection_id, cand_id, cand_score)
            if track_id:
                self.pipeline.record_confirmed_observation(
                    track_id=track_id,
                    detection_id=detection_id,
                    capture_id=capture_id,
                    region_id=region_id,
                    region_name=region_name,
                    observed_at_utc=capture.get("captured_at_utc"),
                    confidence=base_conf,
                    roi_image=None,
                    feature_bytes=0,
                )
            results.append(
                {
                    "detection_id": detection_id,
                    "track_id": track_id,
                    "pending_link_id": pending_link_id,
                    "class": class_zh,
                    "category": category,
                    "confidence": base_conf,
                    "bbox_norm": bbox,
                    "region": region_name,
                    "link_status": link_status,
                    "link_method": method,
                    "description": description,
                    "attributes": attrs,
                }
            )
        total_ms = int((time.perf_counter() - started) * 1000)
        self.db.update_capture_processing(
            capture_id,
            vlm_provider=provider,
            vlm_model=model_id,
            detections_count=len(results),
            processing_status="done",
            processing_finished_at_utc=utc_now_iso(),
        )
        return VlmIngestResult(results, matched=matched, new=new, ambiguous=ambiguous, elapsed_ms=total_ms)
