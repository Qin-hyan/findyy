"""Findy 本地变化检测引擎（R2 核心，纯 CPU）。

设计原则
--------
1. **漏检优先级高于 API 成本**：宁可多报，但必须有事件确认/合并/去重/冷却，
   避免一次变化被重复上传；
2. **小区域保护**：全局相似度高不能否决候选——只要某个分块异常，就进入候选；
3. **决策不用单一分数**：硬门控（G0 静默 / G1 候选 / G2 光照）优先于加权分；
4. **只做变化判定**：识别、身份、记忆都不在这里（那是 v8 业务链）；
5. **可标定**：所有阈值集中在 :class:`ChangeDetectionConfig`，不写死。

计算流程
--------
frame → 下采样灰度 → 分块统计(z-score) + 全局/局部 SSIM + pHash
      → 相机抖动补偿（相位相关）
      → 光照判别（全局增益模型 + 梯度方向一致性）
      → 区域提取（自适应阈值 → 形态学 → 轮廓 → 合并）
      → 综合评分 → 事件状态机（suspected → confirming → confirmed）
      → 去重键（区域量化 + 类型 + 参考帧 pHash）

**未验证声明**：本模块的阈值是设计初值，尚未用真实复杂桌面数据标定。
`docs/testing/ground_truth_dataset_protocol.md` 里的数据集仍为
`BLOCKED / AWAITING USER DATA`；在完成标定前不得据此宣称准确率。
"""

from __future__ import annotations

import hashlib
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

try:  # OpenCV 是硬依赖（Pi 上已装 opencv-contrib-python-headless）
    import cv2
except Exception as exc:  # pragma: no cover - 环境问题
    raise RuntimeError(f"变化检测需要 OpenCV：{exc}") from exc


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
@dataclass
class ChangeDetectionConfig:
    """所有可调参数。默认值是设计初值，**必须用真实数据标定后才能定稿**。"""

    analysis_width: int = 480
    analysis_height: int = 270
    tile_cols: int = 16
    tile_rows: int = 9

    # 分块异常判定：z 分数阈值 + 灰度绝对下限（防低噪声区域过度敏感）
    tile_z_threshold: float = 6.0
    tile_abs_floor: float = 3.0
    tile_history: int = 30          # 每块保留的稳定帧样本数
    # MAD 下限与 z 上限：暗场景下 MAD 可能≈0，会把 3 个灰度噪声放大成 z=5e6
    # （Pi 实测），必须给 scale 一个噪声地板并截断 z
    min_mad: float = 1.0
    z_cap: float = 50.0

    # 静默门（全图无变化）
    ssim_silence: float = 0.97
    phash_silence: float = 0.03     # 汉明距离 / 64

    # 亮度下限：低于该值视为黑帧/遮挡（Pi 实测夜间全黑画面会在平坦区域
    # 产生极大 z 分数，必须先排除，否则整晚都在误报）
    min_brightness: float = 8.0

    # 候选门（局部变化）
    ssim_local_candidate: float = 0.90
    min_area_ratio: float = 0.0002  # 相对分析图面积；1280x720 → ≈138px
    # 绝对证据：分块统计"冷启动"（参考帧刚重置、样本<3）时 z 分数不可用，
    # 用峰值差分 + 变化像素占比兜底，避免重置后第一段时间漏检
    absolute_peak_diff: float = 40.0
    max_regions: int = 8

    # 抖动补偿
    camera_shift_max_px: float = 8.0   # 超过该位移判为相机移动
    # 相位相关峰下限：低于该值说明画面缺乏可对齐特征（平坦/低光），
    # 此时位移估计不可信，必须忽略（否则每帧被误判为 camera_moved、检测器失明）
    min_phase_response: float = 0.05

    # 光照判别
    illumination_explained_ratio: float = 0.80
    illumination_min_coverage: float = 0.60

    # 持续性（旧事件状态机用；新流程改用"稳定后比对"）
    persist_hits: int = 2
    persist_span_s: float = 1.5
    # 稳定后比对（settle-compare）：
    #   变化期间只累积"挂起事件"；等画面稳定 settle_s 秒后，再把稳定帧与
    #   "变化前的参考帧"对比。仍然不同 → 真实变化；恢复原样 → 瞬态
    #   （手经过/灯光闪烁），直接丢弃。这是区分"手在动"与"东西被挪走"的关键。
    settle_s: float = 2.0
    min_pending_s: float = 0.4
    max_pending_s: float = 30.0
    # "静帧"判据：相邻两帧的平均绝对差与变化像素占比都足够小才算画面稳定。
    # 有了它就不必依赖"检测器说没变化"——物品真的被挪走后检测器仍会一直报
    # 变化（参考帧还是旧的），但画面本身是静止的，此时才能进入 settle-compare。
    quiet_mean_abs_diff: float = 2.0
    quiet_changed_ratio: float = 0.002

    # 合并/去重
    merge_region_iou: float = 0.2
    merge_center_distance: float = 0.08
    merge_window_s: float = 8.0
    cooldown_s: float = 30.0
    cooldown_strong_factor: float = 1.5

    # 动态区域（线缆/键盘/手）
    dynamic_duty_threshold: float = 0.30
    dynamic_z_multiplier: float = 3.0

    # 交互设备排除区（归一化 [x, y, w, h] 列表）。
    # 鼠标/键盘常驻画面且频繁移动，会被判成"物品变化"。允许把这类区域排除在
    # 变化判定之外（对应 R0 设计里的"交互设备过滤接口"）。
    # 代价：被排除区域里真实发生的变化也不会被检出——范围要小、按需启用。
    exclude_regions: tuple = ()

    # 细长结构（线缆/笔）降权：只有"又细又小"的区域时不判为物品变化。
    thin_aspect_ratio: float = 5.0
    thin_max_area_ratio: float = 0.001
    ignore_thin_only: bool = True

    # 瞬态主导抑制（手/手臂经过）：
    #   手经过时"画面动得很大、稳定后只留很小残留"，真实物品变化是"动多少留多少"。
    #   实测 16 段真实变化 比值 0.4–5.9；3 段手/灯误报 6.7 / 8.4 / 100.2。
    transient_dominance_ratio: float = 13.0
    transient_dominant_max_persistent: float = 0.012
    suppress_transient_dominant: bool = True

    # 边缘侵入抑制：贴边小区域常是手。默认关闭（会误杀贴边的真实变化）。
    edge_margin_ratio: float = 0.0
    edge_max_area_ratio: float = 0.005

    # 评分权重（内部一致性，和为 1）
    w_region_strength: float = 0.35
    w_area: float = 0.25
    w_persistence: float = 0.20
    w_global_change: float = 0.10
    w_structure: float = 0.10

    # 参考帧
    reference_refresh_s: float = 1800.0
    # 持续告警上限：变化持续超过该秒数仍未出事件（或调用方忘了提交参考帧）时，
    # 自动把当前帧接受为新基准，避免"一旦误报就永久误报"。
    auto_rebaseline_s: float = 20.0

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------
def _now() -> float:
    return time.time()


