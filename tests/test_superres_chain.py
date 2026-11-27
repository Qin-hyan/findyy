"""超分链路：真实 FSRCNN 输出必须进入识别输入，原图仍保留。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

import findy.vlm_capture as vlm_capture


def test_manual_capture_sends_enhanced_image_to_vlm_and_keeps_original(api_client, monkeypatch):
    pipe = api_client.app.state.pipeline
    pipe.cfg.superres.enabled = True
    pipe.cfg.superres.min_edge = 1000
    pipe.cfg.superres.max_scale = 2
    pipe.cfg.quality.enabled = False
    seen: dict = {}

    def fake_analyze(jpeg: bytes, cfg, *, capture_id=None, provider_override=None):
        with Image.open(__import__("io").BytesIO(jpeg)) as im:
            seen["size"] = im.size
        return {
            "ok": True,
            "provider": "fake",
            "model_id": "fake-vlm",
            "latency_ms": 1.0,
            "detections": [
                {
                    "category": "杯子",
                    "bbox_norm": [0.05, 0.4, 0.32, 0.8],
                    "attributes": {"颜色": "红色"},
                    "description": "红色杯子",
                }
            ],
            "uncertainty": "low",
        }

    monkeypatch.setattr(vlm_capture, "analyze_bytes", fake_analyze)
    response = api_client.post("/api/capture/vlm")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["superres"]["used"] is True
    assert body["superres"]["method"] == "FSRCNN_x2"
    assert body["superres"]["scale"] == 2
    assert body["superres"]["input_width"] == 320
    assert body["superres"]["input_height"] == 240
    assert body["superres"]["output_width"] == 640
    assert body["superres"]["output_height"] == 480
    assert seen["size"] == (640, 480)

    row = api_client.app.state.db.get_capture(int(body["capture_id"]))
    original = Path(row["file_path"])
    assert original.exists()
    with Image.open(original) as im:
        assert im.size == (320, 240), "原图必须保留，不能被超分覆盖"
    enhanced = Path(row["enhanced_path"])
    assert enhanced.exists()
    with Image.open(enhanced) as im:
        assert im.size == (640, 480)
