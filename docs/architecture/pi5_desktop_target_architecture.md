# Findy Pi 5 + Windows 桌面端目标架构设计（V1）

| 项 | 值 |
|---|---|
| 文档版本 | V1 — 设计冻结候选（2026-11-27） |
| 正式硬件主线 | Raspberry Pi 5 8GB + AI Kit（Hailo-8L 13 TOPS）+ 摄像头（CSI NoIR V2 IMX219 / 1080P USB UVC） |
| 代码基线 | 分支 `feature/product-identity-autonomy`，HEAD `161125f`；后端为 FastAPI + v8 链路 |
| 设备处置 | ESP32-S3-EYE 降级为**历史 M1 验证设备**，不再是正式架构依赖 |
| 本阶段边界 | **只做设计，不实施**：不改代码、不加依赖、不启服务、不写迁移脚本 |
| 配套文档 | 接口契约见 `docs/architecture/pi5_desktop_api_contract.md`；迁移审计见 `docs/architecture/findy_pi5_desktop_migration_audit.md` |

**证据标记**（全文统一）：`[C]` 当前仓库代码（附 `相对路径:行号`）；`[R]` 运行时/数据库/磁盘实测；`[V]` 外部官方资料（附 URL）；`[D]` 本设计新增/决策；`NOT VERIFIED` 未证实；`BLOCKED` 有数据或安全风险必须先解决；`AWAITING USER INPUT` 需用户提供素材或授权。

---

## 0. 结论摘要

1. Pi 是**唯一常驻核心**：采集、变化检测、事件管理、本地缓存、数据库、Edge API 全部在 Pi 上闭环；Windows 桌面端关闭或电脑关机不影响 Pi 运行 `[D]`。
2. 现有 v8 链的**采集→隐私→质量→落盘→入队**已经可用，但"变化检测"只有 160×90 帧差与三档节拍，没有参考帧、事件表、before/after `[C] tools/camera_daemon.py:115-182`、`findy/refactor/pipeline.py:280-445`。本设计新增 `change_events` 作为一等领域对象，把"每帧上传"改为"事件级上传"`[D]`。
3. 双图 VLM 能力**已实现但未接入**：`VlmRequest.image_bytes_b`、`VLM_PAIR_PROMPT`、`same_object/position_changed` 校验、pair benchmark 均存在 `[C] findy/vlm/providers.py:73-93,144-160,300-302,566-592`、`findy/vlm/pair_benchmark.py:1-9`、`tests/test_vlm_pair.py:50-76`。本设计直接复用为事件的 before/after 判定，不新造协议 `[D]`。
4. Windows 桌面端推荐 **Tauri 2 方案 A**（窗口直连 Pi 的 Web UI），`web/` 5,273 行前端与 10 个页面零改动；方案 B（前端打进包 + 远端 API）作为二期备选 `[D]`（依据 `[C] web/static/app.js:5256-5270` 的根相对轮询与 `[C] findy/api.py:470-483` 的静态页服务方式）。
5. 隐私红线不变：原图只在内存，落盘必打码，fail-closed `[C] findy/privacy.py:1-8,359-418`、`[C] findy/refactor/capture.py:86-127`。新增的参考帧与事件媒体同样只允许打码版本 `[D]`。
6. 需要 `user_version 8 → 9` 与 4 张新表 `[C] findy/db.py:61-146`、`[C] findy/schema.sql:1-719`；这属于数据迁移，**必须先备份**（`findy/backup.py:59-105`），否则 `BLOCKED`。

### 0.1 与既有审计的一处数值校正（以代码为准）

旧审计与本任务描述中的"夜间 120s / 白天 45s / 运动 3s"在当前代码里找不到对应默认值。实测默认值：

| 档位 | 代码真值 | 出处 |
|---|---|---|
| 夜间 | 120 s | `[C] findy/config.py:97` |
| 白天 | = `capture.interval_seconds`（当前 yaml 为 5 s） | `[C] findy/config.py:98`、`[C] config/findy.yaml:20` |
| 运动突发采样 | 5 s（`motion_interval_seconds`） | `[C] findy/config.py:100` |
| motion hold / commit | 15 s / 15 s | `[C] findy/config.py:101-102` |

"45 s / 3 s"可能来自历史运行配置或其它项目，**NOT VERIFIED**；本文档一律按代码默认值叙述。

---

## 1. 目标架构总览

```mermaid
flowchart TB
    subgraph EDGE["Edge Core（Raspberry Pi 5 8GB + AI Kit / 常驻）"]
        CAM["Camera Service<br/>Picamera2 CSI / V4L2 USB"]
        LVE["Local Vision Engine<br/>Hailo-8L YOLO"]
        CHG["Change Detection<br/>帧差 + 参考帧 + 检测差"]
        EVM["Event Manager<br/>change_events 状态机"]
        REF["Reference Frame Manager"]
        PRV["Privacy Processor<br/>fail-closed 打码"]
        KEY["Keyframe Selector<br/>before / after"]
        UPL["Upload Scheduler<br/>事件级 / 退避 / 预算"]
        DB[("Local Database<br/>SQLite WAL user_version 9")]
        API["Edge API<br/>/api/v2 + 配对鉴权"]
    end

    subgraph CLOUD["Cloud Intelligence（外部 VLM，按需付费）"]
        VLM["VLM Provider<br/>单图 / 双图 pair"]
    end

    subgraph BIZ["Business Core（派生与业务语义，可后置）"]
        OBS["Observation Engine"]
        IDN["Identity Engine<br/>候选/认领/合并"]
        OBJ["Object & Memory<br/>时间线/位置/移动"]
    end

    subgraph DESK["Desktop Client（Windows，可随时关闭）"]
        TAURI["Tauri 2 壳<br/>窗口/托盘/通知/自启/更新"]
        WEBUI["web/ 现有 10 页前端<br/>由 Pi 提供"]
    end

    CAM --> CHG
    CAM --> LVE
    CHG --> EVM
    REF --> CHG
    LVE --> CHG
    EVM --> KEY
    KEY --> PRV
    PRV --> DB
    EVM --> DB
    EVM --> UPL
    UPL -->|"仅打码图 + 用户授权"| VLM
    VLM --> OBS
    OBS --> IDN
    IDN --> OBJ
    OBS --> DB
    OBJ --> DB
    API --> DB
    TAURI --> WEBUI
    WEBUI -->|"HTTP 局域网"| API
    API -.->|"图片端点需鉴权"| DB
```

### 1.1 四个域的职责边界

