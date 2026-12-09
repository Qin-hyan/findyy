"""Observation Engine v8.

An Observation is one camera seeing one object candidate at one time.  It is
created before any Object exists and is allowed to remain unresolved forever.
No DINOv2/OWLv2 feature is written here.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from PIL import Image

from ..config import Config, REPO_ROOT
from ..db import Database
from ..imaging import color_features, crop_with_margin
from ..util import fmt_bbox, utc_now_iso
from ..zones import Region, assign_region
from .appearance_embed import AppearanceEmbedder
from .store import V8Store, new_uid
from .vision import VISION_PROMPT_VERSION

log = logging.getLogger(__name__)


class V8ObservationEngine:
    def __init__(self, cfg: Config, db: Database, regions: list[Region] | None = None):
        self.cfg = cfg
        self.db = db
        self.store = V8Store(db)
        self.regions = regions or []
        self.region_ids: dict[str, int] = {}
        self.crops_dir = Path(cfg.crops_dir)
        self.crops_dir.mkdir(parents=True, exist_ok=True)
        # 外观嵌入（可选）：没装模型/没开就返回 None，不影响原有流程
        self.embedder = AppearanceEmbedder(cfg)

    def create_many(
        self,
        *,
        capture: dict,
        vision: dict,
        image: Image.Image,
        regions: list[Region] | None = None,
    ) -> list[dict]:
        regions = regions if regions is not None else self.regions
        if regions and not self.region_ids:
            self.region_ids = self.db.sync_regions(int(capture["camera_id"]), regions)
        width, height = image.size
        # detail pass 与主链路可能对同一 capture 都建观察：用 prompt_version 区分目录，
        # 否则同名 d00.jpg 会互相覆盖（技术评审实测 11/500 组共用图片）
        tag = "detail" if str(vision.get("prompt_version") or "").startswith("detail") else "main"
        crop_dir = self.crops_dir / f"v8_{int(capture['id'])}_{tag}"
        crop_dir.mkdir(parents=True, exist_ok=True)
        created: list[dict] = []

        for idx, det in enumerate(vision.get("detections") or []):
            try:
                x1, y1, x2, y2 = [float(v) for v in det["bbox"]]
            except (KeyError, TypeError, ValueError):
                continue
            px = (x1 * width, y1 * height, x2 * width, y2 * height)
            crop = crop_with_margin(image, px)
            if crop is None:
                continue
            color_hex, color_name, color_hist = color_features(crop)
            embedding = None
            if bool(getattr(getattr(self.cfg, "embedding", None), "enabled", False)):
                embedding = self.embedder.embed(crop)
            region = assign_region(px, width, height, regions)
            region_id = self.region_ids.get(region.name) if region else None
            region_name = region.name if region else None
            crop_path = crop_dir / f"d{idx:02d}.jpg"
            crop.save(crop_path, format="JPEG", quality=90)
            confidence = float(det.get("confidence") or 0.0)
            identification = str(det.get("identification_status") or "uncertain")
            threshold = float(self.cfg.vision.v2_unknown_confidence)
            recognition_status = "unknown" if (
                identification in {"unknown", "uncertain"} or confidence < threshold
            ) else "recognized"
            appearance = {
                "vlm": det.get("appearance_features") or {},
                "color_hex": color_hex,
                "color_name": color_name,
                "color_hist": [float(v) for v in color_hist.tolist()],
                "region_name": region_name,
            }
            observation_uid = new_uid("obs")
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT INTO observations("
                    " observation_uid, capture_id, camera_id, device_id, observed_at_utc,"
                    " image_path, bbox_norm, region_id, region_name, category, description,"
                    " appearance_json, confidence, recognition_status, identity_status,"
                    " identification_status, uncertainty_reason, raw_vision_json,"
                    " prompt_version, model_version, created_at_utc)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'unresolved',?,?,?,?,?,?)",
                    (
                        observation_uid,
                        int(capture["id"]),
                        int(capture["camera_id"]),
                        capture.get("device_id"),
                        capture.get("captured_at_utc"),
                        self._relative(crop_path),
                        fmt_bbox((x1, y1, x2, y2)),
                        region_id,
                        region_name,
                        str(det.get("category") or "未知物品"),
                        str(det.get("description") or ""),
                        json.dumps(appearance, ensure_ascii=False),
                        confidence,
                        recognition_status,
                        identification,
                        str(det.get("uncertainty_reason") or ""),
                        json.dumps(det, ensure_ascii=False),
                        str(vision.get("prompt_version") or VISION_PROMPT_VERSION),
                        str(vision.get("model_version") or vision.get("model_id") or ""),
                        utc_now_iso(),
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM observations WHERE observation_uid=?", (observation_uid,)
                ).fetchone()
            if row:
                item = dict(row)
                item["appearance"] = appearance
                if embedding is not None:
                    try:
                        self.store.save_embedding(
                            observation_uid, embedding.vector, model_id=embedding.model_id
                        )
                        item["embedding_dim"] = embedding.dim
                    except Exception:  # noqa: BLE001 - 嵌入失败不影响观察
                        log.warning("保存外观嵌入失败", exc_info=True)
                created.append(item)
        if created:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE captures SET detections_count=?, processing_status='v2_observations'"
                    " WHERE id=?",
                    (len(created), int(capture["id"])),
                )
        return created

    def _relative(self, path: Path) -> str:
        try:
            return str(path.relative_to(REPO_ROOT))
        except ValueError:
            return str(path)
