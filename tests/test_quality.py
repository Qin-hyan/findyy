"""抓拍质量门控：评估函数、管线跳过不可用帧、API 展示。

全部使用合成图像 + MockDetector/HashEmbedder，不依赖真实模型。
真实 ESP32 抓拍的批量报告用 tools/image_quality_report.py 另行验证。
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from findy.db import Database
from findy.detector import MockDetector
from findy.embedder import HashEmbedder
from findy.imaging import assess_image_quality
from findy.pipeline import FindyPipeline
from findy.sources import CaptureMeta

TZ = ZoneInfo("Asia/Shanghai")
CUP_BBOX = [20.0, 100.0, 100.0, 190.0]


def jpeg_of(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def textured_image(size=(320, 240)) -> Image.Image:
    """随机噪声图：Laplacian 方差高，代表“清晰、有纹理”。"""
    rng = np.random.default_rng(7)
    arr = rng.integers(20, 230, size=(size[1], size[0], 3), dtype=np.uint8)
    return Image.fromarray(arr, mode="RGB")


def meta(iso: str = "2026-10-28T02:00:00Z") -> CaptureMeta:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return CaptureMeta(
        source="upload",
        source_ref="quality-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local=dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


# ---------------- 评估函数 ----------------


def test_quality_flags_covered_black_frame():
    black = Image.new("RGB", (800, 600), (4, 4, 5))
    q = assess_image_quality(black)
    assert q.usable is False
    assert "covered_or_black_frame" in q.flags
    assert q.brightness < 20


def test_quality_overexposed_white_but_still_usable():
    white = Image.new("RGB", (800, 600), (255, 255, 255))
    q = assess_image_quality(white)
    assert "overexposed" in q.flags
    # 纯白不是“遮挡/黑帧”，不应被跳过（过曝帧仍可能检出物体）
    assert q.usable is True


def test_quality_blur_detection_lowers_laplacian():
    sharp = textured_image()
    blurred = sharp.filter(ImageFilter.GaussianBlur(radius=8))
    q_sharp = assess_image_quality(sharp)
    q_blur = assess_image_quality(blurred)
    assert q_sharp.laplacian_var > q_blur.laplacian_var
    assert "blurry" in q_blur.flags


def test_quality_low_resolution_unusable():
    small = Image.new("RGB", (160, 120), (120, 120, 120))
    q = assess_image_quality(small)
    assert q.usable is False
    assert "low_resolution" in q.flags


# ---------------- 管线：不可用帧跳过推理、可用帧照常检测 ----------------


class CountingDetector(MockDetector):
    def __init__(self, catalog, annotations):
        super().__init__(catalog, annotations)
        self.calls = 0

    def detect(self, image):
        self.calls += 1
        return super().detect(image)


def _pipeline(config, db, catalog, regions):
    detector = CountingDetector(
        catalog, [{"class_zh": "杯子", "confidence": 0.9, "bbox_px": CUP_BBOX}]
    )
    pipe = FindyPipeline(config, db, catalog, detector, HashEmbedder(), regions)
    pipe.initialize()
    return pipe, detector


def test_pipeline_skips_detection_on_covered_frame(config, db, catalog, regions):
    pipe, detector = _pipeline(config, db, catalog, regions)
    result = pipe.observe(jpeg_of(Image.new("RGB", (800, 600), (3, 3, 3))), meta())
    assert result.ok is True
    assert result.detections == []
    assert detector.calls == 0  # 重模型推理被跳过（省算力）
    assert result.quality and result.quality["usable"] is False
    assert any("跳过检测" in w for w in result.warnings)
    capture = pipe.db.get_capture(result.capture_id)
    assert capture["status"] == "low_quality"
    assert capture["quality_json"]
    assert capture["detect_ms"] == 0


def test_pipeline_detects_on_usable_but_flagged_frame(config, db, catalog, regions):
    pipe, detector = _pipeline(config, db, catalog, regions)
    # 全白过曝帧：有质量提示，但不应跳过检测
    result = pipe.observe(jpeg_of(Image.new("RGB", (800, 600), (255, 255, 255))), meta())
    assert detector.calls == 1
    assert len(result.detections) == 1
    assert result.quality and "overexposed" in result.quality["flags"]
    assert any("抓拍质量提示" in w for w in result.warnings)
    capture = pipe.db.get_capture(result.capture_id)
    assert capture["status"] == "ok"
    assert capture["quality_json"]


# ---------------- API：抓拍详情展示质量 ----------------


def test_capture_detail_exposes_quality(api_client):
    # conftest replay 帧为 320×240 可用纹理图；抓拍后详情应包含 quality
    resp = api_client.post("/api/capture")
    assert resp.status_code == 200
    body = resp.json()
    assert body["quality"] is not None
    capture_id = body["capture_id"]
    detail = api_client.get(f"/api/captures/{capture_id}").json()
    assert detail["capture"]["quality"] is not None
    assert "usable" in detail["capture"]["quality"]
