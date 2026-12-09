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
class Esp32SerialConfig:
    """M2 真实硬件链路：本机 USB 摄像头 → ESP32-S3 串口本地隐私处理。

    摄像头经 ffmpeg DirectShow 采集（本机 OpenCV 在 Python 3.14 下无法打开设备），
    原始帧只在内存中，必须经 ESP32 固定区域遮挡并校验通过后才允许入库/上传。
    """

    port: str = "COM10"
    baud: int = 115200
    camera_device: str = "1080P USB Camera"
    # daemon = tools/camera_daemon.py (OpenCV under Python 3.11, reliable here)
    # ffmpeg = one ffmpeg DirectShow stream (kept as a fallback)
    camera_backend: str = "daemon"
    camera_index: int = 1
    daemon_url: str = "http://127.0.0.1:8791"
    width: int = 1280
    height: int = 720
    fps: int = 3
    ffmpeg_path: str = ""
    timeout_seconds: float = 40.0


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
class CadenceConfig:
    """自适应观察节奏：夜间低频 / 日常中频 / 画面变化时高频。

    画面变化由本机摄像头守护进程以帧差法在 RAM 中实时检测（3 fps），
    一旦检测到运动就进入高频窗口；高频窗口内只做低频 VLM 提交，避免云端
    费用与队列积压，但本地运动追踪保持高频。
    """

    enabled: bool = True
    night_start_hour: int = 0          # 夜间区间 [start, end)
    night_end_hour: int = 7
    night_interval_seconds: float = 120.0
    day_interval_seconds: float = 0.0  # 0 = 使用 capture.interval_seconds
    motion_threshold: float = 0.01     # 变化像素占比阈值
    motion_interval_seconds: float = 5.0   # 高频窗口内的本地采集间隔
    motion_hold_seconds: float = 15.0      # 运动停止后保持高频的时长
    motion_commit_seconds: float = 15.0    # 高频窗口内提交 VLM 的最小间隔
    poll_seconds: float = 1.0              # 运动轮询间隔


@dataclass
class CaptureConfig:
    source: str = "replay"
    interval_seconds: float = 5.0
    auto_observe: bool = True          # 安装即用：真实摄像头在线后自动观察
    auto_observe_retry_seconds: float = 15.0
    esp32: Esp32Config = field(default_factory=Esp32Config)
    webcam: WebcamConfig = field(default_factory=WebcamConfig)
    esp32_serial: Esp32SerialConfig = field(default_factory=Esp32SerialConfig)
    cadence: CadenceConfig = field(default_factory=CadenceConfig)
    replay: ReplayConfig = field(default_factory=ReplayConfig)
    # 本地隐私遮罩：仅对 ESP32 帧生效，归一化 [x1,y1,x2,y2]；遮罩区域在
    # 质量评估/检测/入库之前直接涂黑，避免手/人体进入存储和模型。
    privacy_masks: list[list[float]] = field(default_factory=list)


@dataclass
class PrivacyConfig:
    """本地隐私门：检测人物/屏幕并纯黑遮挡；失败关闭，绝不把原图交给 VLM。"""

    enabled: bool = True
    fail_closed: bool = True
    detect_faces: bool = True
    detect_people: bool = True
    detect_screens: bool = True
    # On a bright desk the generic COCO detector confidently mistakes the lit
    # surface for a laptop/TV. Keep person/face/phone masking, but require an
    # explicit opt-in for laptop/TV classes (fixed device regions cover known screens).
    detect_laptop_screens: bool = True
    detect_tv_screens: bool = True
    sources: list[str] = field(default_factory=lambda: ["esp32", "webcam"])
    mask_padding: float = 0.02
    min_face_size: int = 24
    screen_min_area_ratio: float = 0.015
    screen_max_area_ratio: float = 0.45
    screen_brightness: float = 0.68
    # 旧链路的兼容字段；v8 Capture Engine 使用 retain_original。
    store_original: bool = True
    # v8 默认不长期保留原始未打码图。需要审计时才显式开启。
    retain_original: bool = False
    original_retention_days: int = 0  # 0 = 不保留；>0 = 到期清理
    use_yolo: bool = True
    yolo_model: str = "models/privacy_yolo26s.onnx"
    yolo_confidence: float = 0.35


@dataclass
class SuperresConfig:
    """真实 FSRCNN x2 超分；仅在图像质量需要时触发。"""

    enabled: bool = True
    min_edge: int = 1000
    blur_threshold: float = 100.0
    max_scale: int = 2
    jpeg_quality: int = 92