| 域 | 运行位置 | 允许依赖 | 不允许 |
|---|---|---|---|
| Edge Core | Pi 5，systemd 常驻 | 本地摄像头、Hailo、SQLite、本地磁盘 | 依赖 Windows 在线；依赖公网可写 |
| Cloud Intelligence | 外部 VLM API（DeepSeek/Qwen 等，由 `findy/vlm/providers.py` 适配） | 仅上传**已打码**关键帧与提示词 | 接收原图、接收日志、接收整库 |
| Business Core | 逻辑上属于 Pi 进程内（可后续独立） | Observation/Object/Identity 表 | 反向决定"事件是否发生"（事件由 Edge 决定）`[D]` |
| Desktop Client | Windows，可随时关闭 | Pi 的 HTTP API、Tauri 原生能力 | 采集、CV、VLM、写库、持有唯一数据副本 |

### 1.2 不可回退的架构约束

1. **Pi 独立运行**：桌面端只是客户端；Pi 断网时事件仍入库、媒体仍落盘、Edge API 仍可局域网访问 `[D]`。
2. **Windows 桌面端不承担采集与算法**：不做取流、不做隐私、不做 VLM（Windows 侧 `findy/camera.py`、`tools/camera_daemon.py` 在 Pi 上退役）`[C] findy/camera.py:1-17`。
3. **不恢复 DINOv2/OWLv2**：v8 已把 detector/embedder 降为 optional/mock `[C] findy/api.py:197-215`、`[C] config/findy.yaml:35-49,89-90`；Pi 本地视觉只用 Hailo YOLO，语义识别仍交云端 VLM。
4. **管理面永不暴露公网**：默认 `127.0.0.1` `[C] findy/config.py:28]`，局域网访问必须带鉴权 `[D]`。

---

## 2. Edge Core 十个模块

统一约定：所有模块**同进程、多线程**，由 `python -m findy serve`（uvicorn 单进程）托管 `[C] findy/__main__.py:114-125`；SQLite 是唯一共享状态（WAL，单写多读）`[C] findy/schema.sql:1-3`；Pi 上**不做多进程拆分**（摄像头独占、单写者、部署成本）`[D]`。

### 2.1 Camera Service（新增 `findy/edge/camera_service.py`）

- **职责/边界**：打开 CSI（Picamera2）或 USB UVC（V4L2），持续产出帧；维护最新帧环形缓冲；只负责"拿到可信的一帧"，不做任何识别。
- **输入 → 输出**：`capture.source ∈ {picamera2, v4l2}`、分辨率、fps → `Frame(jpeg, meta: CaptureMeta)`，契约与现有一致 `[C] findy/sources.py:32-56`。
- **依赖 / 并发**：`picamera2`/`libcamera`（CSI）、`cv2.VideoCapture` V4L2（USB）`[V] https://github.com/raspberrypi/picamera2`；每相机 1 采集线程，发布深度 1–2 的最新帧（丢旧帧），变化检测与 Hailo 共享同一帧副本。
- **失败 / 状态**：`SourceError` → 指数退避重开（2 s→60 s）；连续 10 次读失败进入 `DEGRADED`（沿用现阈值 `[C] tools/camera_daemon.py:226-237`）；状态 `CLOSED→OPENING→STREAMING→DEGRADED→RECONNECTING`。
- **现状映射**：抽象契约已存在 `[C] findy/sources.py:32-56`；Windows 实现 `[C] findy/camera.py:361-507`、`[C] tools/camera_daemon.py:200-262` 退役。**CSI 不能 `cv2.VideoCapture`，必须 Picamera2** `[V]`（Bookworm 的 libcamera 栈不暴露传统 V4L2 节点）；双摄同时工作 `NOT VERIFIED`。

### 2.2 Local Vision Engine（新增 `findy/edge/local_vision.py`）

- **职责/边界**：在 Hailo-8L 上跑 YOLO HEF，产出隐私目标（person/cell phone/screen）与一般物体两类框，供隐私与变化判定；**不做身份、不建 Object**。
- **输入 → 输出**：帧 ndarray、模型版本、阈值 → `detections[{bbox_norm, category, score, source:"hailo"}]`。
- **依赖 / 并发**：HailoRT + `.hef`；降级走现有 ONNX CPU 路径 `[C] findy/privacy.py:70-88`（`models/privacy_yolo26s.onnx`）；单 worker 线程 + 深度 2 队列，队列满丢最旧帧，绝不反压采集。
- **失败 / 状态**：HEF 失败 → ONNX → 纯 OpenCV Haar/HOG/屏幕启发式 `[C] findy/privacy.py:207-327`，隐私链任何异常仍 fail-closed；状态 `MODEL_LOADING/READY/DEGRADED(onnx)/DEGRADED(heuristic)/UNAVAILABLE`。
- **现状映射**：隐私检测实现完整但**只有 CPU ONNX** `[C] findy/privacy.py:89-206`；Hailo 后端为新增 `[D]`。

### 2.3 Change Detection（新增 `findy/edge/change_detection.py`）

- **职责/边界**：三重门判定"是否值得成为事件"：①160×90 灰度帧差（快、省电）；②与参考帧的区域差异（SSIM/直方图/占用变化）；③Hailo 检测差（新增/消失/新增框）。输出候选变化与 `change_regions`。
- **输入 → 输出**：当前帧、`reference_frames` 当前基线、上一事件状态与冷却 → `ChangeSignal{score, regions[], kind ∈ {appear, disappear, move, occupancy}, evidence{}}`。
- **依赖 / 并发**：numpy/cv2、Reference Frame Manager、Local Vision Engine；1 线程，与采集同步（每帧一次，不调 VLM），只读 DB 取基线与冷却。
- **失败 / 状态**：缺参考帧 → 退化为纯帧差；任何异常 → **不产事件**（fail-quiet），绝不制造假事件；连续变化计数 `suspected_hits` 持久化在 `change_events`，断电不丢。
- **现状映射**：仅帧差与阈值 `[C] tools/camera_daemon.py:56-69,115-182`（160×90、像素阈值 22、score≥0.002）；v8 侧只有节拍 `[C] findy/refactor/pipeline.py:280-347`；`captures.phash` 在 v8 恒为 NULL `[C] findy/refactor/capture.py:162`。参考帧/区域差异为新增 `[D]`；旧链路平均哈希可参考 `[C] findy/continuous.py:373-391`。

### 2.4 Event Manager（新增 `findy/edge/event_manager.py` + `change_events`）

