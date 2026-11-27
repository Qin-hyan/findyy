"""网页“立即抓拍”触发的云端 VLM 单帧识别（手动、非自动采集）。

只调用用户已在本机配置并启用的 Provider；默认优先 DeepSeek。上传的是抓拍后
已做隐私遮罩的本地图像（不是原始未遮罩帧），不上传相册/文件。失败只返回错误，
不影响本地抓拍/身份链路。
"""

from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Any

from PIL import Image

from . import vlm_ui
from .config import Config
from .db import Database
from .vlm.providers import VlmRequest

# 手动“抓拍 → 云端识别”使用的盘点提示词。
# 与通用 VLM_PROMPT 相比：强调具体名称、小物品、不要合并书堆/纸堆、最多 20 个，
# 避免“电子设备/包装盒/纸张”这类泛化标签；仍要求统一 JSON schema。
CLOUD_CAPTURE_PROMPT = """你是 Findy 的桌面物品盘点助手。只根据这张图，输出一个 JSON 对象，不要 Markdown，不要解释，不要思考过程。

目标：先把整张桌面看一遍，在内部判断桌面的主体颜色和材质；然后列出所有与桌面主体颜色/材质明显不同的、可以独立识别的物品，包括被遮挡的、只露出一角的、很小的物品；不要列桌面、墙面、置物架、灯等固定背景。

JSON 必须严格包含：
{"detections":[{"bbox":[x1,y1,x2,y2],"category":"具体物品名称","attributes":{"颜色":"","材质":"","位置":"","状态":""},"description":"只描述可见外观"}],"candidate_matches":[],"event_hypothesis":"unknown","uncertainty":"low|medium|high","evidence_level":"direct_visual|weak_inference|unknown"}

规则：
1. 先扫描四角、边缘、堆叠处、遮挡处；每个独立物品一个框，不要把一堆书/纸/盒合并。
2. category 必须具体，例如“白色87键机械键盘”“黑色游戏本”“米色头戴耳机”“蓝色抽纸包”；禁止“电子设备/包装盒/纸张/物品/容器/杂物/文具”等泛化词；看不清写“未知物品-外观描述”。
3. attributes 只写可见的颜色/材质/位置/状态，不确定写 unknown；不要猜品牌/型号/价格。
4. 尽可能列出所有符合上述条件的物品，最多 50 个；按“小物品优先、遮挡物品优先、覆盖优先”排序；description 控制在 20 字内。不要因为物品与桌面颜色接近就漏掉明显可见的物体。
5. bbox 归一化 0–1；没有物品时 detections 为空数组；candidate_matches 无候选返回 []。
6. uncertainty 按清晰度/遮挡如实填写。
7. 同一物品只列一次；同一堆纸张、同一束线缆、同一组同类杂物合并为一个对象；不同书、不同盒子、不同瓶子分别列。不要输出多个“白色纸张/白色线缆”重复框。
8. 纸张类最多一个“纸堆”对象；线缆按束列；无法区分的同类小物合并为一个“杂物堆”，不要靠重复充数。
9. 不要因为物品被遮挡、只露出局部、或尺寸很小就跳过；只要肉眼能判断它是一个独立物品，就列入。"""


def _store_path(cfg: Config) -> Path:
    return Path(cfg.data_dir) / "vlm_providers.json"


def _pick(cfg: Config) -> tuple[str, dict[str, Any]] | None:
    data = vlm_ui.load_store(_store_path(cfg))
    providers = data.get("providers") or {}
    names = ["deepseek", *vlm_ui.PROVIDER_SPECS]
    seen: set[str] = set()
    for name in names:
        if name in seen or name not in vlm_ui.PROVIDER_CLASSES:
            continue
        seen.add(name)
        entry = providers.get(name) or {}
        if entry.get("enabled") and entry.get("api_key") and entry.get("model_id"):
            return name, entry
    return None


