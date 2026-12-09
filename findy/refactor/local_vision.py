"""离线识别兜底：没网也能继续"记住"物品（不可用时自动跳过）。

为什么需要
----------
现在的语义识别走云端 VLM（DeepSeek）。用户要求"没网也在 Pi 上跑、持续记忆"：
断网时如果什么都不做，就只剩抓拍图片、没有物品记录。

做法
----
用 Pi 上已有的 MobileNetV2 ONNX（13MB，CPU 约 120ms）做**粗粒度分类**：
* 输入：变化区域裁剪图（有变化检测时）或整帧；
* 输出：ImageNet 类别 → 中文名（只映射常见桌面物品，其余标记为"物品(<英文>)"）；
* 只是兜底：置信度低就不产出观察，宁可少记也不乱记；
* 云端恢复后由 retry 服务重新识别并覆盖，名字会更准。

边界：不训练、不联网、不依赖 DINOv2/OWLv2；模型/标签缺失时 `available()` 为 False。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

INPUT_SIZE = 224
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

# ImageNet 类别（英文小写、去下划线后的写法）→ 中文名。只覆盖桌面常见物品。
LABEL_ZH: dict[str, str] = {
    "computer keyboard": "键盘",
    "keyboard": "键盘",
    "mouse": "鼠标",
    "laptop": "笔记本电脑",
    "notebook": "笔记本",
    "notebook computer": "笔记本电脑",
    "desktop computer": "台式电脑",
    "monitor": "显示器",
    "screen": "屏幕",
    "cellular telephone": "手机",
    "cellphone": "手机",
    "telephone": "电话",
    "remote control": "遥控器",
    "coffee mug": "马克杯",
    "cup": "杯子",
    "water bottle": "水瓶",
    "beer bottle": "瓶子",
    "wine bottle": "酒瓶",
    "bottle": "瓶子",
    "pop bottle": "瓶装饮料",
    "book jacket": "书",
    "comic book": "书",
    "binder": "文件夹",
    "pencil case": "文具盒",
    "pencil box": "文具盒",
    "ballpoint": "圆珠笔",
    "pen": "笔",
    "fountain pen": "钢笔",
    "quill": "羽毛笔",
    "ruler": "尺子",
    "scissors": "剪刀",
    "tape player": "录音机",
    "digital clock": "电子钟",
    "analog clock": "时钟",
    "wall clock": "时钟",
    "lamp": "台灯",
    "table lamp": "台灯",
    "candle": "蜡烛",
    "vase": "花瓶",
    "pot": "花盆",
    "flowerpot": "花盆",
    "wallet": "钱包",
    "purse": "钱包",
    "keys": "钥匙",
    "keychain": "钥匙扣",
    "sunglasses": "墨镜",
    "sunglass": "墨镜",
    "hat": "帽子",
    "cap": "帽子",
    "backpack": "背包",
    "handbag": "手提包",
    "plastic bag": "塑料袋",
    "paper towel": "纸巾",
    "toilet tissue": "纸巾",
    "tissue": "纸巾",
    "menu": "纸张",
    "envelope": "信封",
    "bottlecap": "瓶盖",
    "pill bottle": "药瓶",
    "medicine chest": "药盒",
    "bandage": "创可贴",
    "syringe": "注射器",
    "stethoscope": "听诊器",
    "toothbrush": "牙刷",
    "toothpaste": "牙膏",
    "hair spray": "喷雾瓶",
    "lotion": "瓶装用品",
    "perfume": "香水",
    "soap dispenser": "洗手液",
    "teddy": "毛绒玩具",
    "teddy bear": "毛绒玩具",
    "stuffed animal": "毛绒玩具",
    "toy poodle": "毛绒玩具",
    "piggy bank": "存钱罐",
    "rubber eraser": "橡皮",
    "eraser": "橡皮",
    "sharpener": "卷笔刀",
    "clipboard": "写字板",
    "carton": "纸盒",
    "box": "盒子",
    "packet": "包装袋",
    "plastic bag": "塑料袋",
    "crate": "箱子",
    "basket": "篮子",
    "hamper": "篮子",
    "headphone": "耳机",
    "earphone": "耳机",
    "microphone": "麦克风",
    "loudspeaker": "音箱",
    "speaker": "音箱",
    "camera": "相机",
    "projector": "投影仪",
    "printer": "打印机",
    "photocopier": "复印机",
    "modem": "路由器",
    "router": "路由器",
    "hard disc": "硬盘",
    "hard disk": "硬盘",
    "usb": "U 盘",
    "memory stick": "存储卡",
    "power strip": "插线板",
    "electric fan": "风扇",
    "fan": "风扇",
    "hair dryer": "吹风机",
    "iron": "熨斗",
    "kettle": "水壶",
    "teapot": "茶壶",
    "frying pan": "平底锅",
    "wok": "锅",
    "plate": "盘子",
    "bowl": "碗",
    "chopsticks": "筷子",
    "spoon": "勺子",
    "fork": "叉子",
    "knife": "刀",
    "can opener": "开罐器",
    "corkscrew": "开瓶器",
    "bottle opener": "开瓶器",
    "scale": "秤",
    "ruler": "尺子",
    "calculator": "计算器",
    "abacus": "算盘",
    "globe": "地球仪",
    "dictionary": "字典",
    "book": "书",
    "magazine": "杂志",
    "newspaper": "报纸",
    "postcard": "明信片",
    "notepad": "记事本",
    "paper": "纸张",
    "stationery": "文具",
}

JUNK_LABELS = {"", "桌面", "背景", "未知物品"}


class LocalVision:
    """离线粗粒度识别（MobileNetV2）。"""

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self._session = None
        self._labels: list[str] | None = None
        self._error: str | None = None

    # ------------------------------------------------------------------
    @property
    def model_path(self) -> Path:
        raw = getattr(getattr(self.cfg, "vision", None), "local_model_path", "models/mobilenet_v2.onnx")
        path = Path(str(raw))
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        return path

    @property
    def labels_path(self) -> Path:
        raw = getattr(getattr(self.cfg, "vision", None), "local_labels_path",
                      "models/mobilenet_v2_labels.json")
        path = Path(str(raw))
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        return path

    def available(self) -> tuple[bool, str]:
        if self._error:
            return False, self._error
        try:
            import onnxruntime  # noqa: F401
        except Exception:
            return False, "未安装 onnxruntime"
        if not self.model_path.is_file():
            return False, f"模型不存在：{self.model_path}"
        if not self.labels_path.is_file():
            return False, f"标签不存在：{self.labels_path}"
        return True, "ready"

    # ------------------------------------------------------------------
    def _load(self):
        if self._session is not None:
            return self._session
        ok, reason = self.available()
        if not ok:
            raise RuntimeError(reason)
        import onnxruntime as ort

        session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
        self._session = session
        self._input_name = session.get_inputs()[0].name
        self._output_name = session.get_outputs()[0].name
        raw = json.loads(self.labels_path.read_text(encoding="utf-8-sig"))
        id2label = raw.get("id2label") or {}
        self._labels = [str(id2label.get(str(i), "")) for i in range(len(id2label))]
        return session

    def classify(self, image: Image.Image, *, top_k: int = 3) -> list[tuple[str, float]]:
        """返回 [(英文类别, 概率)]，按概率降序。"""
        try:
            session = self._load()
            img = image.convert("RGB").resize((INPUT_SIZE, INPUT_SIZE), _resample())
            arr = np.asarray(img, dtype=np.float32) / 255.0
            arr = (arr - MEAN) / STD
            arr = np.transpose(arr, (2, 0, 1))[None, ...].astype(np.float32)
            logits = session.run([self._output_name], {self._input_name: arr})[0].reshape(-1)
            logits = logits - logits.max()
            probs = np.exp(logits) / np.exp(logits).sum()
            order = np.argsort(-probs)[: max(1, top_k)]
            out: list[tuple[str, float]] = []
            for idx in order:
                label = self._labels[int(idx)] if self._labels and int(idx) < len(self._labels) else ""
                label = _normalize_label(label)
                if label:
                    out.append((label, float(probs[int(idx)])))
            return out
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            log.warning("离线识别失败：%s", exc)
            return []

    # ------------------------------------------------------------------
    def analyze(
        self,
        image: Image.Image,
        *,
        regions: list[dict[str, float]] | None = None,
        min_confidence: float = 0.25,
        max_regions: int = 3,
    ) -> dict[str, Any]:
        """产出与云端相同形状的 vision dict（detections 列表）。"""
        from .detail_pass import DetailPass

        cfg = self.cfg
        detections: list[dict[str, Any]] = []
        regions = (regions or [])[:max_regions]
        if regions:
            helper = DetailPass(cfg)
            for crop in helper.build_crops(image, regions):
                labels = self.classify(crop.image, top_k=1)
                if not labels:
                    continue
                label, prob = labels[0]
                if prob < min_confidence or label in JUNK_LABELS:
                    continue
                detections.append(
                    _detection(label, prob, [crop.x, crop.y, crop.x + crop.w, crop.y + crop.h])
                )
        else:
            labels = self.classify(image, top_k=1)
            if labels:
                label, prob = labels[0]
                if prob >= min_confidence and label not in JUNK_LABELS:
                    detections.append(_detection(label, prob, [0.20, 0.15, 0.80, 0.85]))
        return {
            "ok": True,
            "provider": "local-mobilenet",
            "model_id": self.model_path.name,
            "prompt_version": "local-v1",
            "detections": detections,
            "background": {},
            "latency_ms": None,
            "schema_valid": True,
            "uncertainty": "high",
            "evidence_level": "direct_visual",
            "error": None,
        }


def _detection(category: str, confidence: float, bbox: list[float]) -> dict[str, Any]:
    return {
        "category": category,
        "description": f"离线识别：{category}",
        "bbox": [round(float(v), 6) for v in bbox],
        "confidence": round(float(confidence), 4),
        "identification_status": "identified" if confidence >= 0.5 else "uncertain",
        "appearance_features": {"source": "local_mobilenet"},
    }


def _normalize_label(label: str) -> str:
    """把 ImageNet 标签（可能带逗号/下划线）转成中文或可读英文。"""
    clean = (label or "").split(",")[0].strip().lower().replace("_", " ")
    if not clean:
        return ""
    return LABEL_ZH.get(clean, f"物品({clean})")


def _resample():
    from PIL import Image

    return getattr(Image, "Resampling", Image).BILINEAR