- **职责/边界**：事件状态机（§6）、去重 `dedupe_key`、冷却、重试计数、归档；写 `change_events` 并派发给 Keyframe/Upload。
- **输入 → 输出**：`ChangeSignal`、关键帧与上传回调 → 事件行 + 状态迁移审计（风格对齐 `identity_events` `[C] findy/schema.sql:613-626`）。
- **依赖 / 并发**：Local Database、Keyframe Selector、Upload Scheduler；**单线程 actor** 串行处理，状态迁移用 `UPDATE ... WHERE state=?` 的 CAS 语义。
- **失败 / 状态**：崩溃后 `queued/running` → `queued`（对齐现有 worker 恢复 `[C] findy/refactor/pipeline.py:188-193`）；每事件 `attempts/next_retry_at_utc/cooldown_until` 持久化。
- **现状映射**：无事件表（实测 43 表无 `change_events` `[R]`）；最接近的是 `vision_jobs`（`capture_id UNIQUE` + 状态枚举）`[C] findy/schema.sql:681-694`、`[C] findy/refactor/store.py:562-606`。

### 2.5 Reference Frame Manager（新增 `findy/edge/reference_frames.py` + `reference_frames`）

- **职责/边界**：维护每 `camera`（可细分 `region`）的"空桌面基线"（**打码后**低频快照）；按稳定度/时间衰减选优；禁止把移动物体纳入基线。
- **输入 → 输出**：打码帧、检测结果（判断是否"干净"）、时间 → `reference_frames` 行 + `/opt/findy/data/reference/...` 的 JPEG。
- **依赖 / 并发**：Local Database、磁盘、Privacy Processor；单写者，候选评估与替换在事件线程内完成，读多写少。
- **失败 / 状态**：写失败/磁盘满 → 保留旧基线并告警；基线 >7 天 → `stale`，变化检测退化并记 `degraded_reason`；状态 `candidate→active→superseded`，每相机最多 1 个 `active`。
- **现状映射**：**完全新增**；现有 capture 全程单帧、无参考帧概念 `[C] findy/refactor/capture.py:55-204` `[D]`。

### 2.6 Privacy Processor（复用 `findy/privacy.py`，迁移到 Pi 执行）

- **职责/边界**：人物/人脸/屏幕检测 → 纯黑遮挡；输出 `PrivacyResult`；fail-closed；原图绝不落盘。
- **输入 → 输出**：`PIL.Image`/ndarray、`source_kind` → `PrivacyResult{passed, image(已打码), regions[], methods[], status}` `[C] findy/privacy.py:40-58`。
- **依赖 / 并发**：OpenCV cascade/HOG、可选 ONNX/Hailo；进程内单例，模型 session 复用，无跨线程可变状态。
- **失败 / 状态**：任何 `errors` 且 `fail_closed=True` → `passed=False`，调用方涂黑并拒传 `[C] findy/privacy.py:409-418`、`[C] findy/refactor/capture.py:112-113`；无持久状态（仅模型加载态）。
- **现状映射**：**完整存在**，只需换运行位置与后端；`source_kind="esp32_serial"` 的设备证据分支在 Pi 主线不再使用 `[C] findy/refactor/capture.py:90-111`。

### 2.7 Keyframe Selector（新增 `findy/edge/keyframes.py`）

- **职责/边界**：在事件窗口候选帧中挑 before/after 各 1–2 张：优先清晰（Laplacian）、无遮挡、差异最大、时间最接近事件边界。
- **输入 → 输出**：窗口候选帧（RAM 环形缓冲 + 已落盘打码帧）、质量评估 → `before_capture_id/after_capture_id` + 每张质量分与选择理由。
- **依赖 / 并发**：`findy/imaging.py` 质量评估 `[C] findy/refactor/capture.py:115-122`；事件线程内同步执行（毫秒级小图计算）。
- **失败 / 状态**：挑不出 → `skipped(no_keyframe)`；只能挑 1 张 → 降级单图事件（`pair=false`，走现有单图路径 `[C] findy/refactor/vision.py:96-221`）；无持久状态，结果写事件行。
- **现状映射**：**新增**；现有只有"commit 一帧"`[C] findy/refactor/pipeline.py:325-347`。

### 2.8 Upload Scheduler（新增 `findy/edge/upload_scheduler.py`）

- **职责/边界**：事件级上传（不是帧级）：仅上传 confirmed 事件的**打码**关键帧；双图走 pair 协议；预算、限流、退避、域名白名单。
- **输入 → 输出**：确认事件 + 关键帧字节 + 上传授权状态 → VLM `Vision Result` 或失败原因；复用 `vision_jobs/vision_results`。
- **依赖 / 并发**：`findy/vlm/providers.py`、`findy/refactor/vision.py`、`vision_jobs`；单 worker（可配 1–2），`enqueue_vision_job` 已是 `INSERT OR IGNORE` 幂等 `[C] findy/refactor/store.py:562-572`。
- **失败 / 状态**：429/5xx 指数退避（1 m→2 m→5 m→15 m，上限 1 h）；预算超限 `BudgetExceededError` 直接 `failed(budget)` `[C] findy/vlm/providers.py:120-137`；未授权 → `skipped(cloud_upload_not_authorized)` `[C] findy/refactor/pipeline.py:62-71`；任务态 `queued/running/done/failed/skipped` `[C] findy/schema.sql:681-694`。
- **现状映射**：现有是"每 capture 一 job"`[C] findy/refactor/capture.py:180-192`；改为"每事件 1–2 帧一 job"为新增语义 `[D]`。

### 2.9 Local Database（复用 `findy/db.py` + `findy/schema.sql`）

- **职责/边界**：唯一事实源；43 表（实测 `[R]`）；WAL；`user_version=8`（目标 9）。
- **输入 → 输出**：全部模块的读写；`PRAGMA user_version` 是迁移锚点 `[C] findy/db.py:61-146`。
- **依赖 / 并发**：SQLite ≥ 3.37（Bookworm 自带，版本 `NOT VERIFIED`）；`sqlite3` 连接 + WAL，写事务短小，状态用 CAS 而非长事务。
- **失败 / 状态**：`integrity_check` 失败 → 拒绝启动并指引备份恢复 `[C] findy/backup.py:119-140`；状态即库版本 + WAL 文件。
- **现状映射**：现成；新增 4 表 + 版本升级为设计项 `[D]`（见 §4）。

### 2.10 Edge API（复用 `findy/refactor/api.py`，加鉴权层）

