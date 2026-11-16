"""同一物品重复建档审计（只提示，不自动合并）。

真实设备上小物品/位置变化时，匹配分数可能低于 accept 阈值而被新建；强行降低阈值会
误合并同款不同物品。这里给出“疑似重复”候选，由用户确认后调用既有
`/api/tracks/merge` 合并，保留可解释分数与证据。
"""

from __future__ import annotations

from typing import Any

import numpy as np

from .config import Config
from .db import Database
from .matcher import bbox_iou, combined_score, cosine_similarity, zone_prior
from .util import parse_bbox


def _vec(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    return np.frombuffer(blob, dtype=np.float32)


def _bbox(value: str | None):
    try:
        return parse_bbox(value)
    except Exception:
        return None


def _color_sim(a: np.ndarray | None, b: np.ndarray | None) -> float:
    """颜色直方图做余弦相似度（与 pipeline 一致）。"""
    return max(0.0, cosine_similarity(a, b))


def find_duplicate_candidates(
    db: Database,
    cfg: Config,
    *,
    limit: int = 20,
    min_score: float = 0.45,
    max_per_track: int = 2,
) -> list[dict[str, Any]]:
    tracks = db.list_tracks(status="active", limit=500)
    by_class: dict[int, list[dict]] = {}
    for track in tracks:
        by_class.setdefault(int(track["class_id"]), []).append(track)
    weights = cfg.matching.weights.__dict__
    pairs: list[dict[str, Any]] = []
    for class_id, group in by_class.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                emb = max(0.0, cosine_similarity(_vec(a.get("prototype")), _vec(b.get("prototype"))))
                color = _color_sim(_vec(a.get("color_hist")), _vec(b.get("color_hist")))
                iou = bbox_iou(_bbox(a.get("last_bbox_norm")), _bbox(b.get("last_bbox_norm")))
                zone = zone_prior(a.get("last_region_id"), b.get("last_region_id"))
                score = combined_score(emb, color, zone, 0.5, weights, spatial_iou=iou, spatial_bonus=cfg.matching.spatial_bonus)
                # 同类别还不够：颜色明显不同且位置不重叠，多半是同款不同物品
                if color < 0.70 and iou < 0.25:
                    continue
                if score < min_score:
                    continue
                pairs.append(
                    {
                        "score": round(score, 4),
                        "embedding_similarity": round(emb, 4),
                        "color_similarity": round(color, 4),
                        "bbox_iou": round(iou, 4),
                        "class_id": class_id,
                        "class_zh": a.get("name_zh"),
                        "a": _track_brief(db, a),
                        "b": _track_brief(db, b),
                    }
                )
    pairs.sort(key=lambda p: p["score"], reverse=True)
    # 每个档案最多保留 N 个建议，避免列表噪声
    counts: dict[int, int] = {}
    result: list[dict[str, Any]] = []
    for pair in pairs:
        a_id, b_id = pair["a"]["track_id"], pair["b"]["track_id"]
        if counts.get(a_id, 0) >= max_per_track or counts.get(b_id, 0) >= max_per_track:
            continue
        counts[a_id] = counts.get(a_id, 0) + 1
        counts[b_id] = counts.get(b_id, 0) + 1
        pair["level"] = "high" if pair["score"] >= 0.7 else ("medium" if pair["score"] >= 0.55 else "low")
        result.append(pair)
        if len(result) >= limit:
            break
    return result


def _track_brief(db: Database, track: dict) -> dict[str, Any]:
    dets = db.detections_for_track(int(track["id"]), limit=1)
    last = dets[0] if dets else {}
    return {
        "track_id": int(track["id"]),
        "label": track.get("label") or track.get("name_zh") or f"物品 #{track['id']}",
        "class_zh": track.get("name_zh"),
        "sightings": int(track.get("sightings") or 0),
        "last_seen_utc": track.get("last_seen_utc"),
        "last_local": last.get("captured_at_local"),
        "crop_url": f"/api/detections/{int(last['id'])}/crop" if last.get("id") else None,
        "user_created": bool(track.get("user_created")),
    }
