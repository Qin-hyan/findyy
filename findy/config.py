"""Findy 配置加载。

配置优先级：默认值 < YAML 文件 < 环境变量（FINdy_* 只支持少量覆盖）。
相对路径统一相对仓库根目录（findy 包的上一级）解析，保证任意工作目录下行为一致。
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "findy.yaml"


@dataclass
class AppConfig:
    data_dir: str = "data"
    db_path: str = "data/findy.sqlite"
    images_dir: str = "data/images"
    crops_dir: str = "data/crops"
    tz: str = "Asia/Shanghai"
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class Esp32Config:
    base_url: str = "http://192.168.1.50"
    timeout_seconds: float = 8.0


@dataclass
class WebcamConfig:
    device_index: int = 0
    width: int = 1280
    height: int = 720
    warmup_frames: int = 5
    jpeg_quality: int = 92


@dataclass
class RecordingConfig:
    """连续拍图（只存帧，不跑模型）的默认参数。"""

    interval_seconds: float = 2.0
    max_frames: int = 300
    enabled: bool = False


@dataclass
class ReplayConfig:
    dir: str = "samples/frames"
    loop: bool = False


@dataclass
class CaptureConfig:
    source: str = "replay"
    interval_seconds: float = 60.0
    esp32: Esp32Config = field(default_factory=Esp32Config)
    webcam: WebcamConfig = field(default_factory=WebcamConfig)
    replay: ReplayConfig = field(default_factory=ReplayConfig)
    # 本地隐私遮罩：仅对 ESP32 帧生效，归一化 [x1,y1,x2,y2]；遮罩区域在
    # 质量评估/检测/入库之前直接涂黑，避免手/人体进入存储和模型。
    privacy_masks: list[list[float]] = field(default_factory=list)


@dataclass
class DetectorConfig:
    backend: str = "owlv2"
    model: str = "google/owlv2-base-patch16-ensemble"
    score_threshold: float = 0.12
    nms_iou: float = 0.4
    max_detections: int = 30
    device: str = "cpu"


@dataclass
class EmbedderConfig:
    backend: str = "dinov2"
    model: str = "vit_small_patch14_dinov2.lvd142m"
    image_size: int = 224
    device: str = "cpu"


@dataclass
class QualityConfig:
    """抓拍质量门控（阶段 2 问题 A 第一步）：只跳过明确不可用的帧，其余仅提示。"""

    enabled: bool = True
    skip_unusable: bool = True
    blur_threshold: float = 100.0
    overexposed_ratio: float = 0.05
    underexposed_ratio: float = 0.30


@dataclass
class MatchingWeights:
    embedding: float = 0.70
    color: float = 0.15
    zone: float = 0.10
    recency: float = 0.05


@dataclass
class MatchingConfig:
    accept_threshold: float = 0.82
    uncertain_threshold: float = 0.70
    # 小目标保护：面积占比很小、分数落在 [small_uncertain, uncertain) 时，不直接新建档案，
    # 改为灰区挂起（用户可确认），减少“同一小物品重复建档”；不自动合并。
    small_object_area_ratio: float = 0.02
    small_object_uncertain_threshold: float = 0.50
    # 同帧/近邻多候选时的 top1-top2 最小间距：不足则视为灰区（不强行匹配）
    match_margin: float = 0.04
    # 跨可混淆类别的分数折减：类别只降权、不硬切候选池
    cross_class_factor: float = 0.92
    # 可混淆类别组（中文类别名）：组内允许身份匹配
    class_groups: list[list[str]] = field(
        default_factory=lambda: [["键盘", "笔记本电脑"], ["手机", "充电器"]]
    )
    # 疑似重复轨迹提示阈值（仅提示，不自动合并）
    duplicate_suspect_threshold: float = 0.92
    # 灰区自动落定：后续观测以足够高的分数再次匹配同一物品时，自动确认该物品名下的
    # 灰区挂起观测（保守：仅同类、分数>=max(accept, min_score)、每帧最多 2 条）
    auto_corroborate: bool = True
    auto_corroborate_min_score: float = 0.90
    weights: MatchingWeights = field(default_factory=MatchingWeights)
    recency_tau_hours: float = 24.0
    prototype_alpha: float = 0.2
    spatial_bonus: float = 0.15
    # 位置变化后的重识别：外观极强且 top-2 有足够间距时，不被区域先验拖入灰区。
    # 这是对“同一物品换位置”必要的位置不变性保护，不代替外观证据。
    strong_reid_embedding: float = 0.94
    strong_reid_min_score: float = 0.72


@dataclass
class CloudConfig:
    """本地服务 → 云端的同步（默认关闭；必须显式授权，且默认不上传回放/模拟数据）。"""

    enabled: bool = False
    base_url: str = "http://127.0.0.1:8780"
    device_token: str = ""
    user_token: str = ""
    consent: bool = False
    include_replay: bool = False
    include_logs: bool = False
    timeout_seconds: float = 5.0
    max_attempts: int = 5


@dataclass
class MemoryConfig:
    """位置学习循环存储与长期记忆（默认额度来自真实数据实测，见 docs/design/position_memory.md）。"""

    default_storage_bytes: int = 268435456  # 256 MB；实测约 21KB/样本，约 1.2 万样本
    warning_threshold: float = 0.9
    eviction_policy: str = "FIFO"
    long_gap_threshold_days: float = 180.0
    log_link_window_days: float = 14.0
    fifo_enabled: bool = True
    record_observations: bool = True  # 关闭时 pipeline 不写位置样本/移动事件（测试/隔离用）
    # 语义位置变化需要连续命中同一新位置才确认，避免单帧误检/摄像头抖动制造移动事件。
    move_confirm_observations: int = 2
    move_confirm_min_seconds: float = 10.0
    # 同一位置的短暂重复观测不重复创建移动事件；该窗口只影响去抖，不删除历史。
    move_debounce_seconds: float = 10.0


@dataclass
class LifecycleConfig:
    """物品失效判定：时间阈值 + 有效观察机会 + 覆盖度，三者同时满足。"""

    inactive_days: float = 7.0
    min_valid_opportunities: int = 12
    min_coverage_days: float = 5.0
    max_opportunity_gap_hours: float = 36.0
    # replay 是演示数据，不能作为物品失效/恢复的真实观察证据。
    valid_sources: list[str] = field(
        default_factory=lambda: ["esp32", "webcam", "android", "upload"]
    )
    refresh_on_read: bool = True


@dataclass
class FilesConfig:
    objects: str = "config/objects.yaml"
    zones: str = "config/zones.yaml"


@dataclass
class Config:
    app: AppConfig = field(default_factory=AppConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    embedder: EmbedderConfig = field(default_factory=EmbedderConfig)
    matching: MatchingConfig = field(default_factory=MatchingConfig)
    quality: QualityConfig = field(default_factory=QualityConfig)
    cloud: CloudConfig = field(default_factory=CloudConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    files: FilesConfig = field(default_factory=FilesConfig)
    source_path: Path | None = None

    # ---- 路径 ----
    def resolve(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else (REPO_ROOT / p)

    @property
    def data_dir(self) -> Path:
        return self.resolve(self.app.data_dir)

    @property
    def db_path(self) -> Path:
        return self.resolve(self.app.db_path)

    @property
    def images_dir(self) -> Path:
        return self.resolve(self.app.images_dir)

    @property
    def crops_dir(self) -> Path:
        return self.resolve(self.app.crops_dir)

    @property
    def objects_file(self) -> Path:
        return self.resolve(self.files.objects)

    @property
    def zones_file(self) -> Path:
        return self.resolve(self.files.zones)

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.images_dir, self.crops_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def public_dict(self) -> dict[str, Any]:
        """可安全返回给前端的配置快照（无密钥类字段）。"""
        return {
            "host": self.app.host,
            "port": self.app.port,
            "tz": self.app.tz,
            "capture_source": self.capture.source,
            "capture_interval_seconds": self.capture.interval_seconds,
            "esp32_base_url": self.capture.esp32.base_url,
            "detector": self.detector.backend,
            "detector_model": self.detector.model,
            "embedder": self.embedder.backend,
            "embedder_model": self.embedder.model,
            "accept_threshold": self.matching.accept_threshold,
            "uncertain_threshold": self.matching.uncertain_threshold,
            "quality_enabled": self.quality.enabled,
            "cloud_enabled": self.cloud.enabled,
            "cloud_base_url": self.cloud.base_url if self.cloud.enabled else None,
            "cloud_consent": self.cloud.consent,
            "cloud_include_replay": self.cloud.include_replay,
            "cloud_include_logs": self.cloud.include_logs,
            "db_path": str(self.db_path),
            "lifecycle": {
                "inactive_days": self.lifecycle.inactive_days,
                "min_valid_opportunities": self.lifecycle.min_valid_opportunities,
                "min_coverage_days": self.lifecycle.min_coverage_days,
                "max_opportunity_gap_hours": self.lifecycle.max_opportunity_gap_hours,
            },
        }


def _merge_dict(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge_dict(out[key], value)
        else:
            out[key] = value
    return out


def _as_dict(obj: Any) -> dict:
    # dataclass -> dict（嵌套 dataclass 递归展开）
    import dataclasses

    return dataclasses.asdict(obj)


def _from_dict(cls, data: dict):
    """递归构造 dataclass：支持嵌套 dataclass 与 list/dict。"""
    import dataclasses
    import typing

    hints = typing.get_type_hints(cls)
    fields = {f.name: f for f in dataclasses.fields(cls)}
    kwargs = {}
    for name, value in data.items():
        if name not in fields:
            continue
        ftype = hints.get(name, fields[name].type)
        kwargs[name] = _coerce(ftype, value)
    return cls(**kwargs)


def _coerce(ftype: Any, value: Any):
    import dataclasses
    import typing

    if value is None:
        return None
    origin = typing.get_origin(ftype)
    if dataclasses.is_dataclass(ftype):
        if isinstance(value, dict):
            return _from_dict(ftype, value)
        return value
    if origin is list:
        return value
    if origin is dict:
        return value
    # 基本类型
    if isinstance(ftype, type) and ftype in (int, float, str, bool):
        return ftype(value)
    return value


def load_config(path: str | os.PathLike | None = None) -> Config:
    """加载配置；文件不存在时抛出明确错误（避免静默使用错误配置）。"""
    cfg_path = Path(path) if path else Path(
        os.environ.get("FINDY_CONFIG", str(DEFAULT_CONFIG_PATH))
    )
    if not cfg_path.is_absolute():
        cfg_path = REPO_ROOT / cfg_path
    if not cfg_path.exists():
        raise FileNotFoundError(f"配置文件不存在: {cfg_path}")

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    defaults = _as_dict(Config())
    merged = _merge_dict(defaults, raw)

    cfg = Config(
        app=_from_dict(AppConfig, merged.get("app", {})),
        capture=_from_dict(CaptureConfig, merged.get("capture", {})),
        detector=_from_dict(DetectorConfig, merged.get("detector", {})),
        embedder=_from_dict(EmbedderConfig, merged.get("embedder", {})),
        matching=_from_dict(MatchingConfig, merged.get("matching", {})),
        quality=_from_dict(QualityConfig, merged.get("quality", {})),
        cloud=_from_dict(CloudConfig, merged.get("cloud", {})),
        memory=_from_dict(MemoryConfig, merged.get("memory", {})),
        lifecycle=_from_dict(LifecycleConfig, merged.get("lifecycle", {})),
        files=_from_dict(FilesConfig, merged.get("files", {})),
        source_path=cfg_path,
    )
    if cfg.capture.source not in {"esp32", "webcam", "replay"}:
        raise ValueError(f"未知采集源: {cfg.capture.source}")
    # 少量环境变量覆盖（便于部署与测试，不需要改动配置文件）
    if os.environ.get("FINDY_CAPTURE_SOURCE"):
        cfg.capture.source = os.environ["FINDY_CAPTURE_SOURCE"]
    if os.environ.get("FINDY_DETECTOR_BACKEND"):
        cfg.detector.backend = os.environ["FINDY_DETECTOR_BACKEND"]
    if os.environ.get("FINDY_DETECTOR_MODEL"):
        cfg.detector.model = os.environ["FINDY_DETECTOR_MODEL"]
    if os.environ.get("FINDY_EMBEDDER_BACKEND"):
        cfg.embedder.backend = os.environ["FINDY_EMBEDDER_BACKEND"]
    if os.environ.get("FINDY_EMBEDDER_MODEL"):
        cfg.embedder.model = os.environ["FINDY_EMBEDDER_MODEL"]
    if os.environ.get("FINDY_ESP32_URL"):
        cfg.capture.esp32.base_url = os.environ["FINDY_ESP32_URL"]
    if os.environ.get("FINDY_DB_PATH"):
        cfg.app.db_path = os.environ["FINDY_DB_PATH"]
    if os.environ.get("FINDY_IMAGES_DIR"):
        cfg.app.images_dir = os.environ["FINDY_IMAGES_DIR"]
    if os.environ.get("FINDY_CROPS_DIR"):
        cfg.app.crops_dir = os.environ["FINDY_CROPS_DIR"]
    if os.environ.get("FINDY_REPLAY_DIR"):
        cfg.capture.replay.dir = os.environ["FINDY_REPLAY_DIR"]
    if os.environ.get("FINDY_CLOUD_ENABLED"):
        cfg.cloud.enabled = os.environ["FINDY_CLOUD_ENABLED"].strip().lower() in {"1", "true", "yes", "on"}
    if os.environ.get("FINDY_CLOUD_BASE_URL"):
        cfg.cloud.base_url = os.environ["FINDY_CLOUD_BASE_URL"]
    if os.environ.get("FINDY_CLOUD_DEVICE_TOKEN"):
        cfg.cloud.device_token = os.environ["FINDY_CLOUD_DEVICE_TOKEN"]
    if os.environ.get("FINDY_CLOUD_CONSENT"):
        cfg.cloud.consent = os.environ["FINDY_CLOUD_CONSENT"].strip().lower() in {"1", "true", "yes", "on"}
    if os.environ.get("FINDY_CLOUD_USER_TOKEN"):
        cfg.cloud.user_token = os.environ["FINDY_CLOUD_USER_TOKEN"]
    if os.environ.get("FINDY_CLOUD_INCLUDE_LOGS"):
        cfg.cloud.include_logs = os.environ["FINDY_CLOUD_INCLUDE_LOGS"].strip().lower() in {"1", "true", "yes", "on"}
    return cfg