- **职责/边界**：对桌面/手机提供 `/api/v2/*`；读为主 + 少量写（claim/reject/service/pair）；**不暴露公网**。
- **输入 → 输出**：HTTP JSON / 图片二进制；现返回结构 `{"ok": bool, ...}` `[C] findy/refactor/api.py:70-76`。
- **依赖 / 并发**：FastAPI，`app.include_router(build_v2_router(...))` `[C] findy/api.py:314-315`；uvicorn 单进程 + 同步 handler 线程池，与 Edge 内部线程共享 DB（WAL + `busy_timeout`）。
- **失败 / 状态**：相机/上传不可用 → `503` + `Retry-After`；鉴权失败 `401`；降级集中在 `/api/v2/status`（`runtime.status()` `[C] findy/refactor/runtime.py:44-67`）。
- **现状映射**：**完整存在**但**无任何认证/CORS**（全仓无 `CORSMiddleware`、无 Bearer 校验中间件 `[C]` grep；`findy/devices.py:1-5` 明确"不是认证机制"）。鉴权为新增 `[D]`。

### 2.11 线程组合

采集 `findy-v8-capture` `[C] findy/refactor/pipeline.py:368`、VLM worker `findy-v8-vision` `[C] findy/refactor/pipeline.py:177`、uvicorn 主线程均已存在；新增 `findy-edge-change`（1/相机）、`findy-edge-hailo`（1）、`findy-edge-events`（1，全局串行）；Windows 取流监督线程 `findy-camera` `[C] findy/camera.py:174` 在 Pi 上退役。

---

## 3. 数据流

### 3.1 主链路（事件驱动）

```mermaid
sequenceDiagram
    autonumber
    participant CAM as Camera Service
    participant CHG as Change Detection
    participant EVM as Event Manager
    participant KEY as Keyframe Selector
    participant PRV as Privacy Processor
    participant DB as Local Database
    participant UPL as Upload Scheduler
    participant VLM as Cloud VLM
    participant BIZ as Observation/Identity/Object

    CAM->>CHG: Frame (raw, 仅 RAM)
    CHG->>CHG: 160x90 帧差 + 参考帧差异 + 检测差
    alt 分数未达阈值
        CHG-->>CAM: 丢弃（不落盘、不入库）
    else 达到 suspected
        CHG->>EVM: ChangeSignal + regions
        EVM->>DB: INSERT change_events(state=suspected)
        EVM->>EVM: 冷却/去重判定（dedupe_key）
        EVM->>KEY: 请求窗口关键帧（继续观测 N 秒）
        CAM->>KEY: 窗口内候选帧（RAM）
        KEY->>EVM: before/after 选择结果
        EVM->>PRV: 对选中帧打码
        PRV-->>EVM: masked JPEG + privacy metadata
        EVM->>DB: 落盘 masked 图 + 更新 state=confirmed/queued
        EVM->>UPL: 入队（仅当用户已授权上传）
        UPL->>VLM: 双图 pair（image_bytes_a + image_bytes_b）
        VLM-->>UPL: JSON（detections / same_object / position_changed）
        UPL->>DB: vision_results + state=uploaded
        DB->>BIZ: 生成 Observation
        BIZ->>DB: identity_candidates / objects / object_moves
    end
```

### 3.2 与现有 v8 链的差异

| 环节 | 现状 | 目标 | 迁移动作 |
|---|---|---|---|
| 触发 | 固定节拍（夜间 120 s / 白天 base / 运动 15 s commit）`[C] findy/refactor/pipeline.py:280-445` | 帧差 + 参考帧 + 检测差三合一 | 新增 Change Detection，节拍降为兜底 |
| 落盘 | 每帧打码后立即落盘 `[C] findy/refactor/capture.py:124-127` | 仅事件关键帧落盘；非事件帧只在 RAM | 采集层增加"仅内存"路径 |
| 队列 | 每 capture 一 job `[C] findy/refactor/capture.py:180-192` | 每事件一 job（含 before/after） | `change_events` 关联 1–2 capture |
| 云端 | 单图 `VISION_PROMPT` `[C] findy/refactor/vision.py:19-70` | 双图 `VLM_PAIR_PROMPT` + 单图兜底 | `image_bytes_b` 接入（能力已有）`[C] findy/vlm/providers.py:154,576-583` |
| 证据 | 无 before/after | `change_regions` + 两帧对比 | 新表新字段 |

---

## 4. 数据库归属

### 4.1 表归属（实测 43 表 `[R]`）

| 归属 | 表 | 处理 |
|---|---|---|
| **Pi 权威（必须保留）** | `captures`、`observations`、`objects`、`identity_candidates`、`claims`、`identity_events`、`object_moves`、`vision_results`、`vision_jobs`、`cameras`、`regions`、`devices`、`meta`、`architecture_meta`、`migration_runs`、`legacy_id_map` | 原地保留，`user_version 8→9` |
| **Pi 派生（读时计算，可重建）** | 对象摘要、今日汇总、时间线、`objects.first/last_observation_uid` | 保持"读时计算"，不建物化表 `[C] findy/refactor/memory.py:75-116` |
| **Pi 缓存/有损** | `position_samples`、`memory_events`、`user_logs`、`memory_storage_config` | 保留；位置模型改由 `position_estimates` 承担，`position_samples` 降为学习样本 `[C] findy/position_memory.py:175-213` |
| **历史/只读（不删不写）** | `tracks`、`detections`、`link_candidates`、`pending_links`、`track_events`、`track_views`、`vlm_observations`、`history_batches`、`history_batch_items`、`acceptance_runs`、`acceptance_events`、`query_log`、`feedback`、`capture_tasks`、`processing_jobs`、`ai_habit_inferences`、`observation_opportunities`、`lifecycle_events`、`object_tracks`、`observation_tracks`、`object_classes`、`aliases`、`cloud_outbox` | 不迁移、不删除、不参与 v9 写入；备份照旧包含 |
| **新增 4 表** | `change_events`、`reference_frames`、`observation_embeddings`、`position_estimates` | 见 §4.2 |

> 派生表判定标准：删除后能由权威表 O(n) 重建且不承担审计责任。`identity_events` 属审计，**不得**当派生表清理 `[C] findy/schema.sql:613-626`。

### 4.2 新增四表的设计意图（只写归属与关系，不写完整 DDL）