@dataclass
class ChangeRegion:
    x: float          # 归一化左上角
    y: float
    w: float
    h: float
    area_ratio: float
    z: float = 0.0
    kind: str = "unknown"   # object_change | disappeared | revealed | illumination | cable

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": round(self.x, 4), "y": round(self.y, 4),
            "w": round(self.w, 4), "h": round(self.h, 4),
            "area_ratio": round(self.area_ratio, 6),
            "z": round(self.z, 2), "kind": self.kind,
        }


@dataclass
class ChangeAssessment:
    """单帧分析结果（不含事件状态）。"""

    has_change: bool
    score: float
    regions: list[ChangeRegion] = field(default_factory=list)
    ssim_global: float = 1.0
    phash_distance: float = 0.0
    trigger_reason: str = ""
    illumination_explained: bool = False
    camera_shift: tuple[float, float] = (0.0, 0.0)
    camera_moved: bool = False
    tile_max_z: float = 0.0
    ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_change": self.has_change,
            "score": round(self.score, 4),
            "regions": [r.to_dict() for r in self.regions],
            "ssim_global": round(self.ssim_global, 5),
            "phash_distance": round(self.phash_distance, 5),
            "trigger_reason": self.trigger_reason,
            "illumination_explained": self.illumination_explained,
            "camera_shift": [round(v, 3) for v in self.camera_shift],
            "camera_moved": self.camera_moved,
            "tile_max_z": round(self.tile_max_z, 3),
        }


@dataclass
class ChangeEvent:
    """确认后的事件（供 change_events 表与上传调度使用）。"""

    event_uid: str
    event_type: str
    started_at: float
    confirmed_at: float
    regions: list[ChangeRegion]
    confidence: float
    trigger_reason: str
    dedupe_key: str
    scores: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_uid": self.event_uid,
            "event_type": self.event_type,
            "started_at": round(self.started_at, 3),
            "confirmed_at": round(self.confirmed_at, 3),
            "regions": [r.to_dict() for r in self.regions],
            "confidence": round(self.confidence, 4),
            "trigger_reason": self.trigger_reason,
            "dedupe_key": self.dedupe_key,
            "scores": {k: round(v, 4) for k, v in self.scores.items()},
        }


