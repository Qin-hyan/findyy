"""本地超分预处理（FSRCNN x2，OpenCV dnn_superres）。

只用于“上传云端前的本地增强”，不改变本地保存的原图。
如果模型/opencv-contrib 不可用，回退到 Lanczos + unsharp，并明确标记方法。
"""

from __future__ import annotations

import io
import logging
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

log = logging.getLogger(__name__)
MODEL = Path("models/FSRCNN_x2.pb")
_sr = None
_sr_failed = False
_sr_lock = threading.RLock()


def process_memory_mb() -> float | None:
    """返回当前进程工作集；无法测量时返回 None，不编造。"""
    try:
        import psutil  # type: ignore

        return round(psutil.Process().memory_info().rss / 1024**2, 1)
    except Exception:
        pass
    try:
        import ctypes
        import ctypes.wintypes as wt

        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wt.DWORD),
                ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PMC()
        counters.cb = ctypes.sizeof(PMC)
        fn = ctypes.windll.psapi.GetProcessMemoryInfo
        fn.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(PMC), ctypes.wintypes.DWORD]
        fn.restype = ctypes.wintypes.BOOL
        ok = fn(
            ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        if not ok or counters.WorkingSetSize <= 0:
            return None
        return round(counters.WorkingSetSize / 1024**2, 1)
    except Exception:
        return None


def _get_sr():
    global _sr, _sr_failed
    with _sr_lock:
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
    """返回 (jpeg_bytes, method)。旧手动云识别入口保留兼容；可能回退 Lanczos。"""
    sr = _get_sr()
    with Image.open(io.BytesIO(jpeg)) as im:
        rgb = im.convert("RGB")
        if sr is not None:
            try:
                import cv2

                bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
                with _sr_lock:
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


def enhance_if_needed(
    jpeg: bytes,
    *,
    enabled: bool = True,
    min_edge: int = 1000,
    blur_threshold: float = 100.0,
    quality_flags: list[str] | None = None,
    quality: int = 92,
    max_scale: int = 2,
) -> tuple[bytes, dict[str, Any]]:
    """按质量决定是否执行真实 FSRCNN；失败返回原图并如实记录，不拿插值冒充 AI。"""
    started = time.perf_counter()
    with Image.open(io.BytesIO(jpeg)) as im:
        rgb = im.convert("RGB")
        width, height = rgb.size
    flags = set(quality_flags or [])
    needs = (
        enabled
        and (
            max(width, height) < int(min_edge)
            or "blurry" in flags
            or "low_resolution" in flags
        )
    )
    meta: dict[str, Any] = {
        "used": False,
        "method": "none",
        "scale": 1,
        "input_width": width,
        "input_height": height,
        "output_width": width,
        "output_height": height,
        "input_bytes": len(jpeg),
        "output_bytes": len(jpeg),
        "elapsed_ms": 0,
        "memory_mb_before": process_memory_mb(),
        "memory_mb_after": None,
        "error": None,
        "reason": "not_needed",
    }
    if not enabled:
        meta["reason"] = "disabled"
        return jpeg, meta
    if not needs:
        meta["reason"] = "quality_ok"
        return jpeg, meta
    sr = _get_sr()
    if sr is None:
        meta["reason"] = "model_unavailable"
        meta["error"] = "FSRCNN 模型或 opencv-contrib 不可用"
        meta["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        return jpeg, meta
    try:
        import cv2

        bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
        with _sr_lock:
            out = sr.upsample(bgr)
        out = cv2.cvtColor(out, cv2.COLOR_BGR2RGB)
        enhanced = Image.fromarray(out)
        # 只允许配置的倍率；FSRCNN 当前固定 x2
        if int(max_scale) < 2:
            enhanced = rgb
            method = "none"
            reason = "scale_not_allowed"
        else:
            method = "FSRCNN_x2"
            reason = "quality_triggered"
        buf = io.BytesIO()
        enhanced.save(buf, format="JPEG", quality=int(quality))
        data = buf.getvalue()
        meta.update(
            {
                "used": method != "none",
                "method": method,
                "scale": 2 if method != "none" else 1,
                "output_width": enhanced.width,
                "output_height": enhanced.height,
                "output_bytes": len(data),
                "reason": reason,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "memory_mb_after": process_memory_mb(),
            }
        )
        return data, meta
    except Exception as exc:
        meta.update(
            {
                "error": f"{type(exc).__name__}: {exc}",
                "reason": "inference_failed",
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "memory_mb_after": process_memory_mb(),
            }
        )
        log.warning("超分失败，保留原处理图: %s", exc)
        return jpeg, meta