```mermaid
erDiagram
    captures ||--o{ change_events : "before/after"
    change_events ||--o{ observations : "VLM 产出"
    observations ||--o| observation_embeddings : "1:1 去重特征"
    observations }o--|| objects : "身份链接"
    objects ||--o{ position_estimates : "位置证据"
    cameras ||--o{ reference_frames : "基线"
    regions ||--o{ reference_frames : "分区基线"
```

| 表 | 归属 | 意图 | 关键关系/约束 |
|---|---|---|---|
| `change_events` | **Pi 权威**（事件唯一事实） | 把"变化"变成可追踪对象：状态、去重、重试、before/after 证据、隐私与上传审计 | `event_id` 全局唯一；`dedupe_key` 在活动态唯一（部分索引）；`before/after_capture_id → captures.id`；`camera_id → cameras.id` |
| `reference_frames` | **Pi 权威**（可重建但需审计） | 每相机/区域空桌面基线；只存打码图；`active` 唯一 | `camera_id → cameras.id`；`superseded_by` 自引用；`masked=1` 强制 |
| `observation_embeddings` | **Pi 派生**（可重建） | 事件去重与"疑似同一物"辅助：颜色直方图/phash/Hailo 特征。**明确不用 DINOv2/OWLv2** | `observation_uid → observations` 1:1；`kind ∈ colorhist/phash/hailo`；`model_version` 记录来源 |
| `position_estimates` | **Pi 派生**（最新一条为准） | 结构化位置证据：`region + confidence + source`，替代"从 bbox 猜位置" | `object_uid → objects`；`region_id → regions`；按 `observed_at_utc DESC` 取最新；`superseded_at` 支持纠错 |

### 4.3 迁移与版本

- `PRAGMA user_version` 8 → 9；迁移只做**加表 + 加索引 + 加列**，不改既有列语义 `[C] findy/db.py:145`。
- 迁移前必须 `findy/backup.py create`（在线 SQLite backup + manifest + sha256）`[C] findy/backup.py:59-105`；恢复必须显式 `confirm=True` `[C] findy/backup.py:143-174`。
- 回滚：保留 `findy_before_v9_*.sqlite`；v9 代码对 8 库只读启动并提示迁移（不静默升降级）。
- 风险：现库 120.58 MiB / captures 30,081 / observations 2,214 `[R]`，加表本身很小；**真正风险在媒体搬迁**（§5.3），`BLOCKED` 直到备份验证通过。

---

## 5. 媒体存储路径规划

### 5.1 目录布局（Pi）

```
/opt/findy/
├── app/                     # 代码（只读）
├── venv/                    # Python 3.11（--system-site-packages 复用 apt 的 picamera2）
└── data/                    # 唯一可写数据根（FINDY_DATA_DIR）
    ├── db/findy.sqlite      # + -wal / -shm
    ├── images/YYYY/MM/DD/   # 打码后的规范帧（captures.file_path）
    ├── crops/<dir>/dNN.jpg  # 打码后裁剪（observations.image_path）
    ├── originals/           # 默认不创建；仅调试临时保留，7 天强制清理
    ├── reference/<camera>/  # 参考帧（必打码）
    ├── events/<event_id>/   # before.jpg / after.jpg（硬链接或副本）
    ├── memory_fifo/         # 位置学习 ROI（沿用 FIFO 所有权模型）
    ├── user_logs/           # 用户内容，永不参与 FIFO
    ├── backups/             # findy_backup_*（含 manifest.json）
    └── tmp/                 # 与 events 同盘，避免跨设备 rename
```

- 现状路径来自配置：`data`、`data/images`、`data/crops`、`data/findy.sqlite` `[C] findy/config.py:21-30`、`[C] config/findy.yaml:2-9`；`ensure_dirs()` 只建三个目录 + DB 父目录 `[C] findy/config.py:387-390`。Pi 上整体重定位到 `/opt/findy/data`，代码零改动（路径可配置）。
- `originals` 由 `retain_original` 控制，默认 `False` `[C] findy/config.py:145`、`[C] config/findy.yaml:61`，落盘逻辑见 `[C] findy/refactor/capture.py:76-84`。

### 5.2 硬规则

1. **原图只驻留内存**：raw 帧只在采集线程与变化检测之间传递，函数返回即释放；不写文件、不进日志、不上传 `[D]`。
2. **落盘必打码**：任何写盘路径都必须在 `PrivacyProcessor` 之后；`privacy_status != passed` 只允许写全黑占位或丢弃 `[C] findy/privacy.py:409-418`、`[C] findy/refactor/capture.py:112-127`。
3. **增强图再校验**：超分后必须二次隐私校验 `[C] findy/refactor/capture.py:244-283`；上传用 `enhanced_path` 或原打码图，两者都已过校验。
4. **参考帧也打码**：参考帧只是"更低频的桌面照"，隐私等级与事件帧相同 `[D]`。
5. **备份不含大图**：`findy/backup.py` 只含 DB + `user_logs` + `object_covers` + `memory_fifo` `[C] findy/backup.py:25`；事件媒体不进备份，靠容量与轮转管理。
6. **权限**：`/opt/findy/data` 0700、属主 `findy:findy`；Edge API 只通过鉴权后的图片端点读文件 `[C] findy/refactor/api.py:242-274`。

### 5.3 容量估算（基于实测均值）

| 项 | 实测 `[R]` | 推算 |
|---|---|---|
| `images/` | 1,026.06 MiB / 9,218 文件 → **116.7 KB/张** | 事件帧 1080p q90 按 250–400 KB 计 |
| `crops/` | 29.53 MiB / 2,216 文件 → **13.6 KB/张** | 每事件 1–5 crop ≈ 70 KB |
| `originals/` | 511.07 MiB / 5,944 文件 → **88 KB/张** | 默认关闭后归零 |
| 媒体总量 | **3.47 GiB**（含 `long_observe` 1.90 GiB / 48,397 文件） | 迁移时 `long_observe` 属实验数据，不带入正式库 |
| 数据库 | 126,435,328 B = **120.58 MiB**，43 表，`user_version=8` | 事件表每年约 +50–150 MB |

按 **40 事件/天、每事件 2 帧 + 3 crop**：`40×(2×350KB + 3×15KB) ≈ 30 MB/天 ≈ 11 GB/年`；参考帧 2 相机 × 2 张 × 300 KB ≈ 1.2 MB（滚动 7 天，可忽略）。
→ 128 GB SSD：系统 8 GB + DB 1 GB/年 + 媒体 11 GB/年 + 备份 5×0.2 GB ≈ **3 年余量充足**；32 GB SD 卡**不够且写入寿命差**（建议 USB SSD，`BLOCKED` 直到采购确认）。