# ---------------------------------------------------------------------------
# 特征
# ---------------------------------------------------------------------------
def to_analysis_gray(frame_bgr: np.ndarray, cfg: ChangeDetectionConfig) -> np.ndarray:
    """BGR → 分析用小灰度图（INTER_AREA，保留局部对比）。"""
    small = cv2.resize(frame_bgr, (cfg.analysis_width, cfg.analysis_height),
                       interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


def phash64(gray: np.ndarray, size: int = 8) -> int:
    """DCT 感知哈希（64bit）。用于快速判断"还是不是同一个场景"。"""
    # 先归一到 32x32，再做 DCT，取左上 size×size 低频
    img = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(img)
    low = dct[:size, :size].flatten()
    med = float(np.median(low[1:]))  # 忽略直流分量
    bits = 0
    for v in low:
        bits = (bits << 1) | (1 if v > med else 0)
    return bits


def hamming64(a: int, b: int) -> int:
    return int(bin(a ^ b).count("1"))


def _ssim_global(a: np.ndarray, b: np.ndarray) -> float:
    """全局 SSIM；优先用 opencv-contrib，缺失时退化为结构代理指标。"""
    if hasattr(cv2, "quality") and hasattr(cv2.quality, "QualitySSIM_create"):
        try:
            return float(cv2.quality.QualitySSIM_create(a).compute(b))
        except Exception:  # pragma: no cover - 尺寸/类型异常
            pass
    af = a.astype(np.float32)
    bf = b.astype(np.float32)
    diff = float(np.mean(np.abs(af - bf))) / 255.0
    return max(0.0, 1.0 - diff * 2.0)


def _phase_shift(prev: np.ndarray, cur: np.ndarray) -> tuple[float, float, float]:
    """相位相关估计全局平移，返回 ``(dx, dy, response)``。

    ``response`` 是相关峰的值（0–1）。平坦/低纹理画面上相位相关没有可靠峰值，
    必须用 response 判断结果是否可信——否则会把噪声当成"相机移动了几十像素"，
    导致每帧被判 camera_moved、检测器彻底失明（合成平坦图实测）。
    """
    try:
        (dx, dy), response = cv2.phaseCorrelate(prev.astype(np.float32), cur.astype(np.float32))
    except Exception:  # pragma: no cover
        return 0.0, 0.0, 0.0
    if not (math.isfinite(dx) and math.isfinite(dy) and math.isfinite(float(response))):
        return 0.0, 0.0, 0.0
    return float(dx), float(dy), float(response)


def _gradient_orientation(gray: np.ndarray) -> np.ndarray:
    """梯度方向直方图（用于区分"光照"与"结构变化"）。"""
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    ang = (np.arctan2(gy, gx) + np.pi)  # 0..2π
    bins = 12
    idx = np.clip((ang / (2 * np.pi) * bins).astype(np.int32), 0, bins - 1)
    hist = np.bincount(idx.ravel(), weights=mag.ravel(), minlength=bins)
    total = float(hist.sum()) or 1.0
    return hist / total


# ---------------------------------------------------------------------------
# 分块自适应阈值
# ---------------------------------------------------------------------------
class TileStats:
    """每块的稳定期统计（median/MAD），并统计"动态占空比"。

    实现为向量化：样本存成 (history, tiles) 的二维数组，避免 144 块 × Python
    循环。Pi 实测该优化把 ``analyze()`` 的中位耗时从 ~25ms 降到 ~10ms 量级。
    """

    def __init__(self, rows: int, cols: int, history: int = 30,
                 min_mad: float = 1.0, z_cap: float = 50.0) -> None:
        self.rows = rows
        self.cols = cols
        self.history = max(5, int(history))
        self.min_mad = float(min_mad)
        self.z_cap = float(z_cap)
        self._stack: deque[np.ndarray] = deque(maxlen=self.history)
        self._hits = np.zeros((rows, cols), dtype=np.float64)
        self._frames = 0

    def update(self, tile_means: np.ndarray) -> None:
        self._stack.append(np.asarray(tile_means, dtype=np.float64).ravel())
        self._frames += 1

    def zscores(self, tile_means: np.ndarray, abs_floor: float = 0.0) -> np.ndarray:
        """逐块 z 分数（向量化）。

        ``abs_floor``：均值变化低于该灰度值时直接置 0。没有它，几乎全黑的
        平坦区域（MAD≈0）会把 1–2 个灰度的噪声放大成 z=50，实测在 Pi 上
        会产生误报。
        """
        n = len(self._stack)
        if n < 3:
            return np.zeros((self.rows, self.cols), dtype=np.float64)
        mat = np.stack(self._stack, axis=0)             # (n, tiles)
        med = np.median(mat, axis=0)
        delta = np.abs(np.asarray(tile_means, dtype=np.float64).ravel() - med)
        mad = np.median(np.abs(mat - med), axis=0)
        scale = np.maximum(1.4826 * mad, self.min_mad)
        z = np.where(delta >= abs_floor, delta / scale, 0.0)
        z = np.clip(z, 0.0, self.z_cap)
        return z.reshape(self.rows, self.cols)

    def record_activity(self, z: np.ndarray, threshold: float) -> None:
        self._hits += (z >= threshold).astype(np.float64)

    def duty_cycle(self) -> np.ndarray:
        if self._frames <= 0:
            return np.zeros((self.rows, self.cols))
        return self._hits / float(self._frames)


def tile_means(gray: np.ndarray, rows: int, cols: int) -> np.ndarray:
    """按 rows×cols 分块求灰度均值。

    用 ``cv2.resize(..., INTER_AREA)`` 直接得到区域平均值，比逐块 numpy 切片
    快一个数量级（Pi 上 16×9 分块约 0.05ms）。
    """
    small = cv2.resize(gray, (cols, rows), interpolation=cv2.INTER_AREA)
    return small.astype(np.float32)


# ---------------------------------------------------------------------------
# 参考帧与背景模型
# ---------------------------------------------------------------------------
class ReferenceFrameManager:
    """持有"上一次稳定场景"，并提供背景中位数。"""

    def __init__(self, cfg: ChangeDetectionConfig) -> None:
        self.cfg = cfg
        self.reference: np.ndarray | None = None
        self.reference_ts: float = 0.0
        self.updated_reason: str = "init"
        self._background: deque[np.ndarray] = deque(maxlen=20)

    def needs_refresh(self, ts: float) -> bool:
        return (
            self.reference is None
            or (ts - self.reference_ts) >= self.cfg.reference_refresh_s
        )

    def update(self, gray: np.ndarray, ts: float, reason: str) -> None:
        self.reference = gray.copy()
        self.reference_ts = ts
        self.updated_reason = reason

    def push_background(self, gray: np.ndarray) -> None:
        self._background.append(gray.copy())

    def background(self) -> np.ndarray | None:
        if len(self._background) < 3:
            return None
        stack = np.stack(list(self._background), axis=0)
        return np.median(stack, axis=0).astype(np.uint8)

    def phash(self) -> int | None:
        if self.reference is None:
            return None
        return phash64(self.reference)


# ---------------------------------------------------------------------------
# 区域提取
# ---------------------------------------------------------------------------
def _merge_boxes(
    boxes: Sequence[tuple[int, int, int, int]], margin: int
) -> list[tuple[int, int, int, int]]:
    merged: list[list[int]] = []
    for box in sorted(boxes, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
        for target in merged:
            if not (
                box[2] + margin < target[0] or box[0] - margin > target[2]
                or box[3] + margin < target[1] or box[1] - margin > target[3]
            ):
                target[0] = min(target[0], box[0]); target[1] = min(target[1], box[1])
                target[2] = max(target[2], box[2]); target[3] = max(target[3], box[3])
                break
        else:
            merged.append(list(box))
    return [tuple(b) for b in merged]


def extract_regions(
    diff: np.ndarray,
    *,
    threshold: int,
    min_area_px: int,
    cfg: ChangeDetectionConfig,
    zmap: np.ndarray | None = None,
) -> list[ChangeRegion]:
    """从差分图提取变化区域（开运算去噪 → 闭运算连通 → 轮廓 → 合并）。"""
    mask = (diff >= threshold).astype(np.uint8) * 255
    if not mask.any():
        return []
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[tuple[int, int, int, int]] = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w * h < min_area_px:
            continue
        boxes.append((x, y, x + w, y + h))
    if not boxes:
        return []
    boxes = _merge_boxes(boxes, margin=9)

    h, w = diff.shape[:2]
    total = float(h * w)
    regions: list[ChangeRegion] = []
    for x1, y1, x2, y2 in boxes:
        area = float((x2 - x1) * (y2 - y1))
        z = 0.0
        if zmap is not None and zmap.size:
            zr = zmap.shape[0]
            zc = zmap.shape[1]
            r1 = int(y1 / h * zr); r2 = max(r1 + 1, int(y2 / h * zr) + 1)
            c1 = int(x1 / w * zc); c2 = max(c1 + 1, int(x2 / w * zc) + 1)
            patch = zmap[min(r1, zr - 1):min(r2, zr), min(c1, zc - 1):min(c2, zc)]
            if patch.size:
                z = float(patch.max())
        regions.append(
            ChangeRegion(
                x=x1 / w, y=y1 / h, w=(x2 - x1) / w, h=(y2 - y1) / h,
                area_ratio=area / total, z=z,
            )
        )
    regions.sort(key=lambda r: r.area_ratio, reverse=True)
    return regions[: cfg.max_regions]


def _region_iou(a: ChangeRegion, b: ChangeRegion) -> float:
    ax2, ay2 = a.x + a.w, a.y + a.h
    bx2, by2 = b.x + b.w, b.y + b.h
    ix1, iy1 = max(a.x, b.x), max(a.y, b.y)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = a.w * a.h + b.w * b.h - inter
    return inter / union if union > 0 else 0.0


def regions_overlap(a: ChangeRegion, b: ChangeRegion, cfg: ChangeDetectionConfig) -> bool:
    if _region_iou(a, b) >= cfg.merge_region_iou:
        return True
    dist = math.hypot(a.cx - b.cx, a.cy - b.cy)
    return dist <= cfg.merge_center_distance


# ---------------------------------------------------------------------------
# 光照判别
# ---------------------------------------------------------------------------
def illumination_explained(
    prev: np.ndarray, cur: np.ndarray, cfg: ChangeDetectionConfig
) -> tuple[bool, float]:
    """判断"变化是否可由全局光照解释"。

    做法：在低梯度（背景）像素上拟合 ``cur ≈ g·prev + b``；
    再把两帧的梯度方向直方图做余弦相似度——光照会改变幅值但基本不改变方向分布。
    """
    prevf = prev.astype(np.float32)
    curf = cur.astype(np.float32)
    gx = cv2.Sobel(prev, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(prev, cv2.CV_32F, 0, 1, ksize=3)
    flat = np.hypot(gx, gy) < 8.0     # 低梯度区域视为背景
    if flat.mean() < 0.15:            # 背景太少，无法判断
        return False, 0.0
    p = prevf[flat]
    c = curf[flat]
    if p.size < 100 or float(np.std(p)) < 1e-3:
        return False, 0.0
    # 最小二乘拟合 cur = g*prev + b（p 的方差已在上面校验过，避免病态）
    try:
        coef = np.polyfit(p.astype(np.float64), c.astype(np.float64), 1)
        g, b = float(coef[0]), float(coef[1])
    except Exception:  # pragma: no cover - 极端输入
        return False, 0.0
    if not (math.isfinite(g) and math.isfinite(b)) or abs(g) < 0.2:
        # g≈0 意味着当前帧与参考帧无关，更像遮挡/断电，不按光照处理
        return False, 0.0
    pred = g * p + b
    resid = float(np.mean(np.abs(pred - c)))
    explained = 1.0 - min(1.0, resid / 12.0)   # 残差越小解释度越高

    h1 = _gradient_orientation(prev)
    h2 = _gradient_orientation(cur)
    denom = (np.linalg.norm(h1) * np.linalg.norm(h2)) or 1.0
    orient_sim = float(np.dot(h1, h2) / denom)

    coverage = float((np.abs(curf - prevf) > 12).mean())
    is_illum = (
        explained >= cfg.illumination_explained_ratio
        and coverage >= cfg.illumination_min_coverage
        and orient_sim >= 0.9
    )
    return is_illum, explained * orient_sim


# ---------------------------------------------------------------------------
# 检测器
# ---------------------------------------------------------------------------
class ChangeDetector:
    """单机位变化检测：喂帧、拿评估；确认后由 :class:`EventStateMachine` 出事件。"""

    def __init__(self, cfg: ChangeDetectionConfig | None = None) -> None:
        self.cfg = cfg or ChangeDetectionConfig()
        self.ref = ReferenceFrameManager(self.cfg)
        self.tiles = TileStats(self.cfg.tile_rows, self.cfg.tile_cols, self.cfg.tile_history, self.cfg.min_mad, self.cfg.z_cap)
        self.frames = 0
        self.last_assessment: ChangeAssessment | None = None
        self._change_since: float | None = None

    def analyze(self, frame_bgr: np.ndarray, ts: float | None = None) -> ChangeAssessment:
        ts = _now() if ts is None else ts
        gray = to_analysis_gray(frame_bgr, self.cfg)
        self.frames += 1

        if self.ref.reference is None:
            self.ref.update(gray, ts, "init")
            self.tiles.update(tile_means(gray, self.cfg.tile_rows, self.cfg.tile_cols))
            return ChangeAssessment(has_change=False, score=0.0, trigger_reason="reference_init", ts=ts)

        # 0) 黑帧/遮挡早退：全黑画面里平坦区域噪声会被 z 分数放大，分析无意义
        ref = self.ref.reference
        assert ref is not None
        brightness = float(gray.mean())
        if brightness < self.cfg.min_brightness:
            return ChangeAssessment(
                has_change=False, score=0.0, trigger_reason="too_dark",
                ssim_global=_ssim_global(ref, gray), ts=ts,
            )

        # 1) 抖动补偿：只有相位相关峰足够强时才相信位移估计
        dx, dy, phase_response = _phase_shift(ref, gray)
        camera_moved = False
        cur = gray
        if phase_response >= self.cfg.min_phase_response:
            shift = math.hypot(dx, dy)
            camera_moved = shift > self.cfg.camera_shift_max_px
            if 0.5 < shift <= self.cfg.camera_shift_max_px:
                m = np.float32([[1, 0, -dx], [0, 1, -dy]])
                cur = cv2.warpAffine(gray, m, (gray.shape[1], gray.shape[0]),
                                     flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        else:
            dx = dy = 0.0

        # 2) 全局相似度
        ssim_g = _ssim_global(ref, cur)
        ph_ref = self.ref.phash()
        ph_cur = phash64(cur)
        ph_dist = (hamming64(ph_ref, ph_cur) / 64.0) if ph_ref is not None else 0.0

        # 3) 分块
        means = tile_means(cur, self.cfg.tile_rows, self.cfg.tile_cols)
        z = self.tiles.zscores(means, abs_floor=self.cfg.tile_abs_floor)
        duty = self.tiles.duty_cycle()
        z_eff = z.copy()
        dyn = duty >= self.cfg.dynamic_duty_threshold
        if dyn.any():
            z_eff[dyn] = z_eff[dyn] / max(1e-6, self.cfg.dynamic_z_multiplier)
        tile_max_z = float(z_eff.max()) if z_eff.size else 0.0

        # 4) 光照判别
        is_illum, illum_score = illumination_explained(ref, cur, self.cfg)

        # 5) 差分与区域
        diff = self._mask_exclusions(cv2.absdiff(ref, cur))
        threshold = int(max(self.cfg.tile_abs_floor, 12))
        min_area_px = max(24, int(self.cfg.min_area_ratio * diff.shape[0] * diff.shape[1]))
        regions = extract_regions(diff, threshold=threshold, min_area_px=min_area_px,
                                  cfg=self.cfg, zmap=z_eff)

        # 6) 硬门控
        g0_silence = (
            ssim_g >= self.cfg.ssim_silence
            and tile_max_z < 3.0
            and not regions
            and ph_dist <= self.cfg.phash_silence
        )
        # 分块统计冷启动兜底：参考帧刚建立/重置时 z 分数全 0，不能因此漏检
        changed_ratio = float((diff >= threshold).mean())
        abs_evidence = (
            float(diff.max()) >= self.cfg.absolute_peak_diff
            and changed_ratio >= max(self.cfg.min_area_ratio * 4.0, 0.001)
            and bool(regions)
            and max(r.area_ratio for r in regions) >= self.cfg.min_area_ratio * 2.0
        )
        g1_candidate = bool(regions) and (
            tile_max_z >= self.cfg.tile_z_threshold
            or ssim_g < self.cfg.ssim_local_candidate
            or abs_evidence
        )

        reason = ""
        has_change = False
        if camera_moved:
            reason = "camera_moved"
        elif is_illum and ssim_g < self.cfg.ssim_silence:
            reason = "illumination"
        elif g1_candidate:
            has_change = True
            if tile_max_z >= self.cfg.tile_z_threshold:
                reason = "tile_z"
            elif ssim_g < self.cfg.ssim_local_candidate:
                reason = "ssim_local"
            else:
                reason = "absolute_diff"
        elif g0_silence:
            reason = "silent"
        else:
            reason = "below_threshold"

        score = 0.0
        if regions:
            strongest = max(r.z for r in regions)
            strength = min(1.0, strongest / max(1e-6, self.cfg.tile_z_threshold * 2.0))
            area = min(1.0, max(r.area_ratio for r in regions) / 0.02)
            persistence = 1.0 if has_change else 0.3
            score = (
                self.cfg.w_region_strength * strength
                + self.cfg.w_area * area
                + self.cfg.w_persistence * persistence
                + self.cfg.w_global_change * (1.0 - ssim_g)
                + self.cfg.w_structure * illum_score
            )

        assessment = ChangeAssessment(
            has_change=has_change,
            score=float(min(1.0, score)),
            regions=regions if has_change else [],
            ssim_global=ssim_g,
            phash_distance=ph_dist,
            trigger_reason=reason,
            illumination_explained=bool(is_illum),
            camera_shift=(dx, dy),
            camera_moved=camera_moved,
            tile_max_z=tile_max_z,
            ts=ts,
        )
        self.last_assessment = assessment

        # 7) 参考帧更新
        if camera_moved:
            self._change_since = None
            self.ref.update(gray, ts, "camera_moved")
            self.ref.push_background(gray)
            self.tiles = TileStats(self.cfg.tile_rows, self.cfg.tile_cols, self.cfg.tile_history, self.cfg.min_mad, self.cfg.z_cap)
        elif is_illum:
            self._change_since = None
            self.ref.update(gray, ts, "illumination")
            self.ref.push_background(gray)
        elif g0_silence:
            self._change_since = None
            self.ref.push_background(gray)
            self.tiles.update(tile_means(gray, self.cfg.tile_rows, self.cfg.tile_cols))
            self.tiles.record_activity(z_eff, self.cfg.tile_z_threshold)
            if self.ref.needs_refresh(ts):
                self.ref.update(gray, ts, "periodic")
        elif has_change:
            # 持续告警上限：调用方若没有在事件确认后提交参考帧（例如只跑检测器
            # 不跑状态机），必须自己兜底，否则一次误报会永久持续。
            if self._change_since is None:
                self._change_since = ts
            elif ts - self._change_since >= self.cfg.auto_rebaseline_s:
                self.ref.update(gray, ts, "auto_rebaseline")
                self.ref.push_background(gray)
                self.tiles = TileStats(self.cfg.tile_rows, self.cfg.tile_cols, self.cfg.tile_history, self.cfg.min_mad, self.cfg.z_cap)
                self._change_since = None
                assessment.has_change = False
                assessment.regions = []
                assessment.trigger_reason = "auto_rebaseline"
        return assessment

    def _mask_exclusions(self, diff: np.ndarray) -> np.ndarray:
        """把排除区（鼠标/键盘）从差分图里清零。"""
        regions = getattr(self.cfg, "exclude_regions", ()) or ()
        if not regions:
            return diff
        h, w = diff.shape[:2]
        out = diff.copy()
        for rect in regions:
            try:
                x, y, rw, rh = (float(v) for v in rect[:4])
            except Exception:
                continue
            x1, y1 = max(0, int(x * w)), max(0, int(y * h))
            x2, y2 = min(w, int((x + rw) * w)), min(h, int((y + rh) * h))
            if x2 > x1 and y2 > y1:
                out[y1:y2, x1:x2] = 0
        return out

    def compare_frames(self, before_bgr: np.ndarray, after_bgr: np.ndarray,
                       ts: float | None = None) -> ChangeAssessment:
        """对比两张**原始 BGR 帧**（稳定帧 vs 变化前参考帧）。

        这是 settle-compare 判定：只有"稳定后仍然不同"才算真实变化，
        手经过/灯光闪烁会在稳定后恢复原样，从而被丢弃。
        """
        ts = _now() if ts is None else ts
        g1 = to_analysis_gray(before_bgr, self.cfg)
        g2 = to_analysis_gray(after_bgr, self.cfg)
        ssim_g = _ssim_global(g1, g2)
        is_illum, illum_score = illumination_explained(g1, g2, self.cfg)
        diff = self._mask_exclusions(cv2.absdiff(g1, g2))
        threshold = int(max(self.cfg.tile_abs_floor, 12))
        min_area_px = max(24, int(self.cfg.min_area_ratio * diff.shape[0] * diff.shape[1]))
        regions = extract_regions(diff, threshold=threshold, min_area_px=min_area_px, cfg=self.cfg)

        # 细长结构过滤：实测挥手反例里"唯一差异"是一条 0.8%×5.9% 的细长条
        # （长宽比 7.1、面积 0.049%），而真实物品变化的长宽比都在 1.2–3.0。
        # 若**所有**候选区域都是"又细又小"，判为线缆抖动/边缘位移，不出事件。
        thin_note = ""
        if getattr(self.cfg, "ignore_thin_only", True) and regions:
            def _is_thin(r) -> bool:
                aspect = max(r.w / max(r.h, 1e-6), r.h / max(r.w, 1e-6))
                return (aspect >= getattr(self.cfg, "thin_aspect_ratio", 5.0)
                        and r.area_ratio <= getattr(self.cfg, "thin_max_area_ratio", 0.001))

            if all(_is_thin(r) for r in regions):
                return ChangeAssessment(
                    has_change=False, score=0.0, regions=[],
                    ssim_global=ssim_g, trigger_reason="thin_structure_ignored", ts=ts,
                )
            regions = [r for r in regions if not _is_thin(r)] or regions

        # 边缘侵入抑制：贴边且很小的区域通常是手/手臂进出画面
        # （实测挥手反例的误报里有 2 个贴在 y=0 上边缘）。
        if regions:
            m = getattr(self.cfg, "edge_margin_ratio", 0.02)
            cap = getattr(self.cfg, "edge_max_area_ratio", 0.005)

            def _edge(r) -> bool:
                return (r.x <= m or r.y <= m
                        or (r.x + r.w) >= (1.0 - m) or (r.y + r.h) >= (1.0 - m))

            if all(_edge(r) and r.area_ratio <= cap for r in regions):
                return ChangeAssessment(
                    has_change=False, score=0.0, regions=[],
                    ssim_global=ssim_g, trigger_reason="edge_intrusion_ignored", ts=ts,
                )
            kept = [r for r in regions if not (_edge(r) and r.area_ratio <= cap)]
            regions = kept or regions

        biggest = max((r.area_ratio for r in regions), default=0.0)
        persistent = bool(regions) and (
            ssim_g < self.cfg.ssim_local_candidate
            or biggest >= self.cfg.min_area_ratio * 2.0
        ) and not is_illum
        score = 0.0
        if persistent:
            strength = min(1.0, max((r.z for r in regions), default=0.0) / max(1e-6, self.cfg.tile_z_threshold * 2))
            score = min(1.0, 0.5 * strength + 0.3 * min(1.0, biggest / 0.02) + 0.2 * (1.0 - ssim_g))
        return ChangeAssessment(
            has_change=persistent,
            score=float(score),
            regions=regions if persistent else [],
            ssim_global=ssim_g,
            trigger_reason=("illumination" if is_illum else "settle_compare"),
            illumination_explained=bool(is_illum),
            ts=ts,
        )

    def commit_reference(self, frame_bgr: np.ndarray, ts: float, reason: str = "event") -> None:
        """事件确认后把 after 帧设为新参考帧。"""
        gray = to_analysis_gray(frame_bgr, self.cfg)
        self.ref.update(gray, ts, reason)
        self.ref.push_background(gray)
        self._change_since = None


class EventStateMachine:
    """把逐帧评估聚合成"事件"：持续性确认 → 合并 → 去重 → 冷却。"""

    def __init__(self, cfg: ChangeDetectionConfig | None = None, *, camera_id: int = 0) -> None:
        self.cfg = cfg or ChangeDetectionConfig()
        self.camera_id = camera_id
        self.state = "STABLE"
        self._hits: list[tuple[float, ChangeRegion]] = []
        self._first_hit_ts: float | None = None
        self._cooldown_until: dict[str, float] = {}
        self._recent_events: list[ChangeEvent] = []
        self._counter = 0

    # -- 内部 -------------------------------------------------------
    def _cluster(self, regions: Sequence[ChangeRegion]) -> list[ChangeRegion]:
        clusters: list[ChangeRegion] = []
        for r in regions:
            for c in clusters:
                if regions_overlap(r, c, self.cfg):
                    c.x = min(c.x, r.x); c.y = min(c.y, r.y)
                    c.w = max(c.x + c.w, r.x + r.w) - c.x
                    c.h = max(c.y + c.h, r.y + r.h) - c.y
                    c.area_ratio = max(c.area_ratio, r.area_ratio)
                    c.z = max(c.z, r.z)
                    break
            else:
                clusters.append(ChangeRegion(r.x, r.y, r.w, r.h, r.area_ratio, r.z, r.kind))
        return clusters

    def _dedupe_key(self, region: ChangeRegion, event_type: str, ref_phash: int | None) -> str:
        qx = round(region.cx / 0.02) * 0.02
        qy = round(region.cy / 0.02) * 0.02
        raw = f"{self.camera_id}|{event_type}|{qx:.2f}|{qy:.2f}|{ref_phash or 0}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _event_type(self, regions: Sequence[ChangeRegion]) -> str:
        if len(regions) >= 2:
            return "mixed"
        return "object_change"

    # -- 对外 -------------------------------------------------------
    def update(self, assessment: ChangeAssessment, ref_phash: int | None = None) -> ChangeEvent | None:
        ts = assessment.ts or _now()

        if assessment.camera_moved:
            self.state = "STABLE"
            self._hits.clear()
            self._first_hit_ts = None
            return None

        if not assessment.has_change:
            # 变化消失：清空候选
            self.state = "STABLE"
            self._hits.clear()
            self._first_hit_ts = None
            return None

        # 有变化：累积命中
        clusters = self._cluster(assessment.regions)
        if self._first_hit_ts is None:
            self._first_hit_ts = ts
            self.state = "SUSPECT"
        for r in clusters:
            self._hits.append((ts, r))
        # 只保留窗口内命中
        self._hits = [(t, r) for (t, r) in self._hits if ts - t <= max(10.0, self.cfg.persist_span_s * 4)]

        hits = len(self._hits)
        span = ts - self._first_hit_ts
        if self.state == "SUSPECT" and hits >= 2:
            self.state = "CONFIRMING"
        if hits < self.cfg.persist_hits or span < self.cfg.persist_span_s:
            return None

        # 确认
        event_type = self._event_type(clusters)
        first_region = clusters[0] if clusters else ChangeRegion(0, 0, 1, 1, 1.0)
        key = self._dedupe_key(first_region, event_type, ref_phash)
        if ts < self._cooldown_until.get(key, 0.0):
            # 冷却期内：只有强变化才允许开新事件
            if assessment.score < self.cfg.cooldown_strong_factor * 0.5:
                self.state = "COOLDOWN"
                return None
        self._counter += 1
        event = ChangeEvent(
            event_uid=f"evt-{self.camera_id}-{self._counter:06d}",
            event_type=event_type,
            started_at=self._first_hit_ts,
            confirmed_at=ts,
            regions=clusters,
            confidence=float(min(1.0, max(assessment.score, 0.5))),
            trigger_reason=assessment.trigger_reason or "persistence",
            dedupe_key=key,
            scores={
                "region_strength": max((r.z for r in clusters), default=0.0),
                "area": max((r.area_ratio for r in clusters), default=0.0),
                "persistence": min(1.0, hits / max(1, self.cfg.persist_hits)),
                "ssim_global": assessment.ssim_global,
                "score": assessment.score,
            },
        )
        self._cooldown_until[key] = ts + self.cfg.cooldown_s
        self._recent_events.append(event)
        self.state = "CONFIRMED"
        self._hits.clear()
        self._first_hit_ts = None
        return event

    def emit(
        self,
        assessment: ChangeAssessment,
        *,
        ref_phash: int | None = None,
        started_at: float | None = None,
    ) -> ChangeEvent | None:
        """直接按"已确认的变化"出事件（settle-compare 流程用）。

        与 :meth:`update` 的区别：不再按"命中次数"累积持续性——持续性已由
        "稳定仍在变化"这件事本身保证；这里只做区域合并、去重键与冷却。
        """
        if not assessment.has_change or not assessment.regions:
            return None
        ts = assessment.ts or _now()
        clusters = self._cluster(assessment.regions)
        if not clusters:
            return None
        event_type = self._event_type(clusters)
        key = self._dedupe_key(clusters[0], event_type, ref_phash)
        if ts < self._cooldown_until.get(key, 0.0):
            self.state = "COOLDOWN"
            return None
        self._counter += 1
        event = ChangeEvent(
            event_uid=f"evt-{self.camera_id}-{self._counter:06d}",
            event_type=event_type,
            started_at=float(started_at if started_at is not None else ts),
            confirmed_at=ts,
            regions=clusters,
            confidence=float(min(1.0, max(assessment.score, 0.5))),
            trigger_reason=assessment.trigger_reason or "settle_compare",
            dedupe_key=key,
            scores={
                "region_strength": max((r.z for r in clusters), default=0.0),
                "area": max((r.area_ratio for r in clusters), default=0.0),
                "ssim_global": assessment.ssim_global,
                "score": assessment.score,
            },
        )
        self._cooldown_until[key] = ts + self.cfg.cooldown_s
        self._recent_events.append(event)
        self.state = "CONFIRMED"
        return event

    def recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self._recent_events[-limit:]]


def describe_config(cfg: ChangeDetectionConfig | None = None) -> dict[str, Any]:
    """供 /status 或标定脚本输出当前参数。"""
    cfg = cfg or ChangeDetectionConfig()
    return {
        "config": cfg.to_dict(),
        "calibrated": False,
        "note": "阈值是设计初值，尚未用真实复杂桌面数据标定（GT 数据集 BLOCKED）",
    }
class ChangePipeline:
    """检测器 + 事件状态机的集成（settle-compare 流程）。

    为什么不是"命中 N 次就出事件"
    ------------------------------
    真实桌面里手会一直动。按"连续 N 帧有变化"确认，会把整段手势判定为变化，
    实测 3221 帧里 78–96% 被判变化、产生 229 个事件，完全不可用。

    正确做法是**等画面稳定后再比对**：

    1. 检测到变化 → 记下"变化前的稳定帧"，进入 pending（不发事件）；
    2. 变化持续期间只更新 pending（不重复发事件、不反复更新参考帧）；
    3. 画面稳定 ``settle_s`` 秒（或 pending 超过 ``max_pending_s``）后：
       - 把"当前稳定帧"与"变化前稳定帧"对比（:meth:`ChangeDetector.compare_frames`）；
       - **仍然不同** → 真实变化 → 出事件（before=变化前帧，after=稳定帧）；
       - **恢复原样** → 瞬态（手经过/灯光闪）→ 丢弃，并刷新参考帧。

    这样 S9（挥手）在稳定后画面复原，不会出事件；S1–S8（物品真的变了）会出。
    """

    def __init__(
        self,
        cfg: ChangeDetectionConfig | None = None,
        *,
        camera_id: int = 0,
    ) -> None:
        self.cfg = cfg or ChangeDetectionConfig()
        self.detector = ChangeDetector(self.cfg)
        self.state_machine = EventStateMachine(self.cfg, camera_id=camera_id)
        self.stats = {
            "frames": 0, "change_frames": 0, "events": 0,
            "rebaselines": 0, "pending_started": 0, "transient_discarded": 0,
        }
        self._pending: dict[str, Any] | None = None
        self._last_stable_frame = None
        self._prev_gray = None

    # ------------------------------------------------------------------
    def _start_pending(self, frame, ts: float, score: float) -> None:
        self._pending = {
            "before": self._last_stable_frame if self._last_stable_frame is not None else frame,
            "started_at": ts,
            "last_change_at": ts,
            "score": score,
        }
        self.stats["pending_started"] += 1

    def _quiet(self, frame_bgr) -> bool:
        """相邻帧是否"几乎没动"（用于判断画面是否已稳定）。"""
        import cv2 as _cv2

        gray = to_analysis_gray(frame_bgr, self.cfg)
        if self._prev_gray is None:
            self._prev_gray = gray
            return False
        diff = _cv2.absdiff(self._prev_gray, gray)
        mean_abs = float(diff.mean())
        changed = float((diff > 12).mean())
        # 记录"运动面积"峰值，settle 时用来判断是否瞬态主导（手经过）
        self._motion_max_area = max(getattr(self, "_motion_max_area", 0.0), changed)
        self._prev_gray = gray
        return mean_abs <= self.cfg.quiet_mean_abs_diff and changed <= self.cfg.quiet_changed_ratio

    def process(self, frame_bgr, ts: float | None = None):
        """喂一帧，返回 ``(assessment, event|None)``。"""
        quiet = self._quiet(frame_bgr)
        assessment = self.detector.analyze(frame_bgr, ts=ts)
        ts = assessment.ts
        self.stats["frames"] += 1
        if assessment.trigger_reason == "auto_rebaseline":
            self.stats["rebaselines"] += 1
        if assessment.has_change:
            self.stats["change_frames"] += 1

        # ---- 有变化：累积挂起事件（不论当前帧是否「静止」）----
        # 小物体出现后画面本身就是静止的；若只在「画面在动」时才开始挂起，
        # 会永远等不到事件（实测：小面积变化下采样后占比 0.14%，被判为静止）。
        if assessment.has_change:
            if self._pending is None:
                self._start_pending(frame_bgr, ts, assessment.score)

        # ---- 画面仍在动：刷新"最后活动时间"，先不结算 ----
        # 注意：只有"画面在动"才刷新 last_change_at。物品停住之后 has_change
        # 仍会一直为真（参考帧是旧的），若此时也刷新，就永远等不到稳定。
        if not quiet:
            if self._pending is not None:
                self._pending["last_change_at"] = ts
                self._pending["score"] = max(self._pending["score"], assessment.score)
            return assessment, None

        # ---- 画面已稳定 ----
        if self._pending is None:
            self._last_stable_frame = frame_bgr
            return assessment, None

        settled_for = ts - self._pending["last_change_at"]
        pending_for = ts - self._pending["started_at"]
        if settled_for < self.cfg.settle_s and pending_for < self.cfg.max_pending_s:
            return assessment, None

        before = self._pending["before"]
        started_at = self._pending["started_at"]
        self._pending = None

        verdict = self.detector.compare_frames(before, frame_bgr, ts=ts)

        # 瞬态主导抑制：手经过时"画面动得很大、稳定后只留很小残留"；
        # 真实物品变化是"动多少留多少"。实测 16 段真实变化 比值 0.4–5.9，
        # 3 段手/灯误报 6.7 / 8.4 / 100.2。
        motion_area = float(getattr(self, "_motion_max_area", 0.0))
        persistent_area = max((r.area_ratio for r in verdict.regions), default=0.0)
        if (verdict.has_change and self.cfg.suppress_transient_dominant
                and persistent_area > 0
                and motion_area >= self.cfg.transient_dominance_ratio * persistent_area
                and persistent_area <= self.cfg.transient_dominant_max_persistent):
            self.stats["transient_dominant_discarded"] = (
                self.stats.get("transient_dominant_discarded", 0) + 1
            )
            self.detector.commit_reference(frame_bgr, ts, "transient")
            self._last_stable_frame = frame_bgr
            self._motion_max_area = 0.0
            return assessment, None

        if not verdict.has_change:
            # 瞬态（手经过/灯光闪）：稳定后画面复原 → 丢弃并接受新基准
            self.stats["transient_discarded"] += 1
            self.detector.commit_reference(frame_bgr, ts, "transient")
            self._last_stable_frame = frame_bgr
            self._motion_max_area = 0.0
            return assessment, None

        event = self.state_machine.emit(
            verdict, ref_phash=self.detector.ref.phash(), started_at=started_at
        )
        if event is not None:
            self.stats["events"] += 1
        self.detector.commit_reference(frame_bgr, ts, "event")
        self._last_stable_frame = frame_bgr
        self._motion_max_area = 0.0
        return verdict, event

    def last_reference_frame(self):
        """当前参考帧（分析用小灰度），供调试/可视化。"""
        ref = self.detector.ref.reference
        return None if ref is None else ref.copy()

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.stats,
            "change_ratio": round(
                self.stats["change_frames"] / max(1, self.stats["frames"]), 4
            ),
            "state": self.state_machine.state,
            "reference_reason": self.detector.ref.updated_reason,
            "pending": None if self._pending is None else {
                "started_at": round(self._pending["started_at"], 2),
                "last_change_at": round(self._pending["last_change_at"], 2),
            },
            "recent_events": self.state_machine.recent_events(5),
        }
