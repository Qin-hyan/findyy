"""物品身份认领、历史回溯、撤销与拆分。

数据概念与现有库的对应关系（不新建重复概念）：
- Category：object_classes / detections.class_id；
- Object ID：tracks.id，对外稳定号为 tracks.object_uid；
- Observation：detections，track_id 为空表示尚未归属身份。

本模块优先复用 tracks / detections / pending_links / track_views / track_events。
"""

from __future__ import annotations

import io
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .config import Config, REPO_ROOT
from .imaging import color_similarity
from .matcher import bbox_iou, cosine_similarity, zone_prior
from .pipeline import FindyPipeline
from .util import utc_now_iso

log = logging.getLogger(__name__)

PENDING_CLAIM = "identity_claim"
PENDING_BACKFILL = "identity_backfill"


def _blob(value) -> np.ndarray:
    if not value:
        return np.zeros(0, dtype=np.float32)
    vector = np.frombuffer(value, dtype=np.float32)
    if vector.size == 0:
        return vector
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else np.zeros(0, dtype=np.float32)


def _parse_bbox(text: str | None) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    try:
        values = tuple(float(v) for v in str(text).split(","))
    except (TypeError, ValueError):
        return None
    return values if len(values) == 4 else None


@dataclass
class BackfillResult:
    linked: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    skipped_cooccurrence: int = 0
    elapsed_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "linked": len(self.linked),
            "linked_detection_ids": [item["detection_id"] for item in self.linked],
            "candidates": self.candidates[:8],
            "skipped_cooccurrence": self.skipped_cooccurrence,
            "elapsed_ms": self.elapsed_ms,
        }