### 5.4 轮转与配额

| 顺序 | 对象 | 策略 | 依据 |
|---|---|---|---|
| 1 | `reference/` | 保留 7 天或每相机 20 张 | 基线有效期 |
| 2 | `originals/` | ≤7 天；默认目录不存在 | `original_retention_days=0` `[C] findy/config.py:146` |
| 3 | `events/` 中 `skipped/failed` | 30 天 | 无业务价值，仅排障 |
| 4 | `events/` 中 `archived` | 90 天 | 归档即降级 |
| 5 | `images/crops` 无事件引用 | 30 天 | 孤儿清理 |
| 6 | 总量配额 | 默认 40 GB；>90% 告警，>100% 按上表从旧到新 FIFO | 对齐现有 FIFO `[C] findy/position_memory.py:175-213` |

**保护区**（永不自动删除）：`objects.cover_path`、`user_logs`、`claims` 关联证据、`identity_events` 引用的观测图、备份目录 `[C] findy/schema.sql:600-611`、`[C] findy/user_logs.py:1-5`。

---

## 6. 事件状态机

```mermaid
stateDiagram-v2
    [*] --> suspected : 变化分数 ≥ suspect_threshold 且冷却已过
    suspected --> skipped : 去重命中(dedupe_key)/低于确认阈值
    suspected --> confirming : 窗口内再次命中(hits ≥ 2)
    confirming --> suspected : 窗口内未再命中（回退等待）
    confirming --> confirmed : 运动停止(hold 15s)或窗口到期
    confirmed --> queued : 关键帧选定 + 隐私通过 + 已授权上传
    confirmed --> skipped : 无关键帧 / 隐私失败 / 未授权上传
    queued --> uploaded : VLM 成功且 schema 合法
    queued --> failed : 重试耗尽 / 预算拒绝 / schema 持续非法
    failed --> queued : 手动 retry 或退避到点
    uploaded --> archived : 保留期到或用户归档
    failed --> archived : 保留期到
    skipped --> archived : 保留期到
    archived --> [*]
```

### 6.1 去重（dedupe_key）

- 计算：`sha256(camera_id | region_name | change_kind | floor(ts / cooldown_seconds) | before_phash[:8])`，落 16 位前缀可读形式。
- 约束：`change_events(dedupe_key)` 在**活动态**（`suspected/confirming/confirmed/queued/uploaded`）唯一（部分索引），并发/重放不产生双事件。
- 语义：命中活动态 → 只更新 `last_hit_at_utc` 与 `hits`，返回同一 `event_id`（幂等），不新建。

### 6.2 冷却（cooldown）

- 同 `camera_id + region_name` 默认 **60 s**（可配）；与运动 hold 15 s 不冲突（hold 是采样窗口，冷却是事件节流）`[C] findy/config.py:101`。
- 高优先级 `appear/disappear` 可突破冷却一次/5 分钟；突破必须写审计（`trigger_reason=cooldown_override`）。

### 6.3 重试

- `attempts ≤ 2`（与 `processing.max_attempts: 2` 对齐 `[C] config/findy.yaml:110`、`[C] findy/refactor/pipeline.py:203-208`）。
- 退避：`next_retry_at_utc = now + 60s × 2^(attempts-1)`，上限 1 h；`429` 遵从 `Retry-After`。
- 不可重试：`cloud_upload_not_authorized`、`privacy_failed`、`no_keyframe`、`budget_exceeded` → 直接终态，等人工动作。

---

## 7. 错误恢复

| 故障 | 检测方式 | 降级行为 | 恢复动作 |
|---|---|---|---|
| **相机断连/黑帧** | 连续读失败计数（现阈值 10 `[C] tools/camera_daemon.py:226-237`）+ Picamera2 异常 | 停止新事件；`service.state=DEGRADED`；已有队列照常上传；API 返回 `503 camera_offline` | 指数退避重开（2 s→60 s）；成功后校验分辨率/帧龄；写审计事件 |
| **磁盘满** | 每 30 s `statvfs` + `ENOSPC` | 停止落盘新事件（标 `skipped(disk_full)`，仅保留 DB 元数据）；不删保护区 | 触发 §5.4 轮转；空间 >10% 恢复；仍满则告警并拒绝上传新事件 |
| **网络断/VLM 不可达** | HTTP 超时（默认 90 s `[C] findy/config.py:174`）/ DNS 失败 | 事件停留 `queued` 或 `failed(retryable)`；Pi 功能不受影响 | 退避重试至 1 h 上限；恢复后按 FIFO 补传，限 5 次/分钟防雪崩 |
| **VLM 返回非法 schema** | `validate_vlm_payload`/`VisionResultV2` 校验失败 `[C] findy/vlm/providers.py:238-312`、`[C] findy/refactor/models.py:61-93` | 记 `schema_invalid`，不伪造 payload `[C] findy/refactor/vision.py:183-193` | 重试 ≤2 次；仍失败 → `failed`，保留 `raw_text` 供离线分析 |
| **进程崩溃** | systemd `Restart=always` + 启动自检 | 重启后事件/任务从 DB 恢复；`uploading/running` → `queued` `[C] findy/refactor/pipeline.py:188-193` | 启动 `quick_check`；孤儿媒体扫描（DB 有行无文件 → `media_missing`） |
| **断电/非正常关机** | 启动时间戳 + WAL 未提交页 | SQLite WAL 自动回滚；未完成事件保持原状态 | 启动跑 `PRAGMA quick_check`；建议加 UPS（`AWAITING USER INPUT`：是否采购） |
| **Hailo 掉线** | HailoRT 初始化/推理异常 | 降级 ONNX CPU（功耗/时延上升），隐私仍 fail-closed | 每 60 s 重初始化；连续失败 10 次 → 仅 OpenCV 启发式并告警 |
| **配对码被爆破** | 失败计数（5 次/码，3 码/小时/IP） | 暂停配对 15 分钟 | 仅允许 loopback 生成新码；审计写库 |

---

## 8. 部署形态

### 8.1 systemd 单元

