"""轻量外观嵌入（视觉指纹）。

为什么需要
----------
现有身份判定只看"名字/颜色/分区/位置/时间"，没有"长什么样"的概念：
同一物品翻面后如果模型改了名字，就会被当成新物品。用户要求能认出"翻面还是同一件"。

选型
----
* 模型：MobileNetV2（ONNX，约 13MB），在 Pi 5 上用 onnxruntime CPU 跑；
* **不使用 DINOv2 / OWLv2**（项目明确不恢复那两个旧依赖）；
* 若模型只暴露 logits（1001 维），就用 logits 做相似度；若能取到倒数第二层
  （1280 维特征），优先用特征。两条路径都做 L2 归一化后算余弦。

边界
----
* 只负责"出一段向量"，不写库、不做归属判断；
* 模型文件缺失/onnxruntime 缺失时 `available()` 返回 False，调用方退化为原逻辑；
* 单张 224×224 前向在 Pi 5 上约 20–40ms，只在"需要比较身份"时调用，不逐帧跑。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

INPUT_SIZE = 224
# ImageNet 归一化参数（MobileNet 系列都用这一套）
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@dataclass
class EmbeddingResult:
    vector: list[float]
    dim: int
    model_id: str


class AppearanceEmbedder:
    """把一张裁剪图变成归一化向量（余弦相似度可直接用）。"""

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self._session = None
        self._input_name: str | None = None
        self._output_name: str | None = None
        self._error: str | None = None

    # ------------------------------------------------------------------
    @property
    def model_path(self) -> Path:
        emb = getattr(self.cfg, "embedding", None)
        raw = getattr(emb, "model_path", "models/mobilenet_v2.onnx") if emb else "models/mobilenet_v2.onnx"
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
        return True, "ready"

    def _load(self):
        if self._session is not None:
            return self._session
        ok, reason = self.available()
        if not ok:
            raise RuntimeError(reason)
        import onnxruntime as ort

        session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
        inputs = session.get_inputs()
        outputs = session.get_outputs()
        if not inputs or not outputs:
            raise RuntimeError("ONNX 模型没有输入/输出")
        self._session = session
        self._input_name = inputs[0].name
        # 优先用维数最大的输出（通常是特征层），否则第一个
        best = max(outputs, key=lambda o: (len(o.shape) == 2 and (o.shape[1] or 0)) or 0)
        self._output_name = best.name
        return session

    # ------------------------------------------------------------------
    @staticmethod
    def preprocess(image) -> np.ndarray:
        """PIL.Image -> [1,3,224,224] float32。"""
        img = image.convert("RGB").resize((INPUT_SIZE, INPUT_SIZE), _resample())
        arr = np.asarray(img, dtype=np.float32) / 255.0
        arr = (arr - MEAN) / STD
        arr = np.transpose(arr, (2, 0, 1))
        return np.expand_dims(arr, 0).astype(np.float32)

    def embed(self, image) -> EmbeddingResult | None:
        """返回归一化向量；不可用或失败时返回 None（调用方退化为原逻辑）。"""
        try:
            session = self._load()
            tensor = self.preprocess(image)
            outputs = session.run([self._output_name], {self._input_name: tensor})
            vector = np.asarray(outputs[0], dtype=np.float32).reshape(-1)
            norm = float(np.linalg.norm(vector))
            if not np.isfinite(norm) or norm <= 1e-8:
                return None
            vector = vector / norm
            return EmbeddingResult(
                vector=[round(float(v), 6) for v in vector.tolist()],
                dim=int(vector.size),
                model_id=self.model_path.name,
            )
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            log.warning("外观嵌入失败：%s", exc)
            return None


def _resample():
    from PIL import Image

    return getattr(Image, "Resampling", Image).BILINEAR


def cosine(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    """两个已归一化向量的余弦相似度（维度不一致或空则返回 0）。"""
    va = np.asarray(a, dtype=np.float32).reshape(-1)
    vb = np.asarray(b, dtype=np.float32).reshape(-1)
    if va.size == 0 or va.size != vb.size:
        return 0.0
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom <= 1e-8:
        return 0.0
    return float(np.dot(va, vb) / denom)