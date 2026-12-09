"""变化区域裁剪识别（detail pass）单测。"""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw

from findy.config import Config
from findy.refactor.detail_pass import CropRequest, DetailPass

W, H = 640, 480


def _frame(with_rect: bool = False) -> Image.Image:
    img = Image.new("RGB", (W, H), (200, 200, 200))
    draw = ImageDraw.Draw(img)
    if with_rect:
        # 右下方出现一个白色小方块（模拟耳机盒）
        draw.rectangle((430, 320, 470, 360), fill=(252, 252, 252))
    else:
        draw.rectangle((430, 320, 470, 360), fill=(200, 200, 200))
    return img


@pytest.fixture()
def cfg():
    c = Config()
    c.vision.vlm_detail_enabled = True
    c.vision.vlm_detail_max_regions = 3
    c.vision.vlm_detail_min_crop_px = 320
    return c


def test_disabled_by_default():
    assert Config().vision.vlm_detail_enabled is False


def test_first_frame_has_no_regions(cfg):
    dp = DetailPass(cfg)
    assert dp.changed_regions(1, _frame()) == [], "第一帧没有参照，不应产生区域"


def test_change_region_detected(cfg):
    dp = DetailPass(cfg)
    dp.changed_regions(1, _frame())
    regions = dp.changed_regions(1, _frame(with_rect=True))
    assert regions, "画面出现新物体应检出区域"
    r = regions[0]
    assert 0.6 < r["x"] < 0.75, f"区域应在右侧，实际 x={r['x']}"
    assert 0.6 < r["y"] < 0.75, f"区域应在下方，实际 y={r['y']}"


def test_no_region_when_scene_static(cfg):
    dp = DetailPass(cfg)
    frame = _frame()
    dp.changed_regions(1, frame)
    assert dp.changed_regions(1, frame) == [], "同一帧重复送来不应报变化"


def test_crops_are_upscaled_and_encoded(cfg):
    dp = DetailPass(cfg)
    small = {"x": 0.68, "y": 0.66, "w": 0.06, "h": 0.08}
    crops = dp.build_crops(_frame(), [small])
    assert len(crops) == 1
    crop = crops[0]
    assert min(crop.image.size) >= cfg.vision.vlm_detail_min_crop_px, "裁剪图应被放大"
    assert crop.jpeg[:2] == b"\xff\xd8", "应是 JPEG"
    assert crop.w > small["w"], "应包含边距"


def test_parse_payload_tolerates_code_fence():
    raw = '```json\n{"objects":[{"category":"耳机盒","description":"白色","bbox":[0.1,0.2,0.3,0.4],"confidence":0.9}]}\n```'
    objects = DetailPass.parse_detail_payload(raw)
    assert len(objects) == 1
    assert objects[0]["category"] == "耳机盒"
    assert objects[0]["bbox_local"] == [0.1, 0.2, 0.3, 0.4]


def test_parse_payload_rejects_bad_bbox():
    raw = '{"objects":[{"category":"耳机盒","bbox":[0.9,0.2,0.1,0.4]}]}'
    assert DetailPass.parse_detail_payload(raw) == []
    raw2 = '{"objects":[{"category":"","bbox":[0.1,0.2,0.3,0.4]}]}'
    assert DetailPass.parse_detail_payload(raw2) == []


def test_map_to_full_coordinates():
    crop = CropRequest(x=0.5, y=0.5, w=0.2, h=0.2, image=Image.new("RGB", (10, 10)),
                       jpeg=b"")
    objects = [{"category": "耳机盒", "description": "", "bbox_local": [0.0, 0.0, 1.0, 1.0],
                "confidence": 0.9}]
    mapped = DetailPass.map_to_full(crop, objects)
    assert mapped[0]["bbox"] == [0.5, 0.5, 0.7, 0.7]
    assert mapped[0]["identification_status"] == "identified"


def test_crops_limited_by_max_regions(cfg):
    cfg.vision.vlm_detail_max_regions = 2
    dp = DetailPass(cfg)
    regions = [{"x": 0.1 * i, "y": 0.1, "w": 0.05, "h": 0.05} for i in range(5)]
    # 直接验证 build_crops 对传入区域的裁剪数量由调用方控制
    crops = dp.build_crops(_frame(), regions[: dp.max_regions])
    assert len(crops) == 2