class IdentityService:
    def __init__(self, pipeline: FindyPipeline, cfg: Config):
        self.pipeline = pipeline
        self.cfg = cfg
        self.db = pipeline.db

    # ---------------- 待确认列表 ----------------
    def pending_items(self, limit: int = 100) -> list[dict]:
        items: list[dict] = []
        for row in self.db.list_pending_links(limit=limit, status="pending"):
            det = self.db.get_detection(int(row["detection_id"])) or {}
            candidates = self.db.link_candidates(int(row["detection_id"]))
            best_id = row.get("best_track_id")
            best = self.db.get_track(int(best_id)) if best_id else None
            items.append(
                {
                    "id": f"p-{row['id']}",
                    "pending_link_id": int(row["id"]),
                    "detection_id": int(row["detection_id"]),
                    "capture_id": int(row["capture_id"]),
                    "category": row.get("name_zh"),
                    "class_id": int(row["class_id"]),
                    "name": (best or {}).get("label") or row.get("name_zh") or "",
                    "suggested_object_id": int(best_id) if best_id else None,
                    "suggested_object_uid": (best or {}).get("object_uid"),
                    "suggested_name": (best or {}).get("label") or row.get("name_zh") or "",
                    "best_score": row.get("best_score"),
                    "second_score": row.get("second_score"),
                    "margin": row.get("margin"),
                    "reason": row.get("reason"),
                    "created_at_utc": row.get("created_at_utc"),
                    "captured_at_local": row.get("captured_at_local"),
                    "source_kind": row.get("source_kind") or "unknown",
                    "bbox_norm": [float(v) for v in str(det.get("bbox_norm") or "0,0,1,1").split(",")],
                    "confidence": det.get("conf"),
                    "crop_url": f"/api/detections/{row['detection_id']}/crop?enhanced=1",
                    "image_url": f"/api/captures/{row['capture_id']}/image?enhanced=1",
                    "candidates": candidates,
                }
            )
        return items

    # ---------------- 认领 ----------------
    def _load_target_detection(
        self, *, pending_id: int | None, detection_id: int | None
    ) -> tuple[dict | None, dict]:
        pending = None
        if pending_id is not None:
            pending = self.db.get_pending_link(int(pending_id))
            if pending is None:
                raise KeyError("待确认关联不存在")
            if pending["status"] != "pending":
                raise ValueError(f"该关联已处理（{pending['status']}）")
            detection_id = int(pending["detection_id"])
        if detection_id is None:
            raise ValueError("需要 pending_link_id 或 detection_id")
        det = self.db.get_detection(int(detection_id))
        if det is None:
            raise KeyError("观测记录不存在")
        if det.get("track_id") is not None:
            raise ValueError("该观测已经归属物品身份，请使用拆分/改绑接口")
        return pending, det

    def _new_track_from_detection(
        self,
        det: dict,
        *,
        name: str,
        description: str | None = None,
        user_confirmed: bool = True,
    ) -> int:
        emb = _blob(det.get("embedding"))
        hist = _blob(det.get("color_hist"))
        if emb.size == 0:
            # 允许无 DINO 的 VLM 旧观测建档，但不能冒充强视觉身份。
            emb = np.zeros(8, dtype=np.float32)
        if hist.size == 0:
            hist = np.zeros(15, dtype=np.float32)
        track_id = self.db.create_track(
            class_id=int(det["class_id"]),
            label=name,
            color=None,
            color_hex=det.get("color_hex"),
            prototype=emb,
            color_hist=hist,
            seen_iso=det.get("captured_at_utc"),
            capture_id=int(det["capture_id"]),
            region_id=det.get("region_id"),
            bbox_norm=det.get("bbox_norm"),
            user_confirmed=user_confirmed,
            first_detection_id=int(det["id"]),
            first_region_name=det.get("region_name"),
        )
        self.db.set_first_observation(
            track_id,
            capture_id=int(det["capture_id"]),
            detection_id=int(det["id"]),
            region_id=det.get("region_id"),
            region_name=det.get("region_name"),
            bbox_norm=det.get("bbox_norm"),
        )
        if description:
            self.db.update_track_visual(
                track_id,
                description=description,
                attributes_json=None,
                seen_iso=det.get("captured_at_utc"),
                capture_id=int(det["capture_id"]),
                region_id=det.get("region_id"),
                bbox_norm=det.get("bbox_norm"),
            )
        return track_id

    def _attach_detection(
        self,
        det: dict,
        track_id: int,
        *,
        method: str,
        score: float,
        pending_id: int | None = None,
        remember_view: bool = True,
    ) -> None:
        emb = _blob(det.get("embedding"))
        hist = _blob(det.get("color_hist"))
        self.db.attach_detection(int(det["id"]), track_id, score, method, "manual")
        self.db.set_first_observation(
            track_id,
            capture_id=int(det["capture_id"]),
            detection_id=int(det["id"]),
            region_id=det.get("region_id"),
            region_name=det.get("region_name"),
            bbox_norm=det.get("bbox_norm"),
        )
        self.db.set_track_last_observation(
            track_id,
            seen_iso=det.get("captured_at_utc"),
            capture_id=int(det["capture_id"]),
            region_id=det.get("region_id"),
            bbox_norm=det.get("bbox_norm"),
        )
        if remember_view and emb.size:
            self.pipeline._remember_view(
                track_id,
                emb,
                hist if hist.size else None,
                detection_id=int(det["id"]),
                bbox_norm=det.get("bbox_norm"),
                region_id=det.get("region_id"),
                observed_at_utc=det.get("captured_at_utc"),
            )
        if pending_id is not None:
            self.db.resolve_pending_link(int(pending_id), "confirmed", track_id)

    def _record_confirmed(self, det: dict, track_id: int) -> None:
        try:
            self.pipeline.record_confirmed_observation(
                track_id=track_id,
                detection_id=int(det["id"]),
                capture_id=int(det["capture_id"]),
                region_id=det.get("region_id"),
                region_name=det.get("region_name"),
                observed_at_utc=det.get("captured_at_utc"),
                confidence=det.get("conf"),
                roi_image=None,
                feature_bytes=len(det.get("embedding") or b""),
            )
        except Exception:
            log.exception("写入认领后的位置记忆失败（不影响身份关系）")

    def claim(
        self,
        *,
        pending_id: int | None = None,
        detection_id: int | None = None,
        name: str | None = None,
        object_id: int | None = None,
        description: str | None = None,
        backfill: bool = True,
    ) -> dict:
        pending, det = self._load_target_detection(
            pending_id=pending_id, detection_id=detection_id
        )
        clean_name = (name or "").strip()
        if clean_name and len(clean_name) > 60:
            raise ValueError("名称最多 60 字")
        created = False
        if object_id is not None:
            track = self.db.get_track(int(object_id))
            if track is None or track.get("status") != "active":
                raise KeyError("目标 Object ID 不存在或不可用")
            track_id = int(object_id)
            if clean_name:
                self.db.update_track_label(track_id, clean_name, user_confirmed=True)
            method = "claim_existing"
        else:
            label = clean_name or str(det.get("name_zh") or "物品")
            track_id = self._new_track_from_detection(det, name=label, description=description)
            created = True
            method = "claim_new"

        self._attach_detection(
            det,
            track_id,
            method=method,
            score=float((pending or {}).get("best_score") or 1.0),
            pending_id=int(pending["id"]) if pending else None,
            remember_view=True,
        )
        self._record_confirmed(det, track_id)
        claim_id = f"claim-{uuid.uuid4().hex[:12]}"
        links = [
            {
                "detection_id": int(det["id"]),
                "previous_track_id": None,
                "pending_id": int(pending["id"]) if pending else None,
                "score": float((pending or {}).get("best_score") or 1.0),
                "method": method,
            }
        ]
        backfill_result = BackfillResult()
        if backfill:
            backfill_result = self.backfill(
                track_id,
                exclude_detection_id=int(det["id"]),
                claim_id=claim_id,
            )
            links.extend(backfill_result.linked)
        self.db.recompute_track_identity(track_id)
        event_id = self.db.add_track_event(
            PENDING_CLAIM,
            track_id=track_id,
            detection_id=int(det["id"]),
            capture_id=int(det["capture_id"]),
            score=float((pending or {}).get("best_score") or 1.0),
            detail={
                "claim_id": claim_id,
                "name": clean_name or None,
                "mode": method,
                "created_track": created,
                "links": links,
            },
        )
        track = self.db.get_track(track_id) or {}
        return {
            "ok": True,
            "claim_id": claim_id,
            "claim_event_id": event_id,
            "object_id": track_id,
            "object_uid": track.get("object_uid"),
            "name": track.get("label"),
            "created": created,
            "linked_observations": len(links),
            "backfill": backfill_result.to_dict(),
            "object": _object_view(track),
        }

    # ---------------- 历史回溯 ----------------
    def _track_views(self, track_id: int) -> list[np.ndarray]:
        out = []
        for view in self.db.track_views(track_id, limit=12):
            vec = _blob(view.get("embedding"))
            if vec.size:
                out.append(vec)
        return out

    def _score_detection(
        self, det: dict, track: dict, view_vectors: list[np.ndarray]
    ) -> float | None:
        emb = _blob(det.get("embedding"))
        proto = _blob(track.get("prototype"))
        if emb.size == 0 or proto.size == 0:
            return None
        visual = cosine_similarity(proto, emb)
        for vec in view_vectors:
            if vec.size == emb.size:
                visual = max(visual, cosine_similarity(vec, emb))
        hist = _blob(det.get("color_hist"))
        target_hist = _blob(track.get("color_hist"))
        color = color_similarity(hist, target_hist)
        zone = zone_prior(track.get("last_region_id"), det.get("region_id"))
        score = float(0.82 * visual + 0.13 * color + 0.05 * zone)
        if int(det["class_id"]) != int(track["class_id"]):
            # 类别名会随 VLM 描述变化；跨类仅降权，不硬切，避免同一物品断档。
            score *= float(self.cfg.matching.cross_class_factor)
        return score

    def backfill(
        self,
        track_id: int,
        *,
        exclude_detection_id: int | None = None,
        claim_id: str | None = None,
        limit: int = 500,
    ) -> BackfillResult:
        started = time.perf_counter()
        result = BackfillResult()
        target = self.db.get_track(track_id)
        if not target or target.get("status") != "active":
            return result
        tracks = [
            t for t in self.db.list_tracks(status="active", limit=1000)
            if int(t["id"]) != int(track_id)
        ]
        track_views = {int(t["id"]): self._track_views(int(t["id"])) for t in tracks}
        target_views = self._track_views(int(track_id))
        target_captures = self.db.track_capture_ids(int(track_id))
        cfg = self.cfg.matching
        auto_score = float(getattr(cfg, "history_auto_score", 0.86))
        auto_embedding = float(getattr(cfg, "history_auto_embedding", 0.84))
        candidate_score = float(getattr(cfg, "history_candidate_score", 0.70))
        margin_required = float(getattr(cfg, "history_match_margin", 0.04))
        max_links = int(getattr(cfg, "history_max_links", 100))

        for det in self.db.unassigned_detections(limit=limit):
            if exclude_detection_id and int(det["id"]) == int(exclude_detection_id):
                continue
            if int(det["capture_id"]) in target_captures:
                # 同一帧里同时出现的两个框不可能是同一个物品。
                result.skipped_cooccurrence += 1
                continue
            target_score = self._score_detection(det, target, target_views)
            if target_score is None:
                continue
            other_scores = []
            for track in tracks:
                score = self._score_detection(
                    det, track, track_views.get(int(track["id"]), [])
                )
                if score is not None:
                    other_scores.append(score)
            best_other = max(other_scores) if other_scores else None
            margin_ok = best_other is None or target_score - best_other >= margin_required
            emb_sim = cosine_similarity(_blob(det.get("embedding")), _blob(target.get("prototype")))
            for vec in target_views:
                if vec.size:
                    emb_sim = max(emb_sim, cosine_similarity(_blob(det.get("embedding")), vec))
            if (
                target_score >= auto_score
                and emb_sim >= auto_embedding
                and margin_ok
                and len(result.linked) < max_links
            ):
                pending = self.db.pending_link_for_detection(int(det["id"]))
                self._attach_detection(
                    det,
                    int(track_id),
                    method="history_backfill",
                    score=target_score,
                    pending_id=int(pending["id"]) if pending else None,
                    remember_view=True,
                )
                result.linked.append(
                    {
                        "detection_id": int(det["id"]),
                        "previous_track_id": None,
                        "pending_id": int(pending["id"]) if pending else None,
                        "score": round(target_score, 6),
                        "embedding_similarity": round(emb_sim, 6),
                        "method": "history_backfill",
                    }
                )
            elif target_score >= candidate_score:
                result.candidates.append(
                    {
                        "detection_id": int(det["id"]),
                        "capture_id": int(det["capture_id"]),
                        "score": round(target_score, 6),
                        "embedding_similarity": round(emb_sim, 6),
                        "reason": "medium_confidence_requires_user",
                    }
                )
        if result.linked:
            self.db.recompute_track_identity(int(track_id))
            self.db.add_track_event(
                PENDING_BACKFILL,
                track_id=int(track_id),
                score=max(item["score"] for item in result.linked),
                detail={
                    "claim_id": claim_id,
                    "linked": result.linked,
                    "candidate_count": len(result.candidates),
                },
            )
        result.elapsed_ms = int((time.perf_counter() - started) * 1000)
        return result

    # ---------------- 撤销 / 拆分 ----------------
    def undo_claim(self, claim_id: str) -> dict:
        event = None
        for candidate in self.db.track_events_for_claim(claim_id):
            if candidate["kind"] == PENDING_CLAIM:
                event = candidate
                break
        if event is None:
            raise KeyError("认领记录不存在")
        detail = event.get("detail") or {}
        links = detail.get("links") or []
        removed = []
        for link in links:
            det_id = int(link["detection_id"])
            det = self.db.get_detection(det_id)
            if det is None:
                continue
            self.db.detach_detection(det_id, method="identity_undo")
            if link.get("pending_id"):
                self.db.restore_pending_link(int(link["pending_id"]))
            removed.append(det_id)
        self.db.remove_memory_for_detections(removed)
        track_id = int(event["track_id"])
        self.db.recompute_track_identity(track_id)
        if detail.get("created_track"):
            remaining = self.db.track_sighting_count(track_id)
            if remaining == 0:
                with self.db.connect() as conn:
                    conn.execute("UPDATE tracks SET status='archived' WHERE id=?", (track_id,))
        self.db.add_track_event(
            "identity_claim_undone",
            track_id=track_id,
            detail={"claim_id": claim_id, "removed_detection_ids": removed},
        )
        return {"ok": True, "claim_id": claim_id, "removed": len(removed)}

    def split(self, track_id: int, detection_ids: list[int], label: str | None = None) -> dict:
        new_id = self.db.split_track_detections(int(track_id), detection_ids, label=label)
        track = self.db.get_track(new_id) or {}
        return {"ok": True, "source_object_id": int(track_id), "object": _object_view(track)}

    # ---------------- 旧数据补特征 ----------------
    def reconcile_low_confidence_pending(
        self, *, threshold: float = 0.72, limit: int = 300
    ) -> dict:
        """把“其实没有任何像的候选”的低分挂起观测落成新 Object ID。

        这只处理 best_score < threshold 的记录；接近阈值的仍保留给用户确认。
        新建后会立即执行历史回溯，把同一物品的其他低分/中分挂起观测并回来。
        """
        rows = list(reversed(self.db.list_pending_links(limit=limit, status="pending")))
        created = linked = skipped = 0
        for row in rows:
            if float(row.get("best_score") or 0.0) >= float(threshold):
                skipped += 1
                continue
            det = self.db.get_detection(int(row["detection_id"]))
            if det is None or det.get("track_id") is not None:
                continue
            label = str(row.get("name_zh") or det.get("name_zh") or "物品")
            track_id = self._new_track_from_detection(
                det, name=label, user_confirmed=False
            )
            self._attach_detection(
                det, track_id, method="pending_low_confidence_new", score=float(row.get("best_score") or 0.0)
            )
            self.db.resolve_pending_link(int(row["id"]), "rejected", track_id)
            self.db.add_track_event(
                "pending_new_object",
                track_id=track_id,
                detection_id=int(det["id"]),
                capture_id=int(det["capture_id"]),
                score=float(row.get("best_score") or 0.0),
                detail={"pending_link_id": int(row["id"]), "rule": "below_uncertain_threshold"},
            )
            self._record_confirmed(det, track_id)
            created += 1
            result = self.backfill(track_id, exclude_detection_id=int(det["id"]))
            linked += len(result.linked)
        self.db.meta_set("identity.reconcile_at", utc_now_iso())
        return {
            "ok": True,
            "threshold": float(threshold),
            "created_objects": created,
            "linked_back": linked,
            "kept_for_user": skipped,
            "remaining_pending": len(self.db.list_pending_links(limit=1000, status="pending")),
        }

    def rebuild_missing_visuals(self, limit: int = 500) -> dict:
        started = time.perf_counter()
        rows = self.db.detections_missing_embedding(limit=limit)
        updated = 0
        errors: list[str] = []
        touched: set[int] = set()
        for row in rows:
            path = Path(str(row.get("crop_path") or ""))
            if not path.is_absolute():
                path = REPO_ROOT / path
            if not path.exists():
                continue
            try:
                with Image.open(path) as im:
                    crop = im.convert("RGB")
                vector = np.asarray(self.pipeline.embedder.embed([crop])[0], dtype=np.float32)
                norm = float(np.linalg.norm(vector))
                if norm <= 0:
                    continue
                self.db.set_detection_embedding(int(row["id"]), vector / norm)
                if row.get("track_id"):
                    touched.add(int(row["track_id"]))
                updated += 1
            except Exception as exc:
                errors.append(f"detection {row['id']}: {type(exc).__name__}: {exc}")
                if len(errors) >= 10:
                    break
        with self.db.connect() as conn:
            zero_tracks = conn.execute(
                "SELECT id FROM tracks WHERE status='active'"
                " AND (prototype IS NULL OR length(prototype)=0 OR prototype=?)",
                (b"\x00" * 32,),
            ).fetchall()
        for row in zero_tracks:
            touched.add(int(row["id"]))
        rebuilt = 0
        for track_id in sorted(touched):
            if self.db.recompute_track_identity(track_id):
                rebuilt += 1
        self.db.meta_set("identity.visual_rebuild_at", utc_now_iso())
        return {
            "ok": not errors,
            "updated_detections": updated,
            "rebuilt_objects": rebuilt,
            "errors": errors,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }


def _object_view(track: dict) -> dict:
    if not track:
        return {}
    return {
        "object_id": int(track["id"]) if track.get("id") is not None else None,
        "object_uid": track.get("object_uid"),
        "name": track.get("label"),
        "category": track.get("name_zh"),
        "status": track.get("status"),
        "first_seen_utc": track.get("first_seen_utc"),
        "last_seen_utc": track.get("last_seen_utc"),
        "user_confirmed": bool(track.get("user_confirmed")),
    }