def _jpeg(img: Image.Image, max_edge: int = 1600) -> bytes:
    img = img.convert("RGB")
    w, h = img.size
    scale = min(1.0, max_edge / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def analyze_bytes(
    jpeg: bytes,
    cfg: Config,
    *,
    capture_id: int | None = None,
    provider_override=None,
) -> dict[str, Any]:
    """把已经过隐私门/质量/超分的图像送入已配置 VLM；不读取原始文件。"""
    picked = _pick(cfg)
    if provider_override is not None:
        name, entry, provider = provider_override
    elif picked is None:
        return {
            "ok": False,
            "stage": "config",
            "error": "没有已启用的云端 VLM Provider；请到 /vlm-config 填 Key、模型 ID 并启用",
        }
    else:
        name, entry = picked
        provider_cls = vlm_ui.PROVIDER_CLASSES[name]
        provider = provider_cls(
            model_id=str(entry.get("model_id")),
            base_url=str(entry.get("base_url") or vlm_ui.PROVIDER_SPECS[name]["base_url"]),
            api_key=str(entry.get("api_key")),
            timeout_seconds=float(entry.get("timeout_seconds") or cfg.vision.vlm_timeout_seconds),
            max_retries=0,
        )
    started = time.perf_counter()
    try:
        result = provider.generate(
            VlmRequest(image_bytes=jpeg, prompt=CLOUD_CAPTURE_PROMPT)
        )
    except Exception as exc:
        return {
            "ok": False,
            "stage": "provider",
            "provider": name,
            "model_id": entry.get("model_id") if isinstance(entry, dict) else None,
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    finally:
        try:
            provider.close()
        except Exception:
            pass
    payload = result.payload if result.schema_valid else None
    detections = []
    if isinstance(payload, dict) and isinstance(payload.get("detections"), list):
        for d in payload["detections"]:
            if not isinstance(d, dict):
                continue
            bbox = d.get("bbox")
            if not (isinstance(bbox, list) and len(bbox) == 4):
                continue
            try:
                bbox_norm = [max(0.0, min(1.0, float(v))) for v in bbox]
            except (TypeError, ValueError):
                continue
            if bbox_norm[2] <= bbox_norm[0] or bbox_norm[3] <= bbox_norm[1]:
                continue
            detections.append(
                {
                    "category": str(d.get("category") or "未知物品"),
                    "bbox_norm": bbox_norm,
                    "attributes": d.get("attributes") if isinstance(d.get("attributes"), dict) else {},
                    "description": str(d.get("description") or ""),
                    "confidence": None,
                    "source": "vlm",
                }
            )
            if len(detections) >= int(cfg.vision.vlm_max_detections):
                break
    return {
        "ok": bool(result.ok and result.schema_valid),
        "stage": "response",
        "provider": name,
        "model_id": result.model_id or (entry.get("model_id") if isinstance(entry, dict) else None),
        "schema_valid": bool(result.schema_valid),
        "status_code": result.status_code,
        "latency_ms": round(result.latency_ms or 0.0, 1),
        "error": result.error,
        "validation_errors": result.validation_errors[:8],
        "detections": detections,
        "detections_count": len(detections),
        "candidate_matches": payload.get("candidate_matches") if isinstance(payload, dict) else [],
        "event_hypothesis": payload.get("event_hypothesis") if isinstance(payload, dict) else None,
        "uncertainty": payload.get("uncertainty") if isinstance(payload, dict) else None,
        "raw_text": (result.raw_text or "")[:2000],
        "usage": result.usage,
        "cost_cny": result.cost_cny,
        "capture_id": capture_id,
    }


def analyze_capture(db: Database, cfg: Config, capture_id: int) -> dict[str, Any]:
    picked = _pick(cfg)
    if picked is None:
        return {
            "ok": False,
            "stage": "config",
            "error": "没有已启用的云端 VLM Provider；请到 /vlm-config 填 Key、模型 ID 并启用",
        }
    capture = db.get_capture(int(capture_id))
    if not capture:
        return {"ok": False, "stage": "capture", "error": "抓拍记录不存在"}
    raw_path = capture.get("file_path")
    if not raw_path:
        return {"ok": False, "stage": "capture", "error": "抓拍没有图像路径"}
    path = Path(str(raw_path))
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.exists():
        return {"ok": False, "stage": "capture", "error": f"图像不存在: {path.name}"}
    try:
        with Image.open(path) as img:
            image = img.convert("RGB")
    except Exception as exc:
        return {"ok": False, "stage": "image", "error": f"读取图像失败: {exc}"}

    # 旧 capture 没有新隐私元数据：在上传前现场重新过隐私门，失败关闭。
    if capture.get("privacy_status") not in {"passed"}:
        from .privacy import PrivacyProcessor

        privacy = PrivacyProcessor(cfg).process(
            image, source_kind=str(capture.get("source_kind") or "esp32")
        )
        if not privacy.passed:
            return {
                "ok": False,
                "stage": "privacy",
                "error": privacy.error or "隐私检测失败，拒绝上传",
            }
        image = privacy.image
    if cfg.superres.enabled:
        from .superres import enhance_if_needed

        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=cfg.superres.jpeg_quality)
        enhanced, _meta = enhance_if_needed(
            buf.getvalue(),
            enabled=True,
            min_edge=cfg.superres.min_edge,
            blur_threshold=cfg.superres.blur_threshold,
            quality_flags=[],
            quality=cfg.superres.jpeg_quality,
            max_scale=cfg.superres.max_scale,
        )
        image_bytes = enhanced
    else:
        image_bytes = _jpeg(image)
    return analyze_bytes(image_bytes, cfg, capture_id=capture_id)
