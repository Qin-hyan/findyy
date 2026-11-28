"""本地隐私门与真实 FSRCNN 超分验收（人物样例来自公开 Ultralytics bus.jpg）。"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from findy.config import Config
from findy.privacy import PrivacyProcessor
from findy.superres import enhance_if_needed

FIXTURE = Path(__file__).parent / "fixtures" / "privacy_bus.jpg"


def _screen_image() -> Image.Image:
    image = Image.new("RGB", (640, 480), (20, 20, 20))
    draw = ImageDraw.Draw(image)
    draw.rectangle((220, 160, 460, 330), fill=(245, 245, 240))
    return image


def _config() -> Config:
    cfg = Config()
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = True
    cfg.privacy.use_yolo = False
    return cfg


def test_phone_screen_is_masked_pure_black():
    cfg = _config()
    image = _screen_image()
    result = PrivacyProcessor(cfg).process(image, source_kind="esp32")
    assert result.passed is True
    assert any(r.kind == "screen" for r in result.regions)
    # 屏幕区域中心必须是纯黑，不是模糊/透明
    assert result.image.getpixel((340, 245)) == (0, 0, 0)


def test_person_is_masked_pure_black():
    if not FIXTURE.exists():
        pytest.skip("缺少公开人物测试图")
    cfg = _config()
    cfg.privacy.detect_screens = False
    cfg.privacy.detect_people = True
    cfg.privacy.use_yolo = True
    with Image.open(FIXTURE) as im:
        image = im.convert("RGB")
    result = PrivacyProcessor(cfg).process(image, source_kind="esp32")
    assert result.passed is True
    person = next((r for r in result.regions if r.kind == "person"), None)
    assert person is not None, "HOG 行人检测未命中公开样例"
    x1, y1, x2, y2 = person.bbox_norm
    px = int((x1 + x2) * 0.5 * image.width)
    py = int((y1 + y2) * 0.5 * image.height)
    assert result.image.getpixel((px, py)) == (0, 0, 0)


def test_hog_person_fallback_is_masked_pure_black():
    if not FIXTURE.exists():
        pytest.skip("缺少公开人物测试图")
    cfg = _config()
    cfg.privacy.detect_screens = False
    cfg.privacy.detect_people = True
    cfg.privacy.use_yolo = False
    with Image.open(FIXTURE) as im:
        image = im.convert("RGB")
    result = PrivacyProcessor(cfg).process(image, source_kind="esp32")
    person = next((r for r in result.regions if r.kind == "person"), None)
    assert person is not None and person.method == "hog_people"
    x1, y1, x2, y2 = person.bbox_norm
    assert result.image.getpixel((int((x1 + x2) * 0.5 * image.width), int((y1 + y2) * 0.5 * image.height))) == (0, 0, 0)


def test_privacy_failure_is_fail_closed(monkeypatch):
    cfg = _config()
    processor = PrivacyProcessor(cfg)

    def boom(*args, **kwargs):
        raise RuntimeError("screen detector offline")

    monkeypatch.setattr(processor, "_detect_screens", boom)
    result = processor.process(_screen_image(), source_kind="esp32")
    assert result.passed is False
    assert result.status == "failed"
    assert "screen detector offline" in (result.error or "")


def test_static_mask_still_applies():
    cfg = _config()
    cfg.privacy.detect_screens = False
    cfg.capture.privacy_masks = [[0.0, 0.0, 0.2, 0.2]]
    image = Image.new("RGB", (100, 100), (200, 200, 200))
    result = PrivacyProcessor(cfg).process(image, source_kind="esp32")
    assert result.image.getpixel((5, 5)) == (0, 0, 0)


def test_fsrcnn_really_upscales_and_measures():
    image = Image.new("RGB", (320, 240), (40, 80, 120))
    draw = ImageDraw.Draw(image)
    draw.text((20, 40), "Findy SR test", fill=(250, 250, 250))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=90)
    data, meta = enhance_if_needed(
        buf.getvalue(),
        enabled=True,
        min_edge=1000,
        quality_flags=[],
        max_scale=2,
    )
    assert meta["used"] is True
    assert meta["method"] == "FSRCNN_x2"
    assert meta["error"] is None
    with Image.open(io.BytesIO(data)) as out:
        assert out.width == 640
        assert out.height == 480
        assert out.size == (meta["output_width"], meta["output_height"])
    assert meta["elapsed_ms"] >= 0


def test_superres_skips_good_quality():
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (100, 100, 100)).save(buf, format="JPEG")
    data, meta = enhance_if_needed(
        buf.getvalue(), enabled=False, min_edge=1000
    )
    assert data == buf.getvalue()
    assert meta["used"] is False
    assert meta["reason"] == "disabled"


def test_fsrcnn_concurrent_calls_do_not_corrupt_opencv_state():
    """OpenCV dnn_superres 实例不是线程安全的；并发入口必须被串行化。"""
    from concurrent.futures import ThreadPoolExecutor

    image = Image.new("RGB", (160, 120), (40, 80, 120))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=90)
    payload = buf.getvalue()

    def run_one(_):
        data, meta = enhance_if_needed(
            payload, enabled=True, min_edge=1000, quality_flags=[], max_scale=2
        )
        assert meta["error"] is None
        assert meta["used"] is True
        with Image.open(io.BytesIO(data)) as out:
            assert out.size == (320, 240)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run_one, range(4)))