@dataclass
@dataclass
class RetentionConfig:
    """存储策略（用户 2026-12-09 定的规则）。

    * 完整画面：只保留最新一张（每台相机）；
    * 物品截图：长期保存；**每件物品的"第一张"永不删除**（首次记录的证据）；
    * 总容量上限：默认 20GB；超限时优先删最老的普通截图（不删第一张）；
    * 不删数据库记录（记录比图片重要，图片删了记录仍在）。
    """

    enabled: bool = True
    keep_days: int = 14          # 兼容旧字段：仅用于"普通截图"的年龄参考
    run_interval_seconds: float = 3600.0
    keep_latest_full_frames: int = 1   # 每台相机保留几张完整画面
    max_total_gb: float = 20.0         # 数据目录总容量上限（GB）
    protect_first_observation: bool = True  # 每件物品第一张截图永不删
    delete_old_rows: bool = False      # 默认不删数据库记录


@dataclass
class BackupConfig:
    """数据库每日备份（sqlite backup API，保留最近 N 份）。"""

    enabled: bool = True
    keep: int = 7
    dir: str = ""
    run_interval_seconds: float = 21600.0


@dataclass
class EmbeddingConfig:
    """轻量外观嵌入（MobileNetV2 ONNX，约 13MB；不使用 DINOv2/OWLv2）。

    * `enabled`：开启后为每条观察保存视觉指纹；
    * `link_threshold`：跨类别也判为"同一物品"的余弦阈值；
    * `score_weight`：身份评分里外观占比。
    """

    enabled: bool = False
    model_path: str = "models/mobilenet_v2.onnx"
    link_threshold: float = 0.82
    merge_threshold: float = 0.60
    score_weight: float = 0.20


@dataclass
class VoiceConfig:
    """语音交互（唤醒 + 提问）。

    * `vosk_model_dir`：Vosk 中文小模型目录（离线识别，约 42MB）；
    * `input_device`：arecord 设备名（留空用默认；Pi 上是 USB 相机的麦克风）；
    * `tts`：发音在哪做——`desktop` 表示由桌面端 speechSynthesis 朗读（当前方案）。
    """

    enabled: bool = False
    vosk_model_dir: str = "models/vosk-model-small-cn"
    input_device: str = ""
    wake_words: str = "芬迪,风笛,findy"
    use_grammar: bool = False  # 小模型词表不含"芬迪"，限语法会失效；默认自由识别
    tts: str = "desktop"


@dataclass
class VisionConfig:
    """模型职责：VLM 主识别；OWLv2/DINOv2 可选，不阻塞采集。"""

    primary: str = "vlm"
    auto_vlm_enabled: bool = False  # 需用户显式启用，避免持续云费用
    vlm_min_interval_seconds: float = 60.0
    scene_change_threshold: float = 0.12
    detector_mode: str = "optional"   # active | optional | shadow | deprecated
    embedder_mode: str = "optional"   # active | optional | shadow | deprecated
    vlm_max_detections: int = 40
    vlm_timeout_seconds: float = 90.0
    mock_vlm: bool = False
    vlm_accept_threshold: float = 0.72
    vlm_uncertain_threshold: float = 0.72
    vlm_match_margin: float = 0.04
    # v8：纯 VLM + Observation 身份候选参数。禁止用视觉相似度直接创建 Object。
    v2_unknown_confidence: float = 0.45
    v2_candidate_threshold: float = 0.62
    v2_auto_link_threshold: float = 0.82
    v2_match_margin: float = 0.08
    v2_max_candidates: int = 3
    v2_auto_link_existing: bool = True
    # 自动建物品（2026-12-05 用户决定）：识别置信度达标且没有同类物品时，
    # 直接用模型给的类别建 Object，不再要求人工逐个认领；已有同类物品则自动关联
    # （位置变化即"移动"）。默认关闭，显式开启后才产生自动记忆。
    # 变化区域裁剪识别（detail pass）：整图识别对小白物体不友好（实测漏掉白色耳机盒），
    # 先用本地变化检测找区域，裁剪放大后再单独识别。默认关闭。
    vlm_detail_enabled: bool = False
    vlm_detail_max_regions: int = 3
    vlm_detail_min_crop_px: int = 320
    vlm_detail_margin: float = 0.08  # 裁剪外扩比例：越小框越贴合
    # 离线补识别：断网时继续采集，恢复后自动补（限量限频，控制成本）
    retry_enabled: bool = True
    retry_interval_seconds: float = 300.0
    retry_max_per_run: int = 3
    # 离线兜底识别（MobileNetV2 粗分类）；默认关闭：桌面场景置信度偏低，宁可等云端
    local_fallback_enabled: bool = False
    local_model_path: str = "models/mobilenet_v2.onnx"
    local_labels_path: str = "models/mobilenet_v2_labels.json"
    local_min_confidence: float = 0.35
    v2_auto_create_enabled: bool = False
    v2_auto_create_threshold: float = 0.60
    v2_auto_link_same_category: bool = True
    v2_cloud_upload_authorized: bool = False


