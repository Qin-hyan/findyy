"""物品紧框（背景差值）单测。"""
from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from findy.refactor.framing import DEFAULT_CENTER_BOX, tight_box

W, H = 640, 480


def _base() -> Image.Image:
    return Image.new("RGB", (W, H), (205, 205, 205))


def test_tight_box_fits_small_object():
    ref = _base()
    frame = ref.copy()
    # 在 (200,150)-(300,250) 放一个白色方块（约占画面 3%）
    ImageDraw.Draw(frame).rectangle((200, 150, 300, 250), fill=(250, 250, 250))
    box = tight_box(ref, frame)
    assert box is not None
    x1, y1, x2, y2 = box
    # 框应贴合方块（含 6% 边距），而不是整个画面
    assert x1 < 200 / W < x2 and y1 < 150 / H < y2
    assert x2 - x1 < 0.30, f"框太宽：{box}"
    assert y2 - y1 < 0.40, f"框太高：{box}"
    assert (x2 - x1) * (y2 - y1) < 0.5 * (DEFAULT_CENTER_BOX[2] - DEFAULT_CENTER_BOX[0]) * (DEFAULT_CENTER_BOX[3] - DEFAULT_CENTER_BOX[1]) * 2


def test_tight_box_none_without_change():
    ref = _base()
    assert tight_box(ref, ref.copy()) is None, "没有变化时不应给出框（回退中心框）"


def test_tight_box_none_when_whole_frame_changes():
    ref = _base()
    frame = Image.new("RGB", (W, H), (30, 30, 30))  # 光线突变/整个人挡住
    assert tight_box(ref, frame) is None


def test_tight_box_handles_size_mismatch():
    ref = _base()
    frame = _base().resize((320, 240))
    ImageDraw.Draw(frame).rectangle((100, 75, 150, 125), fill=(250, 250, 250))
    box = tight_box(ref, frame)
    assert box is None or (0.0 <= box[0] < box[2] <= 1.0 and 0.0 <= box[1] < box[3] <= 1.0)


def test_largest_component_picks_object_not_noise():
    ref = _base()
    frame = ref.copy()
    draw = ImageDraw.Draw(frame)
    draw.rectangle((200, 150, 300, 250), fill=(250, 250, 250))   # 物品
    draw.point((590, 460), fill=(0, 0, 0))                        # 噪点
    box = tight_box(ref, frame)
    assert box is not None
    x1, y1, x2, y2 = box
    assert x1 > 0.2 and x2 < 0.6, f"应框住物品而不是噪点：{box}"