| 单元 | 类型 | 关键配置 | 说明 |
|---|---|---|---|
| `findy-edge.service` | simple | `User=findy`、`WorkingDirectory=/opt/findy/app`、`ExecStart=/opt/findy/venv/bin/python -m findy serve --host 0.0.0.0 --port 8765`、`Restart=always`、`RestartSec=3`、`WatchdogSec=60`、`Environment=FINDY_DATA_DIR=/opt/findy/data` | 单进程托管全部 Edge Core 模块 `[C] findy/__main__.py:114-125` |
| `findy-edge-watchdog.timer` | timer | 每 30 s `curl -fsS http://127.0.0.1:8765/api/v2/health`，连续 3 次失败即 `systemctl restart` | 补 Python 未接 `sd_notify` 的缺口 |
| `findy-media-rotate.timer` | timer | 每小时执行 §5.4 轮转 | 新增脚本（本期不实现） |
| `findy-backup.timer` | timer | 每日 `python -m findy.backup create`；保留 5 份 | 现成 `[C] findy/backup.py:212-250` |
| `findy-pair.service`（oneshot） | oneshot | `findy-edge pair`：生成 6 位配对码并写 journal/本地屏 | 取代"任何人可生成码" |

加固建议：`NoNewPrivileges=yes`、`ProtectSystem=strict`、`ProtectHome=yes`、`PrivateTmp=yes`、`ReadWritePaths=/opt/findy/data`、`SupplementaryGroups=video`（CSI 需要）。
监听地址取舍：默认 `127.0.0.1` `[C] findy/config.py:28`；桌面端方案 A 必须局域网可达，因此 **0.0.0.0 + 强制鉴权**，防火墙只放行家庭网段（`ufw allow from 192.168.0.0/16 to any port 8765`）`[D]`。

### 8.2 Python 版本与依赖锁定

- **推荐 3.11**：Pi OS Bookworm 的系统 Python 是 3.11（`[V] https://packages.debian.org/bookworm/python3.11`），Picamera2 以 apt 包面向系统 Python 构建，venv 需 `--system-site-packages` 复用；`onnxruntime`/`opencv` 的 arm64 cp311 wheel 齐全。
- 3.13 仅在 Trixie 之后考虑：项目 Windows 侧同时存在 3.11 与 3.14，且 `cv2` 在 3.14 下打不开 DirectShow 是既有事实 `[C] findy/camera.py:1-17`、`[C] tools/camera_daemon.py:1-8`；Pi 上不重复踩坑，**固定 3.11**。
- 现有 `requirements.txt` 只有下界 `[C] requirements.txt:1-18`；Pi 上需**带哈希的锁文件**（pip-tools/uv 生成），`pip install --require-hashes`；禁用 `torch/transformers`（已移除，理由见 `[C] requirements.txt:1-3`）；额外 apt 依赖 `picamera2`、`hailort`/`hailo-platform-tools` `[V]`。离线部署用 `pip download --platform manylinux_2_28_aarch64` 预取 wheel。

### 8.3 日志与看门狗

- `StandardOutput/StandardError=journal`；现状 `uvicorn access_log=False` `[C] findy/__main__.py:124`，局域网部署建议开启 access log 但脱敏 token。
- 结构化字段：`ts, level, module, event_id, capture_id, camera_id, error_code`；`print` 仅限 CLI。
- 三层看门狗：systemd `WatchdogSec`、timer 探活、`/api/v2/health` 内含 `capture_age_s / db_ok / disk_free_pct`。
- 崩溃转储：`systemd-coredump` 默认开启；**不在 Pi 保存完整 raw 帧转储**（隐私）。

---

## 9. Windows 桌面端（Tauri 2）

### 9.1 两种方案

| 维度 | 方案 A：窗口直连 Pi Web UI | 方案 B：前端打进包 + 远端 API |
|---|---|---|
| 实现 | Tauri 窗口 `WebviewUrl::External("http://pi:8765/")` | `web/` 打包进 `distDir`，`API_BASE` 指向 Pi |
| 前端改动 | **0 行**（页面与 `/api/v2/*` 均由 Pi 提供）`[C] web/static/app.js:5256-5270` 根相对路径天然正确 | 需为 5,273 行 `app.js` 与 10 页引入可配置 base（现全为字面量 `/api/...`，无 `API_BASE`） |
| 认证 | 配对后 Pi 下发 HttpOnly Cookie（同源自动携带）或壳注入 Bearer | 必须跨源 Bearer + Pi 开 CORS（当前**无 CORS** `[C]`） |
| 离线 | 无壳即不可用（页面在 Pi） | 壳可打开，但无数据即无意义 |
| UI 版本 | 与 Pi 同步升级（原子） | 壳与 Pi 版本可漂移，需兼容矩阵 |
| 安全面 | 远端页面**默认无 IPC 权限**（不匹配 capability 则完全无 IPC）`[V] https://v2.tauri.app/reference/acl/capability/` | 本地页面有 IPC，需严格 capability + CSP |
| 工作量（估） | 9–15 人日（壳/托盘/配对/更新） | +4–6 人日（改造前端 + CORS + 双版本测试） |
| 结论 | ✅ **一期推荐** | 二期备选（需离线壳或多 Pi 管理时） |

### 9.2 推荐与依据

**方案 A**。三条硬事实：①现有前端是纯静态 MPA、根相对 URL，由 Pi 的 FastAPI `FileResponse` 提供 `[C] findy/api.py:470-509`；②全仓无 Tauri/Electron 痕迹，壳是新增最小面 `[C]` grep；③方案 B 需要跨源改造，而当前 API 明确无 CORS、无认证 `[C] findy/api.py:271-294`，改造面更大。

### 9.3 配对、发现、断连、托盘

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant D as Tauri 桌面端
    participant P as Pi Edge API
    participant S as systemd/journal

    U->>P: 在 Pi 上执行 findy-edge pair（本地）
    P->>S: 显示 6 位配对码（TTL 300 s，单次）
    U->>D: 打开桌面端 → 输入码
    D->>P: POST /api/v2/device/pair/claim {code, client_name, client_pubkey}
    P-->>D: 200 {device_token, token_id, expires_at} + Set-Cookie(HttpOnly, SameSite=Strict)
    D->>D: token 存 Windows DPAPI/凭据管理器
    D->>P: GET /api/v2/health（Bearer）
    P-->>D: {ok, architecture, schema_version, capture_age_s}
    Note over D,P: 断连时窗口显示离线页 + 托盘变灰，30 s 指数退避重连
