"""网页“立即抓拍”触发的云端 VLM 单帧识别（手动、非自动采集）。

只调用用户已在本机配置并启用的 Provider；默认优先 DeepSeek。上传的是抓拍后
已做隐私遮罩的本地图像（不是原始未遮罩帧），不上传相册/文件。失败只返回错误，
不影响本地抓拍/身份链路。
"""

from __future__ import annotations

import io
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


def analyze_capture(db: Database, cfg: Config, capture_id: int) -> dict[str, Any]:
    picked = _pick(cfg)
    if picked is None:
        return {
            "ok": False,
            "stage": "config",
            "error": "没有已启用的云端 VLM Provider；请到 /vlm-config 填 Key、模型 ID 并启用",
        }
    name, entry = picked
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
            image_bytes = _jpeg(img)
    except Exception as exc:
        return {"ok": False, "stage": "image", "error": f"读取图像失败: {exc}"}

    provider_cls = vlm_ui.PROVIDER_CLASSES[name]
    provider = provider_cls(
        model_id=str(entry.get("model_id")),
        base_url=str(entry.get("base_url") or vlm_ui.PROVIDER_SPECS[name]["base_url"]),
        api_key=str(entry.get("api_key")),
        timeout_seconds=float(entry.get("timeout_seconds") or 90),
        max_retries=0,
    )
    try:
        result = provider.generate(VlmRequest(image_bytes=image_bytes, prompt=CLOUD_CAPTURE_PROMPT))
    finally:
        provider.close()
    payload = result.payload if result.schema_valid else None
    detections = []
    if isinstance(payload, dict) and isinstance(payload.get("detections"), list):
        for d in payload["detections"]:
            if not isinstance(d, dict):
                continue
            detections.append(
                {
                    "category": d.get("category"),
                    "bbox_norm": d.get("bbox"),
                    "attributes": d.get("attributes"),
                    "description": d.get("description"),
                }
            )
    return {
        "ok": bool(result.ok and result.schema_valid),
        "stage": "response",
        "provider": name,
        "model_id": result.model_id or entry.get("model_id"),
        "schema_valid": bool(result.schema_valid),
        "status_code": result.status_code,
        "latency_ms": round(result.latency_ms or 0.0, 1),
        "error": result.error,
        "validation_errors": result.validation_errors[:8],
        "detections": detections,
        "detections_count": len(detections),
        "raw_text": (result.raw_text or "")[:2000],
        "usage": result.usage,
        "cost_cny": result.cost_cny,
    }
