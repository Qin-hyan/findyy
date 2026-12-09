"""把物品框紧一点：用"背景参考帧差值"求物品真实外接框。

问题
----
录入早期用固定中心框（0.25–0.75 / 0.20–0.80），物品小的时候框里大半是桌面，
外观指纹和颜色签名都被背景污染，身份判断也就变差。

做法
----
1. 录入开始时先抓一张"空桌面参考帧"（session.reference）；
2. 每帧与参考帧做差分 → 阈值 → 形态学去噪 → 取最大连通区域外接框；
3. 按比例留一点边距（默认 6%），并做合理性检查：
   变化面积太小（没拿东西）/太大（整个人挡住/光线突变）→ 返回 None，调用方回退。
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

DEFAULT_CENTER_BOX = [0.25, 0.20, 0.75, 0.80]


def _to_gray(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("L"), dtype=np.float32)


def tight_box(
    reference: Image.Image,
    frame: Image.Image,
    *,
    threshold: float = 22.0,
    min_area_ratio: float = 0.004,
    max_area_ratio: float = 0.85,
    pad_ratio: float = 0.06,
) -> list[float] | None:
    """返回物品的整图归一化框 [x1,y1,x2,y2]；不可靠时返回 None。"""
    try:
        ref = _to_gray(reference)
        cur = _to_gray(frame)
        if ref.shape != cur.shape:
            cur = np.asarray(frame.convert("L").resize((ref.shape[1], ref.shape[0])), dtype=np.float32)
        diff = np.abs(cur - ref)
    except Exception:  # noqa: BLE001
        log.warning("求物品框失败（图像维度异常）", exc_info=True)
        return None

    height, width = diff.shape
    mask = diff > threshold
    area_ratio = float(mask.mean())
    if area_ratio < min_area_ratio or area_ratio > max_area_ratio:
        return None

    box = _largest_component_box(mask)
    if box is None:
        return None
    x1, y1, x2, y2 = box
    pad_x = (x2 - x1) * pad_ratio
    pad_y = (y2 - y1) * pad_ratio
    nx1 = max(0.0, (x1 - pad_x) / width)
    ny1 = max(0.0, (y1 - pad_y) / height)
    nx2 = min(1.0, (x2 + pad_x) / width)
    ny2 = min(1.0, (y2 + pad_y) / height)
    if nx2 - nx1 < 0.02 or ny2 - ny1 < 0.02:
        return None
    return [round(nx1, 6), round(ny1, 6), round(nx2, 6), round(ny2, 6)]


def _largest_component_box(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    """找最大连通区域的外接框；没有 OpenCV 时退化为"变化像素的整体包围盒"。"""
    try:
        import cv2

        kernel = np.ones((3, 3), np.uint8)
        cleaned = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, kernel)
        cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_CLOSE, kernel, iterations=2)
        count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(cleaned, connectivity=8)
        best = None
        best_area = 0
        for idx in range(1, count):
            x, y, w, h, area = stats[idx]
            if area > best_area:
                best_area = int(area)
                best = (int(x), int(y), int(x + w), int(y + h))
        return best
    except Exception:  # noqa: BLE001 - 没有 cv2 时用投影法
        rows = np.where(mask.any(axis=1))[0]
        cols = np.where(mask.any(axis=0))[0]
        if rows.size == 0 or cols.size == 0:
            return None
        return (int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1)