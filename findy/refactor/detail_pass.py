"""变化区域裁剪识别（detail pass）。

为什么需要
----------
整图识别对小物体天然不友好：1920×1080 缩到模型输入尺寸后，一个耳机盒可能只剩
几十个像素。2026-12-06 实测：同一帧整图识别**漏掉**白色耳机盒，而把该区域裁剪
放大后单独送出，模型准确识别为「耳机盒」（1.6s）。

做法
----
1. 每台相机保留上一帧（内存）；
2. 新帧到来先用本地变化检测（`findy.edge.change_detection`）找出变化区域——
   没变化就**不调用云端**（省钱）；
3. 把每个变化区域裁剪（带边距）并放大到至少 `min_crop_px`；
4. 对每个裁剪图单独发一次 VLM 请求，要求返回相对该裁剪图的归一化 bbox；
5. 把 bbox 映射回整图坐标，交给 Observation Engine 建观察（后续自动建物品/关联）。

边界
----
* 只负责"裁剪 + 请求 + 坐标映射"，不写库、不建 Object；
* 单次抓拍最多 `vlm_detail_max_regions` 个区域，避免一条帧打爆调用量；
* 关闭时完全不影响原有链路（默认关闭）。
"""

from __future__ import annotations

import io
import json
import logging
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

from ..edge.change_detection import ChangeDetectionConfig, ChangeDetector

log = logging.getLogger(__name__)

DETAIL_PROMPT = (
    "这是桌面照片中裁剪出来的一小块区域（已放大）。请只识别这块区域里能看清的物品。\n"
    "只输出 JSON："
    '{"objects":[{"category":"物品中文名","description":"外观描述",'
    '"bbox":[x1,y1,x2,y2],"confidence":0.0}]}\n'
    "要求：\n"
    "1. bbox 是相对**这张裁剪图**的 0-1 归一化坐标；\n"
    "2. 最多 5 个物品，按可信度排序；看不清就不要列；\n"
    "3. category 用简短中文名（例如 耳机盒 / 钥匙 / 笔）。"
)


@dataclass
class CropRequest:
    """一次待识别的裁剪请求（坐标均为整图归一化）。"""

    x: float
    y: float
    w: float
    h: float
    image: Image.Image          # 已放大的裁剪图
    jpeg: bytes

    def to_dict(self) -> dict[str, Any]:
        return {"x": round(self.x, 4), "y": round(self.y, 4),
                "w": round(self.w, 4), "h": round(self.h, 4)}


class DetailPass:
    """变化区域裁剪识别。线程内使用即可（内部按 camera_id 存上一帧）。"""

    def __init__(
        self,
        cfg: Any,
        *,
        detector: ChangeDetector | None = None,
    ) -> None:
        self.cfg = cfg
        detect_cfg = ChangeDetectionConfig()
        self.detector = detector or ChangeDetector(detect_cfg)
        self._prev: dict[int, np.ndarray] = {}

    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.cfg.vision, "vlm_detail_enabled", False))

    @property
    def max_regions(self) -> int:
        return max(1, int(getattr(self.cfg.vision, "vlm_detail_max_regions", 3)))

    @property
    def min_crop_px(self) -> int:
        return max(64, int(getattr(self.cfg.vision, "vlm_detail_min_crop_px", 320)))

    # ------------------------------------------------------------------
    def changed_regions(self, camera_id: int, image: Image.Image) -> list[dict[str, float]]:
        """与上一帧比较，返回变化区域（整图归一化 x,y,w,h）。无变化返回空。"""
        frame = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()  # RGB->BGR
        prev = self._prev.get(camera_id)
        self._prev[camera_id] = frame
        if prev is None or prev.shape != frame.shape:
            return []
        try:
            assessment = self.detector.compare_frames(prev, frame)
        except Exception:  # noqa: BLE001 - 检测失败不应影响主链路
            log.warning("detail pass 变化检测失败", exc_info=True)
            return []
        if not assessment.has_change:
            return []
        regions = sorted(assessment.regions, key=lambda r: r.area_ratio, reverse=True)
        return [{"x": float(r.x), "y": float(r.y), "w": float(r.w), "h": float(r.h)}
                for r in regions[: self.max_regions]]

    def build_crops(
        self, image: Image.Image, regions: list[dict[str, float]], *, margin: float | None = None
    ) -> list[CropRequest]:
        """按变化区域裁剪并放大，返回待识别的 JPEG。"""
        width, height = image.size
        if margin is None:
            margin = float(getattr(self.cfg.vision, "vlm_detail_margin", 0.08) or 0.08)
        crops: list[CropRequest] = []
        for region in regions:
            x, y, w, h = region["x"], region["y"], region["w"], region["h"]
            pad_x, pad_y = w * margin, h * margin
            x1 = max(0.0, x - pad_x)
            y1 = max(0.0, y - pad_y)
            x2 = min(1.0, x + w + pad_x)
            y2 = min(1.0, y + h + pad_y)
            if x2 - x1 <= 0 or y2 - y1 <= 0:
                continue
            box = (int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                continue
            crop = image.crop(box)
            # 放大到至少 min_crop_px，保证小物体有足够像素
            scale = max(1, int(np.ceil(self.min_crop_px / max(1, min(crop.size)))))
            if scale > 1:
                crop = crop.resize(
                    (crop.width * scale, crop.height * scale), Image.LANCZOS
                )
            buf = io.BytesIO()
            crop.convert("RGB").save(buf, format="JPEG", quality=92)
            crops.append(
                CropRequest(x=x1, y=y1, w=x2 - x1, h=y2 - y1, image=crop, jpeg=buf.getvalue())
            )
        return crops

    # ------------------------------------------------------------------
    @staticmethod
    def parse_detail_payload(raw_text: str) -> list[dict[str, Any]]:
        """从模型输出里取出 objects 列表（容忍代码块/前后杂字）。"""
        text = (raw_text or "").strip()
        if not text:
            return []
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return []
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return []
        objects = payload.get("objects")
        if not isinstance(objects, list):
            return []
        clean: list[dict[str, Any]] = []
        for item in objects:
            if not isinstance(item, dict):
                continue
            category = str(item.get("category") or "").strip()
            if not category:
                continue
            bbox = item.get("bbox")
            if not (isinstance(bbox, list) and len(bbox) == 4):
                continue
            try:
                x1, y1, x2, y2 = (float(v) for v in bbox)
            except (TypeError, ValueError):
                continue
            if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
                continue
            try:
                confidence = float(item.get("confidence") or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            clean.append(
                {
                    "category": category,
                    "description": str(item.get("description") or ""),
                    "bbox_local": [x1, y1, x2, y2],
                    "confidence": max(0.0, min(1.0, confidence)),
                }
            )
        return clean

    @staticmethod
    def map_to_full(
        crop: CropRequest, objects: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """把裁剪图内的归一化 bbox 映射回整图归一化坐标。"""
        mapped: list[dict[str, Any]] = []
        for obj in objects:
            x1, y1, x2, y2 = obj["bbox_local"]
            mapped.append(
                {
                    "category": obj["category"],
                    "description": obj.get("description") or "",
                    "bbox": [
                        round(crop.x + x1 * crop.w, 6),
                        round(crop.y + y1 * crop.h, 6),
                        round(crop.x + x2 * crop.w, 6),
                        round(crop.y + y2 * crop.h, 6),
                    ],
                    "confidence": obj.get("confidence") or 0.0,
                    "identification_status": "identified"
                    if (obj.get("confidence") or 0.0) >= 0.6
                    else "uncertain",
                    "appearance_features": {"source": "detail_pass"},
                }
            )
        return mapped