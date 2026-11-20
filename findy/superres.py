"""本地超分预处理（FSRCNN x2，OpenCV dnn_superres）。

只用于“上传云端前的本地增强”，不改变本地保存的原图。
如果模型/opencv-contrib 不可用，回退到 Lanczos + unsharp，并明确标记方法。
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

log = logging.getLogger(__name__)
MODEL = Path("models/FSRCNN_x2.pb")
_sr = None
_sr_failed = False


def _get_sr():
    global _sr, _sr_failed
    if _sr is not None or _sr_failed:
        return _sr
    try:
        import cv2

        if not hasattr(cv2, "dnn_superres"):
            raise RuntimeError("opencv-contrib dnn_superres 不可用")
        if not MODEL.exists():
            raise RuntimeError(f"超分模型不存在: {MODEL}")
        sr = cv2.dnn_superres.DnnSuperResImpl_create()
        sr.readModel(str(MODEL))
        sr.setModel("fsrcnn", 2)
        _sr = sr
        return _sr
    except Exception as exc:
        _sr_failed = True
        log.warning("FSRCNN 超分不可用，回退 Lanczos: %s", exc)
        return None


def upscale_for_cloud(jpeg: bytes, quality: int = 92) -> tuple[bytes, str]:
    """返回 (jpeg_bytes, method)。"""
    sr = _get_sr()
    with Image.open(io.BytesIO(jpeg)) as im:
        rgb = im.convert("RGB")
        if sr is not None:
            try:
                import cv2

                bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
                out = sr.upsample(bgr)
                out = cv2.cvtColor(out, cv2.COLOR_BGR2RGB)
                image = Image.fromarray(out)
                buf = io.BytesIO()
                image.save(buf, format="JPEG", quality=quality)
                return buf.getvalue(), "FSRCNN_x2"
            except Exception as exc:
                log.warning("FSRCNN 推理失败，回退 Lanczos: %s", exc)
        # fallback: 2x Lanczos + 轻锐化
        image = rgb.resize((rgb.width * 2, rgb.height * 2), Image.LANCZOS)
        image = image.filter(ImageFilter.UnsharpMask(radius=1.2, percent=90, threshold=3))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), "lanczos_unsharp"