@dataclass
class ArchitectureConfig:
    """v8 架构开关；默认启用新链路，旧链路仅作为兼容/回归。"""

    enabled: bool = True
    auto_migrate: bool = False
    # 新前端只使用 /api/v2；旧写接口默认关闭，保留回归开关。
    # 默认 True 仅为既有测试/旧部署兼容；正式 v8 配置应显式设为 False。
    legacy_api_enabled: bool = True
    v2_vision_enabled: bool = True


@dataclass
class ProcessingConfig:
    workers: int = 1
    max_queue: int = 200
    max_attempts: int = 2
    history_concurrency: int = 1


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
    # 历史回溯（用户认领后）：视觉为主，文本只作辅助；中置信度不自动合并。
    history_auto_score: float = 0.86
    history_auto_embedding: float = 0.84
    history_candidate_score: float = 0.70
    history_match_margin: float = 0.04
    history_max_links: int = 100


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
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    superres: SuperresConfig = field(default_factory=SuperresConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    retention: RetentionConfig = field(default_factory=RetentionConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)
    architecture: ArchitectureConfig = field(default_factory=ArchitectureConfig)
    processing: ProcessingConfig = field(default_factory=ProcessingConfig)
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
            "privacy": {
                "enabled": self.privacy.enabled,
                "fail_closed": self.privacy.fail_closed,
                "sources": self.privacy.sources,
            },
            "superres": {
                "enabled": self.superres.enabled,
                "min_edge": self.superres.min_edge,
            },
            "vision": {
                "primary": self.vision.primary,
                "auto_vlm_enabled": self.vision.auto_vlm_enabled,
                "detector_mode": self.vision.detector_mode,
                "embedder_mode": self.vision.embedder_mode,
                "vlm_min_interval_seconds": self.vision.vlm_min_interval_seconds,
                "scene_change_threshold": self.vision.scene_change_threshold,
                "v2_auto_link_existing": self.vision.v2_auto_link_existing,
        "vlm_detail_enabled": self.vision.vlm_detail_enabled,
        "vlm_detail_max_regions": self.vision.vlm_detail_max_regions,
        "v2_auto_create_enabled": self.vision.v2_auto_create_enabled,
        "v2_auto_create_threshold": self.vision.v2_auto_create_threshold,
                "v2_cloud_upload_authorized": self.vision.v2_cloud_upload_authorized,
            },
            "architecture": {
                "enabled": self.architecture.enabled,
                "legacy_api_enabled": self.architecture.legacy_api_enabled,
                "v2_vision_enabled": self.architecture.v2_vision_enabled,
                "auto_migrate": self.architecture.auto_migrate,
            },
            "processing": {
                "workers": self.processing.workers,
                "max_queue": self.processing.max_queue,
            },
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
        privacy=_from_dict(PrivacyConfig, merged.get("privacy", {})),
        superres=_from_dict(SuperresConfig, merged.get("superres", {})),
        vision=_from_dict(VisionConfig, merged.get("vision", {})),
        architecture=_from_dict(ArchitectureConfig, merged.get("architecture", {})),
        embedding=_from_dict(EmbeddingConfig, merged.get("embedding", {})),
        voice=_from_dict(VoiceConfig, merged.get("voice", {})),
        retention=_from_dict(RetentionConfig, merged.get("retention", {})),
        backup=_from_dict(BackupConfig, merged.get("backup", {})),
        processing=_from_dict(ProcessingConfig, merged.get("processing", {})),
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
    if cfg.capture.source not in {"esp32", "webcam", "replay", "esp32_serial"}:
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
    if os.environ.get("FINDY_V8_MIGRATE"):
        cfg.architecture.auto_migrate = os.environ["FINDY_V8_MIGRATE"].strip().lower() in {"1", "true", "yes", "on"}
    if os.environ.get("FINDY_V2_CLOUD_AUTH"):
        cfg.vision.v2_cloud_upload_authorized = os.environ["FINDY_V2_CLOUD_AUTH"].strip().lower() in {"1", "true", "yes", "on"}
    return cfg