```

- **发现**：Pi 上 `avahi-daemon` 广播 `_findy._tcp`（端口 + `schema_version` TXT）；桌面用 `mdns-sd` crate 发现，失败则手输 IP（`NOT VERIFIED`：Pi OS Lite 是否默认装 avahi，需实测 `BLOCKED`）。
- **托盘/通知/自启/更新**：Tauri 2 原生能力——`tray-icon` feature `[V] https://v2.tauri.app/learn/system-tray/`、`autostart`/`notification`/`updater`（需签名）/`single-instance` `[V] https://v2.tauri.app/plugin/`。
- **断连恢复**：窗口 load 失败 → 展示内置离线页（本地 asset），每 30 s 探活，恢复后 `window.location.reload()`；事件通知由轮询 `/api/v2/events?state=confirmed&since=...` 产生（现状无 WebSocket）`[C] findy/refactor/api.py:169-187`。
- **凭据**：`tauri-plugin-stronghold` 或 `keyring`（DPAPI）；不得写入配置文件或日志。CSP 由 Pi 侧重远端页面、壳只对离线页生效。

### 9.4 桌面端明确不承担

采集、隐私处理、变化检测、关键帧选择、VLM 调用、SQLite 写入、事件状态机、备份。桌面端只做：窗口呈现、系统托盘、通知、自启、自动更新、配对与令牌保存。

---

## 10. 安全边界

| 边界 | 规则 | 现状 |
|---|---|---|
| 网络暴露 | Edge API 默认仅 loopback；局域网需显式开启 + 鉴权；**禁止**端口映射/UPnP/公网反代 | 默认 `127.0.0.1` `[C] findy/config.py:28`；无鉴权 `[C] findy/api.py:271-294` |
| 认证 | 6 位配对码（TTL 300 s、单次、限速）→ 长期 `device_token`（HMAC-SHA256，服务端只存哈希）；`/api/v2/*` 与图片端点全部校验 | **新增**（`findy/devices.py:1-5` 明确非认证） |
| 旧写接口 | 保留 410 语义；补齐未覆盖前缀（`POST /api/objects` `[C] findy/api.py:1290` 不在中间件前缀表 `[C] findy/api.py:277-284` 内） | **不完整**，需补齐 |
| 传输 | 家域网默认 HTTP + 令牌；跨网/远程用 WireGuard/Tailscale（推荐）或自签 TLS；不自建 CA 分发 | 无 TLS |
| 上传白名单 | 只允许"已打码 + 用户显式授权 + VLM 域名白名单"；禁止日志/DB/原始帧；provider 端点固定 `[C] findy/vlm/providers.py:548-559` | 授权开关已存在 `[C] findy/config.py:186`、`[C] findy/refactor/api.py:154-167` |
| 令牌/密钥 | VLM `api_key` 现存 `data/vlm_providers.json`（`[C] findy/vlm_ui.py:100-140`）；Pi 上改为 `EnvironmentFile`（600） | 明文落盘风险，`BLOCKED`（迁移时必须改） |
| 浏览器侧 | 同源 Cookie + `SameSite=Strict`；写接口校验 `Origin`；不开 CORS | 无 CORS（保持关闭） |
| 审计 | 配对、授权变更、事件重试、归档写审计事件 | 部分（`identity_events`）`[C] findy/schema.sql:613-626` |

---

## 11. 本阶段不实施（明确边界）

1. 不写 `findy/edge/*` 任何代码、不建表、不改 `schema.sql`、不升 `user_version`。
2. 不写 Tauri 工程（`src-tauri/`、`tauri.conf.json`、capabilities、图标打包）。
3. 不改 `web/`（方案 B 的 API base 改造不在本期）。
4. 不安装 `picamera2`/`hailort`，不在 Pi 上跑任何标定；不采购/接线。
5. 不切换默认采集源（`config/findy.yaml:15` 仍为 `replay`），不动线上 `data/findy.sqlite`。
6. 不做真实 VLM 计费实验（`findy/vlm/pair_benchmark.py:1-9` 的 dry-run 语义保持）。
7. 不做 ESP32-S3 相关删除（仅降级声明，避免破坏历史证据链）。

---

## 12. 未决项与风险

| # | 项 | 等级 | 处置 |
|---|---|---|---|
| 1 | CSI 与 USB **双摄同时**工作 | `NOT VERIFIED` | 需 R1 实测；失败则单摄 + 定期切换 |
| 2 | 参考帧策略参数（阈值/更新条件） | 待标定 | 需真实桌面 7 天数据（`AWAITING USER INPUT`：采集窗口与同意） |
| 3 | Hailo HEF 模型来源与许可 | `AWAITING USER INPUT` | 需确认可用 YOLO HEF 及商用许可 |
| 4 | AI Kit 供货 | 风险 | 官方页面标注该套件 "no longer in production" `[V] https://www.raspberrypi.com/products/ai-kit/`；需确认替代（AI HAT+）与散热/引脚兼容 |
| 5 | 媒体从 Windows 迁到 Pi | `BLOCKED` | 3.47 GiB 媒体 + 120.58 MiB 库；须先备份 + `verify` 校验再搬 |
| 6 | VLM 密钥明文存储 | `BLOCKED` | 迁移 Pi 时必须改环境变量注入 |
| 7 | 配对码分发介质 | 待定 | 无屏 Pi 需确定本地显示方式（HDMI/串口/journal）`AWAITING USER INPUT` |
| 8 | `long_observe` 1.90 GiB 实验数据归属 | 待定 | 不进正式库；归档或删除需用户确认 |
| 9 | 43 表中历史表是否清理 | 低 | 本期不清理，仅停止写入；清理需单独迁移评审 |
| 10 | 断电保护（UPS） | 中 | `AWAITING USER INPUT`：是否采购 |

---

## 附：外部资料

- Picamera2（libcamera 的 Python 绑定）：https://github.com/raspberrypi/picamera2 `[V]`
- Raspberry Pi 相机软件文档（libcamera 栈）：https://www.raspberrypi.com/documentation/computers/camera_software.html `[V]`（该站点对自动抓取返回 403，引用其公开内容）
- Raspberry Pi AI Kit（Hailo-8L，13 TOPS，PCIe 2.0）：https://www.raspberrypi.com/products/ai-kit/ `[V]`
- Raspberry Pi 5 规格（8GB LPDDR4X、PCIe 2.0 x1、双 4-lane MIPI）：https://www.raspberrypi.com/products/raspberry-pi-5/ `[V]`
- Raspberry Pi OS Bookworm 的 Python 3.11：https://packages.debian.org/bookworm/python3.11 `[V]`
- Tauri 2 系统托盘：https://v2.tauri.app/learn/system-tray/ `[V]`；Capability/远程 URL 与 IPC 边界：https://v2.tauri.app/reference/acl/capability/ `[V]`；插件（autostart/notification/updater/single-instance）：https://v2.tauri.app/plugin/ `[V]`