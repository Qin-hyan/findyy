# Findy 新一代架构升级：现状审计与迁移方案设计

> 报告版本：v1.0（审计轮，不含实施）
> 审计时间：2026-11-27（Asia/Shanghai）
> 审计对象：`D:\Findyy` 工作区（分支 `feature/product-identity-autonomy`，HEAD `161125f561f4653d4fbf3bad4a104d79b7843d40`，2026-11-22 20:29 +0800）
> 审计方式：只读代码阅读 + Git 状态检查 + 只读 SQLite 查询 + 运行中服务只读 GET + 文档交叉核对
> 约束遵守：本轮**未修改任何源代码、数据库、运行配置、固件**，未安装依赖，未重启服务，未提交 Git。唯一新增文件为本报告。

## 证据标记约定

| 标记 | 含义 |
|---|---|
| `[C]` | 直接确认：本轮读到的当前工作区代码/配置（附 `路径:行号`） |
| `[R]` | 运行实测：本轮只读查询数据库、只读调用本机运行中服务、只读文件统计 |
| `[H]` | 历史证据：来自仓库内历史文档/证据文件，未在本轮重跑，可信度按文档自述 |
| `[V]` | 厂商/官方资料：经 web 检索到的一手规格页（附 URL），非本机实测 |
| `NOT VERIFIED` | 无法在当前环境确认，必须后续实测/用户确认；不得当作事实使用 |

---

## 0. 执行摘要（先给结论）

### 0.1 一句话判断

Findy 不是一个"需要重写"的项目，而是一个**业务内核已经成型、运行形态仍是"Windows 单机 + ESP32 采集"**的项目。迁移到"Pi5 独立边缘 + Windows 桌面客户端"在技术上成立，但真正的难点**不在算法，而在三处结构性缺陷**：

1. **采集层与 Windows 深度绑死**：当前唯一真实运行链路 = USB 相机 → `tools/camera_daemon.py`（ DirectShow/OpenCV）→ PC 串口 → ESP32-S3 打码 → PC；树莓派上**没有任何可用采集实现**（无 CSI/MIPI 代码，`camera.py` 硬编码 `-f dshow`）。`[C] findy/camera.py:212-225`、`tools/camera_daemon.py:190`
2. **"变化检测"名不副实**：现有实现只有 160×90 灰度帧差（像素阈值 22、变化占比 ≥0.002）+ 三档节拍（夜间 120s / 白天 45s / 运动 3s）；**没有 SSIM、没有综合评分、没有参考帧管理、没有事件表和 event_id、没有 before/after 关键帧**；`captures.phash` 在 v8 链路恒为 NULL。`[C] tools/camera_daemon.py:115-182`、`findy/refactor/pipeline.py:304-445`、`findy/refactor/capture.py:162`
3. **身份引擎缺少实例级外观证据**：v8 打分是 `0.35 文本 + 0.25 颜色 + 0.15 区域 + 0.10 同相机 + 0.10 bbox IoU + 0.05 时间`，**完全不使用 DINOv2/任何 embedding**，同款同色两件物品在分数上不可区分；`last_seen_position / estimated_position / position_confidence` 三个字段**全仓 0 命中**。`[C] findy/refactor/identity.py:115-167`、`findy/refactor/observations.py:1-6`

### 0.2 关键量化现状（全部为实测，非估计）

| 项目 | 实测值 | 证据 |
|---|---|---|
| 数据库 | 43 张表，120.58 MiB，`user_version=8`，WAL，`integrity_check=ok` | `[R] data/findy.sqlite` |
| 抓拍总数 | **30,081** 条 captures；其中 `processing_status='captured'` **24,082 条从未进入识别**，`status='recorded'` 24,081 条（采集-only 历史数据） | `[R]` |
| 物品档案 | **407** 个 objects，其中 **377 个 `UNCONFIRMED_LEGACY`**、仅 **10 个 ACTIVE**、`user_confirmed=1` 仅 **28** 个（379 个为 0） | `[R]` |
| 观察记录 | **2,214** 条 observations，**599 条无 object_uid**（382 unresolved + 217 candidate），仅 6 条 confirmed | `[R]` |
| 待确认队列 | `identity_candidates` 894 pending + `pending_links` 350 pending | `[R]` |
| 图像资产 | `data/` 共 **67,426 文件 / 3,878.6 MB**：images 1,026.1MB、originals 511.1MB（5,944 张**未打码历史原图**）、long_observe 1,948.8MB、crops 29.5MB | `[R]` |
| 路径形态 | **全部 30,081 条路径用 Windows 反斜杠**；**3,839 条为 `D:\…` 绝对路径**（detections.crop_path 1,855、observations.image_path 1,855、position_samples.roi_path 129） | `[R]` |
| 自动化测试 | `pytest --collect-only` 可收集 **381** 例（tests/ 336 + cloud/tests 45），**仅 286 例在 Git 中**；无 pytest 配置、无 CI | `[R]` |
| 未提交代码 | **36** 个已跟踪文件修改（**+6,022/−854 行**）+ `findy/refactor/`、`findy/identity.py`、`findy/privacy.py`、`findy/continuous.py`、`findy/camera.py`、11 个测试文件**全部未跟踪** | `[R] git status` |
| 运行中服务 | `127.0.0.1:8765`，`.venv314`(Python 3.14.3) + `--config .tmp_store/friday_hw.yaml`；`/api/v2/health` → `architecture: v8`；capture `WAITING_DEVICE`；vision worker 22 done / **16 failed** | `[R]` 只读 GET |

### 0.3 目标架构可行性判断

| 目标 | 判断 | 依据 |
|---|---|---|
| Pi5 独立承担正式运行 | **可成立**，但必须先补采集层 + 降内存/降超分 + 24h soak | Pi5 8GB/4×A76 足够跑"1fps 变化检测 + 事件级 VLM + SQLite + FastAPI"；官方无 H.264 硬编、仅 Wi-Fi 5 不影响本方案（只发 JPEG） `[V]` |
| AI Kit 参与第一版 | **不需要**（建议 v1 纯 CPU），NPU 留给"隐私检测/常开目标检测" | 变化检测是传统 CV；第一版每帧隐私推理可被"只对关键帧做隐私"化解，AI Kit 的收益在 v2 才显现 |
| 本地变化检测与业务链衔接 | **可衔接**，v8 链路已有 Capture→Privacy→Vision→Observation→Identity→Memory 的完整骨架，缺的是"事件"这一层 | `[C] findy/refactor/pipeline.py:45-163` |
| Identity 需升级最近邻 | **需要，但不是先加算法**：先补实例外观向量 + 时间局部 kNN + 可见性状态 + 三个位置字段，再谈 Hungarian/Kalman | 见 §5、§6 |
| 前端迁移 Windows 桌面 | **高复用**：MPA 纯静态、无构建链、无 CORS/认证；Tauri 壳 + Pi 提供 HTTP UI 可零改前端 | 见 §12 |
| 历史记忆不丢失 | **可保证**：v8 影子迁移已落地（`migration_runs v8.0 done`、`legacy_id_map` 2,631 条），迁移只需搬库 + 改路径 + 校验 | 见 §13 |

### 0.4 必须先解决的 5 个问题（按顺序）

1. **把工作区落盘**：v8 全部实现（含 `findy/refactor/` 13 个模块）尚未提交，任何机器故障都会丢失整个新架构。`[R]`
2. **解除/确认"树莓派冻结"约束**：`AGENTS.md` 与 `docs/long_term_roadmap.md:142-144` 明确"暂停树莓派、ESP32-S3 唯一硬件主线"，与本次新目标直接冲突。**需要用户显式确认解除**，否则后续研发无授权基础。
3. **补采集层**：新增 libcamera/Picamera2 源（CSI）与 V4L2 源（USB），实现现有 `Frame/CaptureMeta` 契约即可复用全部上层。`[C] findy/sources.py:32-56`
4. **新建 Local Vision Engine（事件层）**：现有帧差只能算"运动探针"，不是变化检测引擎；需新增 `change_events` 表与 before/after 关键帧。见 §9。
5. **身份补外观证据**：不给 v8 观察补实例级外观向量，任何"最近邻位置匹配"都会被同款物品击穿。见 §6。

---

## 1. 当前真实架构图

### 1.1 运行时拓扑（实测）

```mermaid
graph TB
    subgraph HW["物理硬件（当前实测运行中）"]
        USB["1080P USB 摄像头<br/>1280×720 @3fps"]
        ESP["ESP32-S3-EYE<br/>COM10 / 115200<br/>固件 0.2.0-m2<br/>设备端固定区域打码"]
        PC["Windows PC<br/>Python 3.14.3 (.venv314)"]
    end

    subgraph DAEMON["Windows 侧辅助进程（不在 findy 包内）"]
        CD["tools/camera_daemon.py<br/>127.0.0.1:8791<br/>/frame /status /motion /reopen"]
    end

    subgraph APP["findy 应用进程（uvicorn :8765）"]
        API["FastAPI<br/>findy/api.py"]
        LEG["/api/* 旧接口（写操作 410）"]
        V2["/api/v2/* 正式接口<br/>findy/refactor/api.py"]
        CAP["V8CaptureService<br/>采集 + 三档节拍"]
        CE["V8CaptureEngine<br/>隐私 → 质量 → 落盘 → 入队"]
        WV["V8VisionWorker<br/>单线程队列"]
        VP["V8VisionPipeline<br/>VLM → Observation → Identity → Memory"]
        IE["ObjectIdentityEngine<br/>文本/颜色/区域/IoU/时间"]
        LEGACY["旧链路（仍被 import）<br/>FindyPipeline / ContinuousObservationService<br/>IdentityService / matcher / DINOv2 / OWLv2"]
        DB[("SQLite<br/>data/findy.sqlite<br/>43 表 / 120.6MiB")]
        WEB["web/ 静态 MPA<br/>FileResponse + StaticFiles"]
    end

    subgraph CLOUD["云端（外部）"]
        VLM["DeepSeek VLM<br/>deepseek-flash<br/>整图 base64 上传"]
    end

    USB -->|"OpenCV DSHOW 取帧"| CD
    CD -->|"HTTP /frame, /motion"| CAP
    CAP -->|"JPEG + CaptureMeta"| CE
    CE -->|"处理图 + quality_json + motion"| DB
    CE -->|"vision_jobs"| WV
    WV --> VP
    VP -->|"2. 上传已打码图"| VLM
    VLM -->|"JSON detections"| VP
    VP --> IE
    IE --> DB
    API --> CAP
    API --> LEG
    API --> V2
    V2 --> VP
    API --> WEB
    PC --- APP
```

**关键事实（实测）**：
- 真实运行链路是 `esp32_serial`：USB 相机由 PC 的 `camera_daemon.py` 取帧（`cv2.CAP_DSHOW`），经串口交给 ESP32 做固件态打码，再由主机逐区域像素校验。`[C] findy/sources.py:313-363`、`findy/serial_bridge.py:626-703`、`.tmp_store/friday_hw.yaml`
- 服务当前**没有在采集**：`/api/v2/status` → `capture.state=WAITING_DEVICE`、`source=esp32_serial`、`cycles=0`（ESP32 未连接）。`[R]`
- `legacy_api_enabled=false`，v8 为正式链路；但**旧模块仍被 `api.py` 无条件 import 并实例化**（`FindyPipeline`、`ContinuousObservationService`、`IdentityService`、`MemoryEventTracker`…），且构造时会创建 `MockDetector + HashEmbedder`。`[C] findy/api.py:197-232`

### 1.2 代码分层现状（两条链路并存）

```mermaid
graph LR
    subgraph OLD["旧链路 / v6-v7（表：tracks, detections, link_candidates, pending_links）"]
        P1["findy/pipeline.py<br/>FindyPipeline.observe()"]
        D1["findy/detector.py<br/>OWLv2（optional）"]
        E1["findy/embedder.py<br/>DINOv2（optional）"]
        M1["findy/matcher.py<br/>0.70 外观 + 颜色/区域/时间"]
        I1["findy/identity.py<br/>IdentityService.claim/backfill"]
        C1["findy/continuous.py<br/>aHash 变化跳过 + VLM 队列"]
    end
    subgraph NEW["新链路 / v8（表：objects, observations, identity_candidates, vision_results）"]
        P2["findy/refactor/pipeline.py<br/>V8CaptureService + V8VisionPipeline"]
        C2["findy/refactor/capture.py<br/>V8CaptureEngine"]
        V2b["findy/refactor/vision.py<br/>analyze_vision（单图）"]
        O2["findy/refactor/observations.py<br/>create_many（裁 crop）"]
        I2["findy/refactor/identity.py<br/>ObjectIdentityEngine"]
        ME2["findy/refactor/memory.py<br/>refresh_object"]
    end
    UI["web/ 前端"] -->|"主要读 /api/v2"| P2
    UI -->|"部分页仍读 /api/*"| P1
```

**判据**：`schema.sql:519-523` 明确"旧 tracks/detections 保留为历史证据与兼容投影，v8 新链路只读写 objects/observations/…"；`findy/db.py` 全文 0 次引用新表，新表只在 `findy/refactor/*` 读写。`[C]`

> **风险提示**：两条链路同时 import 意味着 Pi 上要背着 OWLv2/DINOv2 的依赖路径与 677MB 模型目录（虽然正式路径不加载），安装包与内存都会无谓膨胀。见 §14 退役清单。

---

## 2. 当前代码模块与职责清单

| 模块 | 行数/大小 | 职责 | 实际状态 | 迁移动作 |
|---|---|---|---|---|
| `findy/__main__.py` | 177 行 | CLI：serve/status/capture/query/replay/esp32 | 可用 | 保留，新增 `findy-edge` 子命令 |
| `findy/api.py` | 124 KB / 2,597 行 | FastAPI 应用、119 个路由、静态页、旧接口、启动线程 | 可用但臃肿；legacy 写接口未封死 | **重构**（拆分 edge API / desktop API） |
| `findy/config.py` | 23 KB | dataclass 配置 + YAML 覆盖 + 环境变量 | 可用 | 保留，新增 `change_detection` / `edge` 段 |
| `findy/db.py` | 97 KB | 43 表初始化、`_ensure_column` 补列、全部 SQL | 可用；每次启动写库 | 保留，新增 `change_events` 迁移 |
| `findy/schema.sql` | 34 KB | 全量建表 | 可用 | 追加新表/列，升 `user_version=9` |
| `findy/sources.py` | 16.7 KB | 采集源抽象 `Frame/CaptureMeta` + 5 种 source | replay/webcam/esp32 可用；**无 CSI** | **扩展**（新增 Pi 相机源） |
| `findy/camera.py` | 19.8 KB | ffmpeg 常驻流（dshow）、USB 设备枚举、daemon 客户端 | Windows 专用 | **替代/退役**（Windows 侧保留诊断用） |
| `findy/serial_bridge.py` + `serial_protocol.py` | 32.5 + 19.5 KB | ESP32-S3 串口协议、设备端打码校验 | 真机验证过（34/34） | **归档**（新架构无 ESP32） |
| `findy/privacy.py` | 17.5 KB | YOLO ONNX + Haar/HOG + 屏幕启发式 → 纯黑遮挡；fail-closed | 可用；每帧 ~241-254ms（x86 实测） | 保留，改为"只处理关键帧" |
| `findy/superres.py` | 7.4 KB | FSRCNN x2 超分 | 可用但**收益未证实**、内存 +835MB | **Pi 上默认关闭** |
| `findy/pipeline.py` | 40 KB | 旧链路主流程（检测→匹配→track→memory） | 仍 import 但非正式 | **冻结**（只读保留） |
| `findy/identity.py` | 25.6 KB | 旧身份服务（认领/回溯/拆分） | 未跟踪文件 | **冻结** |
| `findy/matcher.py` | 6.9 KB | 旧打分（DINOv2 0.70 权重） | 未跟踪 | **冻结**（但打分思想可复用） |
| `findy/continuous.py` | 32.9 KB | 旧连续观察 + aHash 跳帧 + 处理队列 | legacy 关闭时不启动 worker | **冻结**（aHash 可搬） |
| `findy/position_memory.py` | 13.6 KB | 位置样本 FIFO + 配额 | 可用，1,439 样本 | 保留（与 NN 位置记忆合并） |
| `findy/lifecycle.py` + `memory_events.py` | 18.4 + 19.9 KB | 失效判定（7天/12机会/5天/36h）、移动事件去抖 | 可用 | 保留，移植到 v8 |
| `findy/refactor/*`（13 模块） | 约 200 KB | v8：capture/vision/observations/identity/memory/store/migrate/api/runtime/pipeline/models | **正式链路，但未提交 Git** | **保留并提交**，逐步拆分 |
| `findy/vlm/providers.py` | 37.4 KB | 4 家 provider 统一适配、预算、schema、**双图请求** | 可用；pair 能力已存在但未接入 | 保留（关键复用点） |
| `findy/vlm/pair_benchmark.py` | 8.6 KB | 双图 benchmark（同物品/位置变化） | **仅离线工具**，未接入主链路 | **接入**（见 §11） |
| `findy/backup.py` | 9.9 KB | 在线备份/校验/恢复（**不含图片**） | 可用 | 扩展为含媒体的迁移备份 |
| `findy/history_lab.py`、`unknowns.py`、`user_logs.py`、`duplicates.py` | 小 | 历史实验室/未知池/用户日志/重复检测 | 部分可用 | 保留或按需下线 |
| `cloud/`（FastAPI 服务） | 27.6 KB | 设备注册/授权/元数据同步 | 默认 `enabled=false`，无真实闭环 | **暂缓** |
| `web/`（10 页 + 3 JS） | 5.15 MB | MPA 前端 | 可用 | 保留（Tauri 复用） |
| `tools/camera_daemon.py` | 15.2 KB | Windows 相机守护 + 帧差运动检测 | 当前真实链路依赖 | **逻辑迁入 Pi**，进程退役 |
| `tools/*`（40+） | — | 数据集/评测/验收/soak 工具 | 部分可复用 | 保留评测类，归档验收类 |
| `tests/` | 381 例 | 单元/集成 | 见 §4.3 | 保留并扩充 |

---

## 3. 当前完整业务链路（Capture → Privacy → VLM → Observation → Identity → Object → Memory）

### 3.1 时序图（v8 正式链路，逐跳带代码位置）

```mermaid
sequenceDiagram
    autonumber
    participant SRC as 采集源<br/>sources.py
    participant CAP as V8CaptureService<br/>refactor/pipeline.py
    participant ENG as V8CaptureEngine<br/>refactor/capture.py
    participant PRV as PrivacyProcessor<br/>privacy.py
    participant DB as SQLite
    participant WK as V8VisionWorker
    participant VLM as 云端 VLM
    participant OBS as V8ObservationEngine
    participant IDE as ObjectIdentityEngine
    participant MEM as V8MemoryEngine

    SRC->>CAP: Frame(jpeg, meta)
    CAP->>CAP: _probe_motion()（仅 esp32_serial 有 motion()）
    CAP->>ENG: capture(jpeg, meta, enqueue=True)
    ENG->>ENG: load_image + sha256
    opt privacy.retain_original
        ENG->>ENG: 落盘 data/originals/…（默认 false）
    end
    ENG->>PRV: process(image, source_kind)
    PRV-->>ENG: PrivacyResult(passed, image, regions)
    alt passed == false
        ENG->>ENG: 整图涂黑，status=privacy_failed，不入队
    end
    ENG->>ENG: assess_image_quality()（blur/过曝/欠曝）
    ENG->>DB: add_capture()（file_path, quality_json, motion, phash=NULL）
    ENG->>DB: enqueue_vision_job(capture_id)
    WK->>DB: next_vision_job()
    WK->>ENG: prepare_for_vision(capture)（可超分 + 增强图二次隐私校验）
    WK->>VLM: analyze_vision(bytes, prompt v2.1)（单图整图 base64）
    VLM-->>WK: VisionResultV2 JSON
    WK->>DB: add_vision_result()
    WK->>OBS: create_many(capture, vision, image)
    OBS->>DB: 写 observations + crops/v8_{id}/dNN.jpg
    loop 每条 observation
        WK->>IDE: evaluate_observation(uid)
        IDE->>DB: 全库 ACTIVE objects × 最近 500 obs 打分
        alt score ≥ 0.82 且 margin ≥ 0.08 且 recognized
            IDE->>DB: assign_observation(linked) + identity_events
            WK->>MEM: refresh_object(object_uid)
        else 0.62~0.82
            IDE->>DB: identity_candidates(pending) + identity_status=candidate
        else
            IDE->>DB: identity_status=unresolved
        end
    end
```

### 3.2 逐环节审计表

| # | 环节 | 代码位置 | 输入 | 输出 | 依赖 | 当前状态 | 测试 | 迁移 | 迁移风险 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Capture | `findy/refactor/capture.py:55-204`；源：`findy/sources.py` | JPEG + `CaptureMeta` | `captures` 行 + 磁盘图 + `vision_jobs` | 相机/串口/HTTP | 仅 Windows+ESP32 链路可用；**Pi 无实现** | `test_sources.py`(7) 覆盖 HTTP 源；`test_webcam_source.py` 用 fake cv2 | **需新建 Pi 采集源** | 高：CSI 不能 `cv2.VideoCapture` |
| 2 | Privacy | `findy/privacy.py:359-418` | PIL Image | 打码图 + regions + `passed` | onnxruntime + `models/privacy_yolo26s.onnx`(36.5MB) + Haar/HOG | 可用；fail-closed 已验证 | `test_privacy_superres.py`(8，未提交) | 保留，改为关键帧级 | 中：Pi 上单帧耗时未知 |
| 3 | Quality Gate | `findy/imaging.py` + `capture.py:115-122` | 打码图 | `quality_json`（brightness/过曝/Laplacian） | OpenCV | 可用 | `test_imaging.py`(9)、`test_quality.py`(7) | 保留 | 低 |
| 4 | Superres | `findy/superres.py` | 打码图 | `_sr.jpg` + `superres_json` | OpenCV dnn_superres + FSRCNN | 可用；**收益未证实，内存 +835MB** | `test_superres_chain.py`(1，未提交) | **Pi 默认关闭** | 中：内存与耗时 |
| 5 | VLM | `findy/refactor/vision.py:96-221` | 单张整图 | `vision_results` + detections | 云端 API + `data/vlm_providers.json`(明文 key) | 可用（deepseek-flash 实测） | 无真实 VLM 测试（`test_v8_*` 全 fake） | 保留，扩展为**双图** | 中：成本/延迟 |
| 6 | Observation | `findy/refactor/observations.py:50-68` | vision detections + 图 | `observations` + crops | PIL | 可用 | `test_v8_architecture.py`(16，未提交，fake vision) | 保留，补「消失」观察 | 中：语义扩展 |
| 7 | Identity | `findy/refactor/identity.py:193-275` | observation + 全库 objects | `linked/candidate/unresolved` | 纯 CPU、无 embedding | **可用但证据薄弱** | 见 §5.8 | **需升级** | 高：同款混淆 |
| 8 | Object | `findy/refactor/store.py:95-170` | 用户认领 / 自动建 | `objects` | — | 407 个（377 未确认） | `test_v8_e2e_api.py`(3，未提交) | 保留 | 中：历史脏数据 |
| 9 | Memory | `findy/refactor/memory.py` + `position_memory.py` + `memory_events.py` | 确认观测 | `object_moves` / `position_samples` | SQLite | 移动事件仅 1 条、位置样本 1,439 | `test_position_memory.py`(7)、`test_memory_events.py`(7) | 保留 | 低 |
| 10 | Search | `findy/query.py` + `/api/v2/search` | 自然语言 | 结果列表 | catalog/zones | 可用 | `test_query_parse.py`(12) | 保留 | 低 |

### 3.3 链路层面的三个结构性问题

1. **同步阻塞**：`POST /api/v2/captures` 在 HTTP 线程内跑完整 VLM（`findy/refactor/api.py:89-99`），实测单次 10.6–18.1 s。`[H] docs/reports/findy_camera_end_to_end_acceptance.md`；Pi 上如果沿用同步模式会直接压垮采集节拍。
2. **无背压**：`vision_jobs` 无队列上限（对比 legacy `processing.max_queue=200`），采集快于处理时会无限堆积。`[C] findy/refactor/capture.py:181-182`
3. **无事件语义**：从"画面变了"到"一条上传"之间没有任何领域对象，导致无法回答"这次上传是因为什么变化"、无法去重、无法 before/after 对照。`[C]`（全仓无 `change_event`/`keyframe` 表或字段）

---

## 4. 当前功能状态与测试证据

### 4.1 功能状态表（以代码 + 只读运行/数据为准）

| 功能 | 状态 | 证据 | 说明 |
|---|---|---|---|
| 摄像头采集（USB, Windows） | ✅ 可用 | `[C] camera.py`、`camera_daemon.py`；`[H]` M2 soak 34/34 | 依赖 Windows DSHOW/daemon |
| 摄像头采集（CSI/MIPI） | ❌ 不存在 | `[C]` grep `csi|MIPI` 无命中 | 树莓派需求的核心缺口 |
| 摄像头采集（ESP32-S3） | ✅ 历史可用 | `[C] sources.py:66-148`；`[H]` M1 HTTP 30min 40/180 FAIL，复测 180/180 PASS | 新架构不再依赖 |
| 隐私打码（人脸/人/屏幕） | ✅ 可用（fail-closed） | `[C] privacy.py:359-418`；`[H]` 像素实测区内均值≈1、区外 MAD 3.12 | 无大样本召回率统计 |
| 设备端打码（ESP32） | ✅ 验证过 | `[C] serial_bridge.py:626-703`；`[H]` 34/34 | 新架构无对应物 |
| 质量门控 | ✅ 可用 | `[C] imaging.py`；`[H]` 12 帧 9 可用/3 不可用 | — |
| 超分（FSRCNN） | ⚠️ 可用但无收益 | `[H]` 召回 6/28→7/28、精确率 0.667→0.636 | 建议 Pi 关闭 |
| 云端 VLM（单图） | ✅ 可用 | `[C] vision.py`；`[R]` 运行中 vlm_provider=deepseek | 5.6s 中位、2–18s 抖动 |
| 云端 VLM（双图 before/after） | ⚠️ 能力存在、未接入 | `[C] providers.py:145-165,576-586`、`pair_benchmark.py`、`test_vlm_pair.py`(3) | **关键复用点** |
| Observation 生成 | ✅ 可用 | `[C] observations.py:50-68`；`[R]` 2,214 条 | 每帧最多 15 个 |
| Identity 自动关联 | ⚠️ 可用但证据弱 | `[C] identity.py:240-247`；`[R]` 仅 108 linked | 同款不可区分 |
| 待确认/认领流程 | ✅ 可用 | `[C] refactor/api.py:503-575`；`[R]` 894 pending candidates | 队列积压严重 |
| Object 档案 | ✅ 可用 | `[R]` 407 个 | 377 个是迁移遗产 |
| 移动记录/日志 | ✅ 可用 | `[C] memory_events.py`；`[R]` 1 条 object_moves | 真实数据太少 |
| 搜索 | ✅ 可用 | `[C] query.py`；`test_query_parse.py`(12) | — |
| 本地变化检测 | ⚠️ 仅"运动探针" | `[C] camera_daemon.py:115-182`、`refactor/pipeline.py:304-323` | 见 §9 差距分析 |
| 场景变化跳帧（旧） | ⚠️ legacy only | `[C] continuous.py:371-402`（aHash 0.12） | v8 不产生 |
| 事件/关键帧/上传调度 | ❌ 不存在 | `[C]` 无表、无字段 | 本轮设计重点 |
| 桌面客户端 | ❌ 不存在 | `[C]` 全仓无 Tauri/Electron 痕迹 | 本轮设计 |
| 树莓派运行 | ❌ 未验证 | `NOT VERIFIED` | 无设备访问 |

### 4.2 历史实测指标（文档证据，未重跑）

| 指标 | 数值 | 出处 |
|---|---|---|
| OWLv2 整图检测耗时 | 中位 **5,321 ms**（4,726–6,237） | `[H] docs/audit/vision_baseline.md:156-161` |
| DINOv2 embed | 中位 **84.5 ms** / crop | `[H] docs/research/C_architecture_decision.md:219` |
| VLM 延迟（deepseek-flash） | 中位 **5.67 s**（1.93–7.63），复杂 prompt 曾 12–18 s | `[H] findy_product_redesign_20261123.md:420`、`findy_camera_end_to_end_acceptance.md:193` |
| 5 s 采集 + 处理 | 完成处理中位 **8.6 s** → `queue_full` 2,730 帧 | `[H] docs/reports/findy_local_architecture_audit.md:81-82` |
| 13.47 h 连续观察 | 24,081 帧 / 1,930.6 MB / 云调用 228 次 / ¥1.1931 / 断电中断 | `[H] docs/audit/long_observe_2s_interrupted.md:5-30` |
| 隐私 YOLO | 241–254 ms/800×600（x86） | `[H] data/screenshots/perf_report.json` |
| 超分 FSRCNN x2 | 743 ms，**内存峰值 +835 MB**（1.08–1.11 GB） | `[H]` 同上 |
| 运动触发 | 挥手 motion score 峰值 **0.0387**，静止 15 s = 0，PASS | `[H] docs/evidence/m2_privacy/motion_trigger_evidence.json` |
| 多分块检测 | 2×2 分块检出 20→44，耗时 4.85 s→**18.21 s（3.75×）** | `[H] docs/audit/roi_multiscale_experiment.md:12-42` |
| 匹配阈值扫描 | accept 0.75–0.82 同一 plateau；0.70 出现跨物品误关联 FAR 1/6≈16.7% | `[H] vision_baseline.md:240-254` |

### 4.3 测试证据强度

| 结论 | 证据 |
|---|---|
| 可收集 381 例；`tests/` 336 例；仅 286 例在 Git 中 | `[R] pytest --collect-only` |
| **50 例核心测试只存在于未提交工作区**（v8/隐私/超分/认领） | `[R] git status`：`?? tests/test_v8_architecture.py` 等 11 个文件 |
| 无 `pytest.ini/pyproject.toml/setup.cfg`，无 `.github/` CI | `[C]` 文件不存在 |
| 真机/云/模型证据均为**一次性**，不可离线复现 | `[H]` `findy-acceptance-run-*.json` 被 `.gitignore` 排除 |
| `findy/camera.py`、采集、变化检测阈值分支、树莓派、Tauri **零测试** | `[R]` grep 结果 |
| 无 `assert_called`/`MagicMock` 伪测试；mock 集中在感知层（合理） | `[R]` 全库 grep |

> **结论**：**"业务逻辑有测试、感知与硬件无测试"**。迁移到 Pi 后，风险最高的恰好是零测试的那一层（采集 + 变化检测），因此 §16 的研发顺序必须把"先测采集、再写算法"作为硬约束。

---

## 5. 现有 Identity Engine 审计（重点）

### 5.1 Observation → Object 的关联方式

| 问题 | 结论 | 证据 |
|---|---|---|
| 候选如何产生 | **v8：全库扫描** `list_objects(status=ACTIVE, limit=2000)`，每个 Object 取其最近 **500** 条 observation，逐条打分取 max | `[C] findy/refactor/identity.py:113,199,130-143` |
| 候选上限 | `v2_max_candidates=3`，**先切片再过滤** → 第 4 名以后即使超阈值也永不成为候选 | `[C] findy/refactor/identity.py:213,219`、`config.py:184` |
| 同帧互斥 | 目标 Object 已有本 capture 的观察则跳过（防一帧两框归同一物） | `[C] findy/refactor/identity.py:204-208` |
| 旧链路候选 | SQL 按类别组过滤（`键盘↔笔记本`、`手机↔充电器`），无 LIMIT | `[C] findy/pipeline.py:381-386`、`findy/db.py:1469-1480` |

**性能隐患**：最坏 2,000 Object × 500 observation = 100 万次比较 **每条 observation**。当前只有 10 个 ACTIVE 所以没问题；一旦真实使用累积到 200+ 物品，Pi 上会明显卡顿。`[C]` 推断。

### 5.2 使用的特征（v8 实际打分公式）

```text
score = 0.35 · text  +  0.25 · color  +  0.15 · region
      + 0.10 · same_camera  +  0.10 · bbox_IoU  +  0.05 · time
```

- `text`：`category + description + json(appearance)` 的 token 交集比 `[C] identity.py:37-41,118-124`
- `color`：15 维 HSV 直方图，相似度 `1 − 0.5·L1` `[C] identity.py:55-63`、`imaging.py:187-243`
- `region`：同 `region_id`/`region_name` = 1.0，一方缺失 = 0.5 `[C] identity.py:144-149`
- `time`：分箱（≤1h→1.0，≤1d→0.8，≤7d→0.6，else 0.3）`[C] identity.py:85-102`
- **没有任何 embedding**：`observations` 表无向量列，且测试强制 refactor 模块不得 import OWL/DINO `[C] observations.py:1-6`、`tests/test_v8_architecture.py:371`

**旧链路对照**（供参考，不建议回退）：`w_embedding=0.70/color 0.15/zone 0.10/recency 0.05 + spatial_bonus 0.15·IoU`，DINOv2 ViT-S/14 + 最多 12 个多视角原型。`[C] findy/matcher.py:78-106`、`findy/pipeline.py:392-421`

### 5.3 是否使用空间距离？

- **只用归一化 bbox 的 IoU**；**无质心欧氏距离、无坐标距离**（全仓 grep `centroid|euclid|distance` 在 identity 相关文件 0 命中）。`[C]`
- `spatial_bonus`（旧链路）是加性奖励 `base + 0.15·IoU` 并 clip 到 1.0。`[C] matcher.py:105-106`

### 5.4 是否使用时间连续性？

- 有 `recency`（τ=24h，权重仅 0.05）与分箱 time 相似度，**但没有硬时间窗**：候选可以来自几个月前的观察。`[C] matcher.py:42-50`、`identity.py:85-102`
- 没有速度/位移合理性检查，没有"上次看到后 N 分钟内"的连续性约束。

### 5.5 是否考虑物品周围环境关系？

**没有。** VLM 返回的 `background` 只写入 `vision_results.background_json`，identity 打分完全不读；无场景图、无共现统计、无相对位姿。同帧"共现"只用于**否定**（两框不归同一 Object）。`[C] findy/refactor/pipeline.py:98`、`identity.py:204-208`

### 5.6 候选 + 置信度机制

| 参数 | 值 | 证据 |
|---|---|---|
| 候选阈值 | 0.62 | `[C] config.py:181` |
| 自动关联阈值 | 0.82 | `[C] config.py:182` |
| top1−top2 margin | 0.08 | `[C] config.py:183` |
| 状态机 | `observations.identity_status = unresolved|candidate|linked|confirmed|rejected`；`identity_candidates.status = pending|accepted|rejected|superseded` | `[C] schema.sql:561-563,588-589` |
| 灰区行为 | 写 candidate + 置 `candidate`，**绝不自动建 Object** | `[C] identity.py:219-247` |
| 自动关联附加条件 | `recognition_status='recognized'` 且目标 ACTIVE | `[C] identity.py:240-247` |
| 旧链路 | accept 0.82 / uncertain 0.70 / margin 0.04；灰区写 `pending_links`；强证据自动落定 ≥0.90、同类、≤2/帧 | `[C] matcher.py:109-136`、`pipeline.py:812-877` |

### 5.7 多相似物品的身份交换风险

**已防**：top-2 margin、同帧互斥、跨类降权（0.92）而非硬切、灰区不自动合并、唯一索引（`identity_candidates`、`link_candidates`、`object_tracks`）、疑似重复只提示不合并（阈值 0.92）、回溯只出 reassign 候选不静默改关系。`[C]`

**未防（关键）**：
1. **无实例级外观向量** → 同款同色两件只靠 `region 0.15 + IoU 0.10 + same_camera 0.10` 区分，**位置互换即身份互换**；
2. **无全局分配**（无 Hungarian），逐框贪心 argmax；
3. 打分对目标 Object **全历史 observation 取 max** → 陈旧证据让"在哪都能匹配上"，缺时间局部性；
4. margin 只用于"是否自动关联"，不参与候选排序；
5. 无 ID-switch 检测/告警。

> 现有测试反证：`test_same_class_different_objects_can_remain_separate` 必须**关掉 auto-link** 才能保持两件独立（`tests/test_v8_architecture.py:229-244`）。

### 5.8 遮挡、消失与重现

- **没有 occl/visibility 字段**（全仓 grep `occlu` 只在质量门控与文档）。
- 帧级处理：质量门控 → capture `low_quality` / `invalid_reason='low_quality_or_occluded'`；有效观察机会表 `observation_opportunities.valid/invalid_reason`（24,211 行）。`[C] pipeline.py:287-305`、`schema.sql:222-236`
- **旧链路有明确重现路径**：7 天 + ≥12 次有效机会 + ≥5 天覆盖 + 最近机会 ≤36h 才判 INACTIVE；`mark_reappeared` 恢复 ACTIVE 且不改首见证据。`[C] lifecycle.py:35-84,125-150`
- **v8 没有生命周期**：objects 只有 ACTIVE/ARCHIVED/MERGED；`object_tracks` 仅在同相机 >600 s 断开时切会话，不是遮挡状态。`[C] schema.sql:531-532`、`refactor/store.py:309-355`
- 结论：**"消失"目前无法被对象级判定**（只有帧级机会统计），而这正是最近邻追踪最需要的状态。

### 5.9 最后一次观察位置如何维护

| 层 | 字段 | 写入者 | 单调性 |
|---|---|---|---|
| tracks（旧） | `last_seen_utc / last_bbox_norm / last_region_id / last_capture_id` | `update_track()`（matched 时）、`set_track_last_observation()` | 后者有单调守卫，前者 COALESCE **不单调** `[C] db.py:362-390,1429-1436` |
| 确认层（旧） | `last_confirmed_seen_at / last_seen_location / last_seen_evidence_id / last_confirmed_region_id` | `MemoryEventTracker._update_seen` | 只由 matched/manual 写 `[C] memory_events.py:233-252` |
| objects（v8） | **无位置列**，只有 `first/last_observation_uid` | `refresh_object_summary()` 从 observations 重算 | 派生，可重算 `[C] refactor/store.py:150-170` |

### 5.10 三个建议字段的真实状态

| 字段 | 是否存在 | 证据 |
|---|---|---|
| `last_seen_position` | ❌ **不存在** | `[C]` 全仓 grep（含 schema/代码/文档/前端）0 命中 |
| `estimated_position` | ❌ **不存在** | 同上 |
| `position_confidence` | ❌ **不存在** | 同上 |

现有近似物：`tracks.last_seen_location`（**文本**语义地点，如"桌面左侧"）、`tracks.last_bbox_norm`（归一化框）、`tracks.last_confirmed_region_id`。**无坐标点、无估计值、无置信度**。

> **设计红线已存在**：`ai_habit_inferences` 表有 `is_prediction` 列，代码注释明写"绝不写入 last_observation / last_seen_location"（`findy/lifecycle.py:381-391`），但 `save_ai_inference()` **无任何调用方**。迁移后新增 `estimated_position` 必须遵守同一原则：**真实观察与算法预测物理分离**。

### 5.11 Kalman / Hungarian / ReID 痕迹

- `kalman`、`hungarian`、`linear_sum_assignment`、`nearest`：**全仓 0 命中**；无 scipy/filterpy 依赖。`[C]`
- `reid` 仅：配置项 `strong_reid_embedding=0.94 / strong_reid_min_score=0.72`（位置变化救援）、`tools/dataset_manifest.py` 的 `temporal_reid` **数据划分**（评估用）。`[C]`
- 实际上的"最近邻"只有"加权相似度取最大"。**无 kNN 检索、无索引、无向量库、无跨帧轨迹关联。**

### 5.12 Identity 能力矩阵

| 能力 | 状态 | 位置 |
|---|---|---|
| 候选生成 | 部分（v8 全库无预筛；旧链路按类） | `identity.py:199`；`pipeline.py:381-386` |
| 实例外观 embedding | ❌ v8 没有（旧链路有 DINOv2） | `observations.py:1-6` |
| 颜色直方图 | ✅ | `imaging.py:187-258` |
| VLM 文本/属性相似度 | ✅ | `identity.py:28-41` |
| 多视角原型 | ✅ 仅旧链路（≤12 视图） | `pipeline.py:728-763` |
| 区域先验 | ✅ 很粗（1.0/0.35/0.6） | `matcher.py:53-57` |
| bbox IoU | ✅ | `matcher.py:60-75` |
| 质心距离 / 归一化坐标距离 | ❌ | — |
| 时间连续性 | 部分（τ=24h，权重 0.05，无硬窗） | `matcher.py:42-50` |
| 环境/周边关系 | ❌ | — |
| 三态 + margin + 灰区 | ✅ | `matcher.py:109-136` |
| 全局分配（Hungarian） | ❌ | — |
| Kalman/运动模型 | ❌ | — |
| 对象级遮挡/可见性 | ❌ | — |
| 消失→重现 | ✅ 仅旧链路 | `lifecycle.py:35-84` |
| 位置字段（坐标/估计/置信度） | ❌ | — |
| ID-switch 检测 | ❌ | — |

---

## 6. 最近邻匹配方案评估

### 6.1 结论先行

用户设想的"最近邻匹配更适合 Findy 的物品位置追踪"——**方向正确，但不能直接落地**。原因：**真正的最近邻需要"实例级外观向量 + 空间位置 + 时间局部性"三件套，而 v8 目前只有空间 IoU 的 0.10 权重**。缺少外观向量时，最近邻会退化成"离谁近就认谁"，在物品密集、同款多件的真实桌面上错误率高于现状。

### 6.2 分项评估

| 技术 | 是否需要 | 判断依据 | 推荐度 |
|---|---|---|---|
| **Nearest Neighbor（时间局部 kNN）** | ✅ 需要 | 当前对目标 Object 全历史 500 条取 max，无时间局部性；改为"最近 N 条 / 最近 T 小时"即可显著改善，改动约 30–60 行 | ⭐⭐⭐⭐⭐ |
| **Appearance Matching（实例外观向量）** | ✅ **必需前置** | v8 无 embedding，同款同色不可分；没有它，NN 与 IoU 都是位置赌博 | ⭐⭐⭐⭐⭐ |
| **Re-identification（跨会话/跨遮挡）** | ✅ 需要（轻量） | 物品拿起放下、遮挡重现需要"同一件"判断；不需要大模型，DINOv2-S 类 84.5ms/crop 可接受（关键帧级） | ⭐⭐⭐⭐ |
| **Hungarian（全局分配）** | ⏸ 暂缓 | 当前每帧 1–5 个 observation，逐框贪心 + 同帧互斥冲突面小；只有当一帧出现多件同款且候选交叉时才必要 | ⭐⭐ |
| **Kalman Filter** | ❌ 现在不做 | 采集是秒级离散帧、固定机位、位置语义是"区域"而非连续轨迹；没有连续帧率就没有状态更新意义 | ⭐ |
| **遮挡状态管理** | ✅ 需要（低成本高收益） | 复用 `observation_opportunities` 派生 `visible / not_observed_with_valid_opportunity / unknown`，只在"有有效机会但没看到"累积到阈值时才判消失 | ⭐⭐⭐⭐⭐ |

### 6.3 建议的三层位置模型（严格区分真实与预测）

```mermaid
graph TB
    OBS["observations<br/>（证据层，不可变）<br/>bbox_norm + region + observed_at"]
    LSP["last_seen_position<br/>（真实观察缓存）<br/>真实看到的最后位置<br/>bbox + region + capture_id + t"]
    EP["estimated_position<br/>（预测层，独立表）<br/>仅算法推算<br/>永不复写 LSP"]
    PC["position_confidence<br/>（0–1）<br/>基于证据数/时间衰减/区域先验"]
    OBS -->|"只由 confirmed/linked 写入"| LSP
    LSP -->|"派生"| EP
    OBS -->|"派生"| PC
    EP -.->|"禁止写回"| LSP
```

- `last_seen_position`：**只由真实观察（linked/confirmed）写入**，单调前进，回溯不得倒退（复用 `set_track_last_observation` 的守卫思想）。
- `estimated_position`：**单独表** `position_estimates(object_uid, position, confidence, basis, created_at, expired_at)`；可被更新/过期，**永不覆盖 last_seen_position**。
- `position_confidence`：`f(最近证据数, 距今天数, 区域先验, 遮挡状态)`，随证据衰减。
- UI 必须显式区分"最后看到（真实）"与"估计在（推断）"，不得混用同一字段。

### 6.4 升级顺序（不建议一次全上）

1. 给 v8 observation 补实例外观向量（新表 `observation_embeddings`，不动 `observations` 以保持架构纯度）——**这是一次显式架构决策**，需推翻 `test_refactor_modules_do_not_import_owl_or_dino` 的约束。
2. `_score` 改为时间局部（最近 20 条 / 72h），权重加入 appearance ≥ 0.40，位置分改为 `0.6·IoU + 0.4·(1 − 归一化质心距离)`。
3. 新增 `last_seen_position / position_confidence`，`estimated_position` 独立表。
4. 派生对象级可见性状态，接回旧链路的 7天/12机会/5天/36h 判据。
5. 用真机数据标定阈值（仓库已有 `tools/eval_dataset.py` + `temporal_reid` 划分），再决定是否需要 Hungarian。

---

## 7. Raspberry Pi 5 硬件适配分析

### 7.1 硬件事实（厂商资料 + 用户已确认清单）

| 项 | 事实 | 来源 |
|---|---|---|
| SoC / CPU | BCM2712，4× Cortex-A76 @2.4GHz（每核 512KB L2，共享 2MB L3） | `[V]` raspberrypi.com/products/raspberry-pi-5 |
| 内存 | LPDDR4X-4267，8GB SKU（用户持有 8GB） | `[V]` Pi5 Product Brief RP-008348-DS-10 |
| PCIe | **1× PCIe 2.0 x1**，默认关闭需 `dtparam=pciex1`；Gen3 需 `dtparam=pciex1_gen=3` 且**官方未认证 Gen3** | `[V]` raspberrypi/documentation pcie.adoc |
| USB | 2× USB3.0 + 2× USB2.0；千兆以太网 | `[V]` 产品页 |
| MIPI | 2× 4-lane CSI/DSI 复用；**Pi5 支持两路 CSI 摄像头同时使用** | `[V]` 产品页 + rpicam-apps-multicam.adoc |
| 供电 | 推荐 27W USB-C PD（5.1V/5A）；5V/3A 可启动但 USB 外设仅 600mA | `[V]` power-supplies.adoc、usb-bus.adoc |
| 散热 | ~80–85°C 软件限速；持续满载需主动散热（用户已有） | `[V]` 官方限速机制 + 第三方汇总 |
| 视频编解码 | **无 H.264 硬件编码**（只有 HEVC 解码），若需录像只能软编（吃 1–1.5 个 A76 核） | `[H] research/hardware/04_product_engineering_bom.md:30`（引官方规格）— 需现场复核 |
| 本方案影响 | 只发 JPEG 静止帧 → 不触犯无硬编限制；**但 AI Kit 占用唯一 M.2 槽 → 不能同时上 NVMe SSD**（存储只能用 SD 或 USB SSD） | 推断（`[V]` PCIe 单通道 + M.2 HAT 物理结构） |

### 7.2 摄像头兼容性矩阵

| 摄像头 | 接口 | 规格 | Pi5 采集方案 | 兼容性判断 |
|---|---|---|---|---|
| **NoIR Camera V2 (IMX219)** | CSI-2 2-lane | 3280×2464 8MP，1080p30/720p60，FOV 62.2°H×48.8°V，无 IR 滤光片 | **Picamera2**（libcamera 栈）→ numpy → OpenCV；或 `rpicam-vid` 管道 | ✅ 可行，但**不能用 `cv2.VideoCapture(0)`**（Bookworm 下 libcamera 不暴露 V4L2 节点）`[V]` |
| **1080P USB 摄像头** | USB UVC | 1280×720/1920×1080（具体帧率待实测） | `cv2.VideoCapture(index)` 走 V4L2 | ✅ 可行（UVC 免驱） |
| CSI + USB 同时 | — | — | Picamera2 + OpenCV 双源 | ⚠️ **官方无明文保证**（`NOT VERIFIED`），必须实测 |
| ESP32-S3-EYE | USB 串口 + 固件 | 800×600 q10（历史） | 串口桥 | 归档，不进新架构 |

> **结论**：Pi5 上需要**新增两个采集源实现**（`Picamera2Source`、`V4L2Source`），都只需实现 `Frame + CaptureMeta` 契约（`[C] findy/sources.py:32-56`）即可复用隐私/质量/入库/识别全部上层。这是整个迁移**性价比最高的一步**，也是**风险最高的一步**（零测试）。

### 7.3 树莓派运行时基线的建议

| 项 | 建议 | 理由 |
|---|---|---|
| OS | Raspberry Pi OS 64-bit（Bookworm 或 Trixie，按 Hailo 版本要求二选一） | HailoRT 4.23 对应 Trixie + Python 3.13；Bookworm + Python 3.10–3.11 用 ≤4.22 `[V]` |
| Python | **3.11 或 3.13**（不要 3.14） | 当前开发机用 3.14.3（`.venv314`），Pi OS 不自带；依赖轮子（onnxruntime/opencv）对 3.14 支持仍不完整，`[R]` 本地已见兼容风险 |
| 进程管理 | systemd unit，`WorkingDirectory=/opt/findy`（**必须**，代码里多处依赖 CWD） | `[C] continuous.py:44`、`long_status.py:10`、`unknowns.py:16-17`、`serial_bridge.py:38` |
| 时区 | `TZ=Asia/Shanghai` + config `app.tz` 一致 | `[C] config/findy.yaml:7`；DB 中 `captured_at_local` 无偏移 |
| 存储 | **推荐 USB SSD**（SQLite 120MB + 媒体 3.9GB 且持续增长）；SD 卡必须做写入优化 | `[R]` 媒体总量 3,878.6MB；`[V]` 官方只读/overlay 白皮书 RP-003610-WP |
| 掉电保护 | journald `Storage=volatile`、只读 overlay（可选）、SQLite WAL + `busy_timeout` | `[V]`；`[C] db.py:47-51` |
| 看门狗 | `/dev/watchdog0` + systemd `RuntimeWatchdogSec≤15` | `[V]` |
| 数据库 | 稳定 SQLite（Debian bookworm 3.40.1 ≥ 代码所需 3.24） | `[C] db.py:259` UPSERT、`schema.sql:596-598` 表达式唯一索引 |

### 7.4 性能预算（估算，**必须现场标定**）

| 环节 | 分辨率 | Pi5 预期耗时 | 依据/备注 |
|---|---|---|---|
| JPEG 解码 | 1280×720 | 8–15 ms | OpenCV 内置 libjpeg-turbo；`NOT VERIFIED`（Pi 实测） |
| 下采样到 480×270 | — | 1–2 ms | `cv2.resize INTER_AREA` |
| 分块帧差 + 阈值 + 形态学 | 480×270 | 2–4 ms | 与 daemon 同算法（160×90 更快） |
| SSIM（`cv2.quality.QualitySSIM`，contrib 已装） | 480×270 | 1–3 ms | `[R]` 本机 requirements 含 opencv-contrib |
| pHash/dHash（32×32 DCT） | — | <1 ms | 纯 numpy |
| 相位相关（抖动补偿） | 160×90 float32 | <1 ms | `cv2.phaseCorrelate` |
| **单次分析合计** | — | **25–45 ms** | 1 fps 采样 ≈ 单核 2.5–4.5% |
| 隐私 YOLO ONNX | 800×600 | **0.8–1.5 s（估）** | 本机 x86 实测 241–254 ms，Pi 上预计 3–6× 慢 |
| FSRCNN 超分 | 1280×720→2560×1440 | **>2 s + 内存峰值 +835MB（估）** | 建议 Pi **关闭** |
| VLM 网络往返 | — | 2–18 s | 云端，异步，不占 CPU |
| SQLite 写一条事件 | — | 5–20 ms | WAL |

**内存估算**：Python+FastAPI+numpy+cv2 ≈ 250–400 MB；onnxruntime+隐私模型 ≈ 150–300 MB；参考帧 ×2 ≈ 1 MB；工作集 < 1 GB → 8GB 有充分余量。`NOT VERIFIED`（需 `vcgencmd`/`ps` 实测）。

### 7.5 必须现场验证的清单（本轮无法执行，全部 `NOT VERIFIED`）

```bash
cat /proc/device-tree/model                       # 机型确认
cat /etc/os-release; python3 --version            # OS / Python 版本
rpicam-hello --list-cameras                       # CSI 摄像头枚举（IMX219）
v4l2-ctl --list-devices; v4l2-ctl --list-formats-ext -d /dev/video0
python3 -c "import cv2; print(cv2.__version__)"   # OpenCV 是否可直读 CSI
lspci -vv | grep -A3 -i hailo                     # AI Kit 实际 PCIe 协商（Gen2/Gen3）
dpkg -l | grep -i hailo; hailortcli fw-control identify; hailortcli scan
hailortcli run <model.hef> --batch-size 1         # NPU 实机吞吐
vcgencmd measure_temp; vcgencmd get_throttled; vcgencmd pmic_read_adc
free -m; df -h; iostat -x 1                       # 内存/磁盘/SD 写入
python3 -c "import time,cv2,numpy; ..."           # 帧差/SSIM/pHash 单次耗时标定
```

---

## 8. AI Kit / NPU 使用规划

### 8.1 硬件与软件事实

| 项 | 事实 | 来源 |
|---|---|---|
| 用户持有的 AI Kit 内容 | Raspberry Pi M.2 HAT+ + **Hailo-8L 13 TOPS**（M.2 2242 M-key）+ 导热垫 | `[V]` raspberrypi.com/products/ai-kit |
| 产品状态 | **AI Kit 已停产**，新客户改用 AI HAT+（13T=Hailo-8L / 26T=Hailo-8） | `[V]` 同上 |
| Hailo-8L 软件分支 | Hailo-8/8L 使用 `hailo8` 分支；**HailoRT 4.24.0 是 8L 最后版本**（master 已到 5.5.0 但面向 10H） | `[V]` github.com/hailo-ai/hailort releases |
| 树莓派集成包 | `sudo apt install hailo-all`（含 firmware/runtime/tappas/rpicam 集成）；2025-08 时版本 4.20.0 | `[V]` Hailo 社区 + 官方文档 |
| 版本一致性 | 驱动 / libhailo_rt / PyHailoRT **必须严格同版本** | `[V]` 社区实践 |
| 模型转换 | **HEF 必须在 x86_64 Ubuntu 20.04/22.04 或 WSL2 + Python 3.8–3.10 编译**，Pi 上只能推理 | `[V]` Hailo DFC 安装文档 |
| Model Zoo | v5.5.0，含 YOLOv8/11、YOLOv6、分割、姿态、DETR/CLIP | `[V]` hailo_model_zoo |
| 实测性能 | YOLOv8s@640：x86+Gen3x4 **110 FPS**；**Pi5 实机 ~37 FPS**；Gen3 约为 Gen2 的 2× | `[V]` model zoo 表 + 社区实测 |
| OWLv2 支持 | **官方 Model Zoo 无 OWLv2**（历史调研结论） | `[H] research/hardware/01_compute_platforms.md:99-113` |
| DINOv2 支持 | 仅 Hailo-10H（AI HAT+ 2）有 `dinov2_vits14_lc`；**8L 无** | `[H]` 同上 |

### 8.2 CPU / NPU 职责划分（建议）

```mermaid
graph LR
    subgraph CPU["CPU（4×A76，第一版全部在此）"]
        A1["相机取流/解码/缩放"]
        A2["帧差 / 分块统计 / SSIM / pHash"]
        A3["运动区域 / 形态学 / 轮廓"]
        A4["抖动补偿（相位相关）"]
        A5["综合评分 / 事件确认 / 去重"]
        A6["参考帧管理"]
        A7["关键帧隐私处理（仅事件级）"]
        A8["SQLite / FastAPI / 上传调度"]
    end
    subgraph NPU["NPU（Hailo-8L 13TOPS，第二版）"]
        N1["隐私检测 YOLO（person/phone/screen）<br/>需常开时才值得上"]
        N2["轻量目标检测（YOLOv8n/s HEF）<br/>用于变化区域语义化"]
        N3["轻量 embedding（若 8L 可用）<br/>用于 ReID"]
    end
    CPU -->|"仅当 CPU 成为瓶颈"| NPU
```

**判断依据**：
1. 变化检测是**传统 CV**（帧差/SSIM/形态学），NPU 帮不上忙；
2. 第一版隐私处理**只需覆盖"要落盘/要上传"的关键帧**（事件级，每小时几十张），CPU 完全够用；
3. 只有当"每帧都要做隐私检测"或"每帧都要做目标检测"时，NPU 才有意义 —— 这两件事第一版都不做。

**结论：AI Kit 不参与第一版变化检测。** 这是符合"不为了用 NPU 而强行上 NPU"的结论，也避免了一次性引入 Hailo 版本地狱（驱动/运行时/DFC 三重对齐）。

### 8.3 何时、如何引入 NPU（第二版规划）

| 触发条件 | 引入任务 | 预期收益 | 前置工作 |
|---|---|---|---|
| 事件频率升高、隐私检测成为瓶颈（>30% 单核） | 隐私 YOLO 迁移到 NPU | 241ms→~30ms 级（估） | HEF 转换（x86/WSL2）、`hailo_platform` 进程隔离 |
| 需要在变化区域内识别"是什么动了" | YOLOv8s HEF | 变化区域语义化，减少 VLM 上传 | 类别表与 `config/objects.yaml` 对齐 |
| 需要多物品身份关联 | 轻量 embedding（8L 支持有限，可能需换 Hailo-10H） | 替代 DINOv2 CPU 推理 | 模型可用性 `NOT VERIFIED` |

**工程约束**：
- HEF 编译机必须另备（x86 Ubuntu/WSL2），不能在 Pi 上做；
- Hailo 运行时版本与 Pi OS/Python 强绑定，**升级 OS 会打破版本矩阵**，必须锁版本；
- 建议把 NPU 推理放在**独立进程**（避免 GIL 与 onnxruntime/hailo 运行时冲突），通过本地 socket/队列通信。

### 8.4 关于"是否要换 AI HAT+ 2（Hailo-10H）"

- 优势：40 TOPS INT4、8GB 板载、官方支持 DINOv2/YOLO-World；
- 劣势：价格高（历史调研记录 $251.99，非 $130）、仍需 HEF 转换、YOLO-World 许可风险；
- **建议：第一版不动硬件**。用户已有 AI Kit 足够支撑 v1（完全不用）与 v2（隐私/检测）；换硬件应等到"CPU 实测确实不够"之后，而不是现在。

---

## 9. Local Vision Engine 完整技术设计

### 9.1 目标与非目标

**目标**
1. 在 Pi5 CPU 上以 **1–2 fps 常态 / 5–10 fps 事件爆发**的节奏，判断"桌面是否发生了值得记录的变化"。
2. **优先级 C：宁可多报不漏报**，但通过事件确认与去重把"重复上传"压到最低。
3. 产出结构化**事件**：`event_id + before_frame + after_frame + change_regions + confidence + trigger_reason`。
4. 全部本地完成；原始帧**只驻留内存**，落盘/上传前必须过隐私处理。

**非目标（本轮不做）**
- 不做物品识别（那是云端 VLM）；
- 不做多物体跨帧追踪（那是 Identity Engine）；
- 不做鼠标/键盘/手的识别过滤（预留接口，见 §9.17）；
- 不做视频编码与回放。

### 9.2 模块边界（新建 `findy/edge/` 包）

| 模块 | 职责 | 输入 | 输出 | 依赖 |
|---|---|---|---|---|
| `capture_service.py` | 相机取流、重连、帧时间戳、帧缓冲 | 相机设备 | `Frame` | Picamera2 / OpenCV |
| `motion_compensator.py` | 抖动估计与补偿 | 相邻灰度帧 | 变换矩阵 / 抖动标志 | OpenCV |
| `change_features.py` | 多尺度帧差、分块 z-score、SSIM、pHash、梯度方向 | 两帧 | `FrameFeatures` | numpy/OpenCV |
| `region_analyzer.py` | 变化区域提取、形态学、轮廓合并、面积/长宽比过滤 | 差分图 | `Region[]` | OpenCV |
| `scene_model.py` | 参考帧 + 背景模型（中位数）+ 动态区域掩码 | 稳定帧序列 | `ReferenceFrame` / `DynamicMask` | numpy |
| `change_scorer.py` | 综合评分、门控、光照判别 | `FrameFeatures + Region[]` | `ChangeAssessment` | 纯计算 |
| `event_manager.py` | 状态机、持续性确认、合并、去重、冷却 | `ChangeAssessment[]` | `ChangeEvent` | SQLite |
| `keyframe_selector.py` | before/after 关键帧选择、隐私处理、落盘 | 事件 + 帧缓冲 | `before/after` 路径 | 现有 `PrivacyProcessor` |
| `upload_scheduler.py` | 上传授权、限速、预算、重试、幂等 | 事件 | `vision_jobs` | 现有 VLM |
| `reference_manager.py` | 参考帧更新策略、持久化 | 事件结果 | 参考帧 | SQLite + 文件 |

> 复用原则：**不重写已有能力**。隐私用 `findy/privacy.py`，质量用 `findy/imaging.py`，VLM 用 `findy/refactor/vision.py` + `findy/vlm/providers.py`，入库用 `findy/refactor/store.py`。

### 9.3 计算流程

```mermaid
flowchart TD
    F["相机帧 (1280×720, ~10-30fps)"] --> RB["环形缓冲（内存，仅最近 N 帧）"]
    RB --> DS["多尺度下采样<br/>S0=160×90 / S1=320×180 / S2=480×270"]
    DS --> MC{"抖动补偿<br/>phaseCorrelate"}
    MC -->|"可补偿"| WARP["对齐到参考帧"]
    MC -->|">8px 不可补偿"| CAMMOVE["标记 camera_moved<br/>刷新参考帧，不产生事件"]
    WARP --> G0["G0 静默门控：<br/>global SSIM ≥ T_ssim 且 无 tile 异常"]
    G0 -->|"通过（无变化）"| IDLE["记一帧稳定，返回"]
    G0 -->|"未通过"| RG["区域提取：<br/>absdiff → 自适应阈值 → 开/闭运算 → 轮廓 → 合并"]
    RG --> G1["G1 小区域保护：<br/>任一区域 z>6 且 area≥min → 候选"]
    G1 --> SC["综合评分 S + 类型分类<br/>（光照/线缆/真实变化）"]
    SC --> SM["事件状态机<br/>SUSPECT → CONFIRMING → CONFIRMED"]
    SM -->|"确认"| KF["关键帧选择：<br/>before=参考帧, after=稳定帧"]
    KF --> PR["隐私处理（仅这两帧）"]
    PR --> EV[("change_events 落库")]
    EV --> UP["上传调度：授权/限速/去重"]
    UP --> VLM["双图 VLM（before+after）"]
    VLM --> OBS["Observation / Identity / Memory"]
    EV --> REF["参考帧更新策略"]
```

### 9.4 事件状态机

```mermaid
stateDiagram-v2
    [*] --> STABLE
    STABLE --> SUSPECT: 变化候选出现（G1 通过）
    SUSPECT --> STABLE: 连续 2 帧无变化（瞬态：手/阴影经过）
    SUSPECT --> CONFIRMING: 变化持续 ≥ 2/3 帧且 ≥ 1.5s
    CONFIRMING --> CONFIRMED: 区域稳定（运动能量低）且 after 帧可取得
    CONFIRMING --> STABLE: 变化消失（恢复原状）
    CONFIRMED --> COOLDOWN: 已生成事件
    COOLDOWN --> STABLE: 冷却结束（默认 30s / 区域）
    COOLDOWN --> CONFIRMING: 冷却期内出现强变化（S > 1.5×阈值）
    STABLE --> REFRESH: 达到参考帧刷新条件
    REFRESH --> STABLE
```

**关键设计**：`SUSPECT → STABLE` 这条边是"手经过"的过滤器；`STABLE → REFRESH` 是"光照渐变"的出口（不产生事件）。

### 9.5 算法组合与逐步骤实现

| 步骤 | 算法 | 具体做法 | 为什么需要 |
|---|---|---|---|
| S1 | **多尺度灰度 + 分块差分** | 3 个尺度（160×90 / 320×180 / 480×270）；每尺度切 16×9 分块；每块算 `mean(absdiff)` | 全局均值会淹没小物体；分块保留空间局部性 |
| S2 | **自适应分块阈值** | 每块维护最近 30s 稳定帧的 `median` 与 `MAD`；`z = (block_diff − median) / max(MAD, ε)`；阈值 `z > 6` 或 `block_diff > 绝对下限` | 桌面不同区域噪声差异巨大（键盘区 vs 白墙），固定阈值必然两头不讨好 |
| S3 | **SSIM** | `cv2.quality.QualitySSIM_compute`（contrib 已装）在 480×270 上算全图 + 对每个候选区域算局部 SSIM | 结构相似度对光照变化比像素差稳健 |
| S4 | **pHash（DCT 感知哈希）** | 32×32 灰度 → DCT → 取左上 8×8 低频 → 中值二值化 → 64bit；汉明距离/64 | 极便宜的全局"是否同场景"预筛；**现有 `continuous.py:51` 只有 aHash，需补 DCT 版** |
| S5 | **区域提取** | `absdiff → threshold(自适应) → MORPH_OPEN(3×3) → MORPH_CLOSE(7×7) → findContours → boundingRect → 重叠合并` | 得到可比对的变化区域 |
| S6 | **抖动补偿** | `cv2.phaseCorrelate` 在 160×90 float32 上估计全局平移；`|shift|≤2px` 用 `warpAffine` 对齐；`>8px` 判 `camera_moved` | 固定机位也会有桌面/三脚架微振 |
| S7 | **光照判别** | 在"背景块"（低活动区）上拟合全局增益 `g` 与偏移 `b`：`cur ≈ g·ref + b`；残差小 → 光照事件；再看**梯度方向一致性**（Sobel 方向直方图），光照不改变方向分布 | 台灯开关/窗帘/显示器亮度是最大误报源 |
| S8 | **类型分类** | 结合区域形状/位置/持久性：`thin_elongated + high_freq` → 线缆；`whole_frame + 光照一致` → 光照；`region + 背景匹配` → 消失/揭示；其余 → `object_change` | 减少无意义上传 |
| S9 | **综合评分** | 见 §9.6 | 供上传优先级与阈值判断 |
| S10 | **持续性确认** | 变化在最近 3 次采样中命中 ≥2 次且跨度 ≥1.5s；且 after 帧的局部运动能量低于阈值 | 区分"手经过"与"东西被放下" |

### 9.6 综合评分设计

**门控（硬规则，不参与加权）**

```text
G0 静默：SSIM_global ≥ 0.97  且  max_tile_z ≤ 3  且  region_count == 0
         → 无变化，记稳定帧

G1 候选：存在 region 满足  (z ≥ 6  或  local_SSIM ≤ 0.90)  且  area ≥ min_area
         → 进入候选（即使 SSIM_global 很高，这就是"小区域保护"）

G2 太阳：光照解释度 ≥ 0.8（全局增益模型残差小 + 梯度方向一致）
         → 光照事件：刷新参考帧，不上传
```

**评分（0–1，用于优先级与置信度）**

```text
S = 0.35 · region_strength      # 最强区域的 z 值归一化
  + 0.25 · area_score           # min(1, area_ratio / 0.02)   面积越大越可信
  + 0.20 · persistence          # 命中次数 / 要求次数
  + 0.10 · global_change        # 1 − SSIM_global
  + 0.10 · structure_change     # 梯度方向差异（区分光照）

confidence = S（同时作为 change_events.confidence）
upload_priority = S + 0.2·(区域包含已知物品类别)   # 第二版接 NPU 后启用
```

> **所有阈值必须标定，不得直接照搬**。标定方法见 §9.16。

### 9.7 小区域变化保护（对应"小物品消失不被忽略"）

1. **判定不看全局**：G1 允许多尺度任一层命中即成为候选，全局 SSIM 只用于"静默"判断，**不能否决候选**。
2. **多尺度回投**：细尺度（480×270）检出的区域回投到 160×90 时，用该格子周围 3×3 邻域的**最大** z 值放大，避免下采样淹没。
3. **最小面积按原图算**：`min_area_px = max(12, 0.0002 × W × H)`（1280×720 → ≥185 px，约 14×14）。参数可调，默认偏小以满足"宁多勿漏"。
4. **细长结构特殊处理**：`aspect_ratio > 8 且 area < 0.1%` 的区域降权 0.5（线缆/笔），但不丢弃。
5. **ROI 二次精算**：只对候选区域做高分辨率（原图）SSIM/梯度分析，避免全图多分块带来的 3.75× 开销（历史实验教训：`docs/audit/roi_multiscale_experiment.md:12-42`）。

### 9.8 光照变化 vs 真实移动

| 现象 | 判别特征 | 处置 |
|---|---|---|
| 全局亮度/色温变化（开灯、日落） | 全局增益模型残差小 + 梯度方向分布不变 + 变化覆盖 >60% 画面 | 刷新参考帧，**不上传** |
| 局部反光/过曝（屏幕、金属） | 高亮区饱和度骤降 + 区域贴合高亮块 + 边缘不变 | 区域降权，需持续 >3s 才确认 |
| 阴影移动 | 低对比度、软边缘、随时间平移 | 需持续且区域稳定才确认 |
| 真实物品移动 | 局部结构变化（梯度方向改变）+ 区域稳定 + 背景匹配 | 正常事件 |

**实现要点**：所有判别都在**灰度 + 梯度**上做，成本极低；颜色仅用于辅助（HSV 直方图变化）。

### 9.9 线缆摆动 / 高频误触发抑制

1. **动态区域掩码（学习型）**：每块维护"帧间变化占空比"（最近 7 天 EMA）；占空比 > 0.3 的块标记为 `dynamic`，其 `z` 阈值 ×3、持续性要求 ×2.5。键盘/鼠标/线缆区会自动进入该掩码。
2. **静态 ROI 排除**：复用 `config/zones.yaml` 的固定分区，允许用户标注"高频活动区"。
3. **形状先验**：细长（aspect>8）+ 面积小 → 降权。
4. **不追求"完全消除"**：按优先级 C，宁可偶尔多报，也不用高阈值把真实变化一起挡掉。

### 9.10 遮挡 / 消失 / 重现（重点）

```mermaid
flowchart LR
    R["参考帧 R<br/>（上一次稳定场景）"] --> D{"当前帧 vs R"}
    B["背景模型 B<br/>（长时间中位数，含被遮挡区域的历史颜色）"] --> D
    D -->|"区域从'有物体'变为'背景色'"| E1["消失事件<br/>type=disappeared"]
    D -->|"区域与 R 不同但与 B 匹配"| E2["揭示事件<br/>type=revealed<br/>（原本被挡住的物品露出来）"]
    D -->|"区域与 R、B 都不同"| E3["新增/移动事件<br/>type=object_change"]
    E1 --> M["事件合并：<br/>相邻区域 + 8s 内 → 一个事件<br/>change_regions 同时包含消失区与揭示区"]
    E2 --> M
    E3 --> M
```

- **背景模型**：对最近 N=20 个**稳定帧**做逐像素中位数（比 MOG2 更抗噪、无需调参），每 10 分钟或光照刷新时重建。
- **"消失"判定**：区域在 R 中与 B 差异大（有物体），在当前帧与 B 接近（变成背景）→ 消失。
- **"揭示"判定**：区域在 R 中与 B 接近（背景），在当前帧与 B 差异大 **且** 该区域在 R 中曾被标记为"被遮挡"→ 揭示。若无法判断，归为 `object_change` 并在 prompt 里让 VLM 判断。
- 这一机制直接回答"一个物品被拿走后，如何识别原本被它遮挡的其他物品重新出现"：**不只报告消失，同时把"新露出的区域"作为同一个事件的 `change_regions` 送给 VLM**。

### 9.11 参考帧管理策略

| 规则 | 条件 | 动作 |
|---|---|---|
| R1 事件后更新 | 事件确认且 after 帧稳定 | 参考帧 := after 帧（保留上一版 1 份） |
| R2 周期性刷新 | 连续稳定 ≥30 分钟 | 刷新（对抗缓慢漂移） |
| R3 光照刷新 | 光照解释度 ≥0.8 | 刷新，不产生事件 |
| R4 相机移动 | `camera_moved` 或重连 | 强制刷新，丢弃旧背景模型 |
| R5 禁止更新 | 运动爆发中 / 事件确认中 / 隐私失败 | 不更新 |
| R6 持久化 | 每次刷新 | 存 `data/reference/{camera_id}/ref.jpg`（**已打码**）+ DB 元数据（hash/ts/尺寸） |
| R7 内存原件 | 变化检测需要原始帧 | 原始参考帧**只驻留内存**，进程重启后从最近一张打码参考 + 新帧重建（或直接以新帧重建） |

> **隐私红线**：原始参考帧不落盘。落盘的参考帧一律是隐私处理后的版本；变化检测用内存原件是为了避免"打码区域边界变化"被误判为物品变化。

### 9.12 事件确认与去重

| 机制 | 规则 |
|---|---|
| 持续性确认 | 3 次采样内 ≥2 次命中，且跨度 ≥1.5s |
| 稳定确认 | after 帧的区域运动能量低于阈值（避免拍到"正在移动"的模糊帧） |
| 区域合并 | 区域 IoU > 0.2 或中心距 < 0.08（归一化）→ 同一事件 |
| 时间合并 | 同一区域簇 8s 内的连续变化 → 同一事件 |
| 事件指纹 | `sha256(camera_id + 区域簇质心量化(0.02) + 变化类型 + before_pHash)`，写入 `dedupe_key`（唯一索引） |
| 冷却 | 每区域 30s；冷却期内需 `S > 1.5×阈值` 才能开新事件 |
| 上传去重 | 同一 `dedupe_key` 已上传成功 → 只更新事件时间，不重复上传 |
| 内容去重 | after 帧与上次已上传帧的 pHash 汉明距离 < 0.05 → 跳过 |

### 9.13 关键帧选择

| 帧 | 定义 | 分辨率 | 处理 |
|---|---|---|---|
| `before_frame` | 事件开始前的**最后一个稳定参考帧**（即 R） | 原始采集分辨率（建议 1280×720；Camera V2 可 1920×1080） | 隐私处理 → 存 `data/images/.../evt_{id}_before.jpg` |
| `after_frame` | 变化确认后的**稳定帧**（区域不再移动） | 同上 | 隐私处理 → 存 `.../evt_{id}_after.jpg` |
| `change_regions` | 归一化 bbox 列表（可含 1–8 个） | — | 存 `change_events.regions_json` |
| 可选 `crop` | 变化区域原分辨率裁剪（每区域 ≤1 张） | 原分辨率 | **仅作补充**，不作为主证据（物品密集时局部缺上下文） |
| 可选 `wide_context` | 若 before/after 都过曝或模糊，补一张 3s 后的帧 | 同上 | 提升 VLM 可读性 |

> **关键约束（来自任务要求）**：云端识别**优先保留完整画面语义上下文**，局部裁剪只作补充。因此默认上传 before+after 两张整图。

### 9.14 数据模型（新增表，设计稿，本轮不执行）

```sql
-- 变化事件（新表，建议 schema v9）
CREATE TABLE IF NOT EXISTS change_events (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  event_uid         TEXT NOT NULL UNIQUE,
  camera_id         INTEGER NOT NULL,
  event_type        TEXT NOT NULL,          -- object_change|disappeared|revealed|mixed|camera_moved|illumination
  state             TEXT NOT NULL,          -- suspected|confirming|confirmed|uploaded|skipped|failed|archived
  started_at_utc    TEXT NOT NULL,
  confirmed_at_utc  TEXT,
  before_capture_id INTEGER,
  after_capture_id  INTEGER,
  before_path       TEXT,
  after_path        TEXT,
  regions_json      TEXT NOT NULL,          -- [{x,y,w,h,area,z,type}]
  scores_json       TEXT NOT NULL,          -- {region_strength,area,persistence,ssim,phash,gain}
  confidence        REAL NOT NULL,
  trigger_reason    TEXT NOT NULL,          -- tile_z|ssim_drop|area|persistence|revealed
  dedupe_key        TEXT NOT NULL,
  vision_job_id     INTEGER,
  vision_result_uid TEXT,
  created_at_utc    TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_change_events_dedupe ON change_events(dedupe_key);
CREATE INDEX IF NOT EXISTS idx_change_events_state ON change_events(state, id DESC);
CREATE INDEX IF NOT EXISTS idx_change_events_time ON change_events(confirmed_at_utc DESC);

-- 参考帧元数据（新表）
CREATE TABLE IF NOT EXISTS reference_frames (
  camera_id      INTEGER PRIMARY KEY,
  path           TEXT NOT NULL,             -- 已打码
  width          INTEGER, height INTEGER,
  phash          TEXT,
  captured_at_utc TEXT NOT NULL,
  updated_reason TEXT NOT NULL,             -- event|periodic|illumination|camera_moved
  prev_path      TEXT
);

-- 位置模型（§6.3 设计）
CREATE TABLE IF NOT EXISTS position_estimates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  object_uid TEXT NOT NULL,
  position_json TEXT NOT NULL,
  confidence REAL NOT NULL,
  basis TEXT NOT NULL,                      -- nn|region|last_seen
  created_at_utc TEXT NOT NULL,
  expired_at_utc TEXT
);
```

另需给 `objects` 增加 `last_seen_position_json`、`last_seen_at_utc`、`position_confidence`；给 `observations` 增加 `change_event_uid`（可选，便于追溯"这条观察来自哪次变化"）。

### 9.15 CPU / NPU 分工与性能预算

见 §7.4 与 §8.2。**第一版全部 CPU**；预算目标：

| 场景 | 目标 | 说明 |
|---|---|---|
| 常态采样 | 1 fps 分析，单核占用 ≤10% | 25–45ms/次（估） |
| 事件爆发 | 5–10 fps 分析，单核 ≤50% | 只在 SUSPECT/CONFIRMING 期间 |
| 单事件处理 | 隐私 ≤1.5s + 落盘 ≤100ms | 不含云端 |
| 常驻内存 | ≤1.2 GB RSS | 不含突发 |
| 24h 稳定 | 无重启、无内存增长 | soak 验收 |

### 9.16 可调参数与实验标定方案

**参数表（全部进 config，不写死）**

| 参数 | 默认（建议起点） | 作用 | 标定方式 |
|---|---|---|---|
| `sample_interval_stable_s` | 1.0 | 常态采样间隔 | 用"拿起→放下"最短动作时长（实测 ≥2s）反推，需 ≤动作时长/2 |
| `sample_interval_burst_s` | 0.2 | 爆发期间隔 | 受相机帧率约束 |
| `tile_grid` | 16×9 | 分块粒度 | 与最小物品尺寸匹配 |
| `tile_z_threshold` | 6.0 | 分块异常阈值 | 在"无人/无变化"30 分钟录像上算 z 分布，取 99.9 分位 |
| `tile_abs_floor` | 3.0（灰度级） | 噪声地板 | 同上 |
| `min_area_ratio` | 0.0002 | 最小变化面积 | 用最小目标（耳机、钥匙）实测像素数 |
| `ssim_silence` | 0.97 | 静默门限 | 同上分布 |
| `ssim_local_regional` | 0.90 | 局部结构阈值 | 标定 |
| `persist_hits` / `persist_span_s` | 2/3 次, 1.5s | 持续性 | 用"手经过"样本标定 |
| `merge_region_iou` | 0.2 | 区域合并 | 经验值，可调 |
| `merge_window_s` | 8.0 | 时间合并 | 用户操作节奏 |
| `cooldown_s` | 30.0 | 冷却 | 防重复上传 |
| `dedupe_hamming` | 0.05 | 内容去重 | 同场景多帧实测 |
| `illum_explained_ratio` | 0.8 | 光照判别 | 开灯/关灯样本 |
| `dynamic_zone_duty` | 0.3 | 动态区占空比 | 7 天运行自动学习 |
| `ref_refresh_min` | 30 | 参考帧周期刷新 | 经验 |

**标定流程（离线，用录制数据）**

1. 录制 3 段数据：① 静态 30 min（算噪声分布）② 标准操作 20 次（放/取/移动/遮挡）③ 干扰集（开灯/关灯/拉窗帘/挥手/线缆移动/人走过）。
2. 用 `tools/eval_dataset.py` 的框架生成 GT（事件时间 + 区域 + 类型）。
3. 扫参：对每个参数在合理区间网格搜索，目标是 **Recall@事件 ≥0.95 且 每小时误报 ≤5**（优先级 C 下的推荐目标，待用户确认）。
4. 输出 `config/change_detection.yaml` + 标定报告（含 ROC/PR 曲线、每个场景的失败样本）。
5. **跨相机/跨光照复标**：Camera V2 与 USB 摄像头视野/噪声不同，必须各标一次。

### 9.17 预留：交互设备过滤接口（本轮不实现）

设计三个扩展点，避免未来改动核心：

```text
1) ZoneFilter：按 config/zones.yaml 的区域 ID 屏蔽/降权（如"键盘+鼠标区"）
2) ClassFilter：变化区域内若为 mouse/keyboard/hand（需 NPU 检测），直接丢弃
3) ActivityThrottle：动态区占空比 > 阈值时，该区域采样降频而非全局降频
```

对应配置预留：

```yaml
change_detection:
  zone_filters: []            # [{zone_id: 3, action: suppress|downweight, factor: 0.2}]
  class_filters: []           # [{classes: [鼠标, 键盘], action: suppress}]
  activity_throttle:
    enabled: false
    max_duty_cycle: 0.5
```

---

## 10. 复杂桌面场景测试设计

### 10.1 关于用户提供的基准照片

**明确报告：本轮无法访问用户提供的真实桌面照片。**
- 仓库内未发现被明确指定为"复杂桌面基准"的图片文件；`data/screenshots/*` 均是网页 UI 截图，`data/raw_coco/*` 是 COCO 通用图片，`datasets/real_esp32_m1/` 是历史 800×600 真机图，`tests/fixtures/privacy_bus.jpg` 是公交场景。
- 因此本报告**没有**用该照片做任何测试，**没有**依据它得出任何参数结论；所有阈值均为"建议起点 + 待标定"。
- 下一阶段第一步：把该照片（及其后续多张）纳入 `datasets/desk_complex/`，作为**所有视觉算法的主验收集**。

### 10.2 场景矩阵（必须覆盖）

| 族 | 场景 | 目的 | 期望 |
|---|---|---|---|
| A 小物品 | 耳机/钥匙/优盘被拿起、放下、平移 10cm | 小区域召回 | 全部触发，区域正确 |
| B 遮挡 | 大盒子上放小物 → 大盒子移走 → 小物露出 | 揭示事件 | 一个事件，含两个区域 |
| C 密集堆叠 | 5–10 件互相遮挡的物品依次移动 | 区域分离 | 不漏、不并 |
| D 相似物品 | 两支同款笔、两个同色充电器互换位置 | 身份混淆 | 事件触发；身份应"待确认"而非误关联 |
| E 光照 | 开灯/关灯/拉窗帘/显示器亮度变化 | 光照判别 | 不产生上传事件 |
| F 干扰 | 手经过、线缆摆动、风扇、窗外车灯 | 误报抑制 | 误报率 ≤ 目标 |
| G 相机 | 三脚架轻碰、桌面震动、USB 重插 | 抖动/断连 | 不误判为物品变化；能自动恢复 |
| H 长时间 | 24h 连续运行 + 一次断电 | 稳定性 | 无重启、无内存增长、恢复后参考帧正确 |

### 10.3 标注与指标

**标注格式**（每段视频/每帧序列）：

```json
{
  "session_id": "...", "camera": "usb_1080p|imx219",
  "events": [
    {"t_start_s": 12.3, "t_end_s": 15.0,
     "type": "object_moved|object_removed|object_added|revealed|occluded",
     "regions": [[x1,y1,x2,y2]],
     "item_labels": ["黑色无线耳机盒"],
     "area_ratio": 0.0031}
  ],
  "distractors": [{"t": 30.0, "type": "hand|light|cable|person"}]
}
```

**指标**

| 指标 | 定义 | 建议目标（待确认） |
|---|---|---|
| Event Recall | 真实事件被检出比例 | ≥ 95%（小物品 ≥ 90%） |
| Region IoU | 检出区域与 GT 的 IoU | ≥ 0.5 占 80% |
| False Trigger Rate | 每小时误触发事件数 | ≤ 5/h |
| Upload Precision | 上传事件中"确有变化"的比例 | ≥ 90% |
| Upload Reduction | 相对"固定间隔全量上传"的降幅 | ≥ 90% |
| Confirm Latency | 变化发生到事件确认 | ≤ 3 s |
| Identity Continuity | 事件后身份正确关联比例 | ≥ 90%（需先补外观向量） |
| Resource | 单核占用 / RSS / 温度 | ≤50% / ≤1.2GB / ≤75°C |

### 10.4 测试执行方式

1. **离线回放优先**：先把录制数据做成 `replay` 源（`[C] findy/sources.py:155-251` 已支持），在 PC 上跑通算法，再上 Pi 复跑同一数据集，**同一份 GT 对比两次结果**（可证明"算法没问题，只是变慢"）。
2. **在线真机**：Pi + 相机固定机位，按场景矩阵逐条执行，录屏 + 事件导出。
3. **故障注入**：拔相机、拔网线、断电、塞满磁盘、VLM 返回 500，逐项验证降级与恢复。
4. **反作弊要求**（吸取历史教训）：禁止只统计"成功案例"；每个 PASS 必须附"如何证伪"的证据（日志/导出 JSON（含 sha256）/截图）。

---

## 11. 关键帧上传和事件调度方案

### 11.1 上传契约（正式选择：变化前后两张关键照片）

```json
{
  "event_id": "evt-20261127T041500Z-7f3a",
  "camera_id": 1,
  "captured_at_utc": "2026-11-27T04:15:02Z",
  "before_frame": {"capture_id": 31201, "sha256": "...", "width": 1280, "height": 720},
  "after_frame":  {"capture_id": 31202, "sha256": "...", "width": 1280, "height": 720},
  "change_regions": [{"x": 0.31, "y": 0.52, "w": 0.14, "h": 0.11, "area": 0.0154, "type": "object_change"}],
  "confidence": 0.86,
  "trigger_reason": "tile_z|ssim_local|persistence|revealed",
  "scores": {"region_strength": 0.91, "area": 0.77, "persistence": 1.0, "ssim_global": 0.93},
  "privacy": {"status": "passed", "regions": [], "method": "yolo_privacy+haar"},
  "optional_crops": ["data/crops/evt_.../r0.jpg"]
}
```

### 11.2 双图能力已存在（关键复用点）

- `VlmRequest` **已支持第二张图**：`image_bytes_b` 字段 + provider 组装两条 `image_url`。`[C] findy/vlm/providers.py:145-165,576-586`
- **双图 prompt 已写好**：`VLM_PAIR_PROMPT`（"同一场景两次观察（图 A、图 B）"，输出 `detections / candidate_matches / event_hypothesis / uncertainty / evidence_level / same_object / position_changed`）。`[C] findy/vlm/providers.py:73-92`
- **双图 schema 校验已写好**：`validate_vlm_payload` 已支持 `same_object` / `position_changed` / `candidate_matches`。`[C] findy/vlm/providers.py:238-312`
- **离线 benchmark 与测试已存在**：`findy/vlm/pair_benchmark.py`、`tests/test_vlm_pair.py`（3 例，断言"请求体含两张图"）。`[C]`
- **缺口**：`findy/refactor/vision.py` 只调用单图 `analyze_vision`，**从未使用 `image_bytes_b`**；pair 能力从未接入正式链路。`[R] grep`

> 结论：**"上传变化前后两张"不是从零开发，而是把已有的一半接上另一半**，工作量远小于预期。

### 11.3 上传调度器设计

```mermaid
flowchart LR
    EV["change_events(confirmed)"] --> AUTH{"设备级上传授权？<br/>v2_cloud_upload_authorized"}
    AUTH -->|"否"| SKIP["state=skipped<br/>本地保留事件，不上传"]
    AUTH -->|"是"| BUDGET{"预算/限速允许？"}
    BUDGET -->|"否"| DEFER["state=pending<br/>退避重试"]
    BUDGET -->|"是"| DEDUP{"dedupe_key 已上传？"}
    DEDUP -->|"是"| MERGE["合并事件，跳过"]
    DEDUP -->|"否"| ENQ["enqueue vision_jobs(pair)"]
    ENQ --> VLM["VLM 双图"]
    VLM -->|"ok"| RES["vision_results + observations<br/>+ identity + memory"]
    VLM -->|"失败"| RETRY["指数退避，最多 3 次<br/>超限 state=failed，保留关键帧 7 天"]
```

**调度规则**

| 规则 | 值（可调） | 说明 |
|---|---|---|
| 最小上传间隔 | 20 s | 防爆 |
| 每小时上限 | 30 | 可配置；超限进入排队 |
| 每日预算 | 由用户设定（元） | 复用 `VlmProvider` 预算机制（注意：当前预算是**内存态**，不持久化，需改为 DB 账本）`[C]` |
| 重试 | 指数退避 0.5/1/2s，最多 3 次 | 复用 provider 现有重试 |
| 失败保留 | 关键帧保留 7 天 | 便于人工复核 |
| 幂等 | `vision_jobs.capture_id UNIQUE` + `vision_results` 幂等 | **需修 v8 非幂等缺陷**（历史审计已列为 P0）`[H]` |

### 11.4 上传内容与隐私

| 内容 | 是否上传 | 说明 |
|---|---|---|
| before/after 整图（已打码） | ✅ 默认 | 保留完整语义上下文 |
| 变化区域裁剪 | ⚠️ 可选 | 仅当整图模糊/过曝时补 |
| 原始帧 | ❌ 永不上传 | 内存即焚 |
| 区域坐标/置信度/触发原因 | ✅ 随事件元数据 | 供云端/前端解释 |
| 历史记录/其它帧 | ❌ | 只传本次事件 |

> 必须保留现有 fail-closed：隐私处理失败 → 整图涂黑且 `processing_status=failed`，**绝不入队**。`[C] findy/refactor/capture.py:112-113,186-192`

### 11.5 从"识别结果"到业务链的衔接

```mermaid
sequenceDiagram
    participant E as 事件
    participant V as VLM(双图)
    participant O as Observation
    participant I as Identity
    participant M as Memory

    E->>V: before + after + regions + metadata
    V-->>E: detections(after) + same_object / position_changed / event_hypothesis
    E->>O: 为 after 帧每条 detection 建 observation<br/>（带 change_event_uid）
    E->>O: 为"消失"生成 removed 观察（可选，type=disappeared）
    O->>I: evaluate_observation（先用 event_hypothesis 做候选提示）
    I->>M: linked → refresh_object / 位置更新
    I-->>E: unresolved/candidate → 待确认队列
```

**设计要点**：`same_object / position_changed` 是 VLM 给出的**弱证据**，只能作为 Identity 的加分项或候选提示，**不能直接决定身份**（现有 prompt 已明确"你不能独立决定物品实例身份"`[C] providers.py:85`）。这既保护了原有业务逻辑，也避免把 VLM 幻觉写进用户记忆。

---

## 12. Windows 桌面应用迁移方案

### 12.1 当前前端结构（实测）

| 维度 | 事实 | 证据 |
|---|---|---|
| 技术栈 | **原生 JS + 手写多页静态 HTML（MPA）**，无框架、无构建系统、无打包器 | `[C] web/` 无 `package.json/vite/webpack/tsconfig` |
| 页面 | 10 个 HTML：index / observe / items / unknown / logs / settings / lab / workbench / vlm_config / mobile | `[C] web/*.html` |
| 入口脚本 | `app.js`（**5,273 行 / 200 KB**，152 个顶层函数 + 全局 `state`）、`workbench.js`、`unknown.js` | `[C]` |
| 托管方式 | FastAPI `FileResponse` 逐页返回 + `/static`、`/brand` 挂载；**无服务端模板** | `[C] findy/api.py:467-510` |
| 状态管理 | 单全局对象 `state`（29 字段）+ 少量模块级 `let`；`localStorage` 仅 1 处（items 明暗主题） | `[C] app.js:3-29,3068` |
| 刷新机制 | **每 6 秒全量轮询**；无 WebSocket/SSE | `[C] app.js:5256-5270` |
| 请求封装 | 单一 `api(path)`，`fetch(相对路径)`，**无 API base、无 CORS、无认证** | `[C] app.js:67-77` |
| 图片 URL | 全部**根相对**（`/api/v2/captures/{id}/image`） | `[C] app.js:2058,3225` |
| 资源体积 | `web/` 5.15 MB（其中 PNG 4.65 MB） | `[R]` |
| 品牌资产 | 全套 SVG + 8 尺寸 PNG + 多尺寸 ico + OG 图（可直接做 Tauri 图标） | `[C] web/public/brand/` |

### 12.2 目标形态与关键决策

**新架构下后端在 Pi 上**，因此前端不再"同源"——这一条决定了方案选择：

| 方案 | 做法 | 前端改动 | 优点 | 缺点 | 推荐 |
|---|---|---|---|---|---|
| **A：Tauri 窗口直连 Pi 的 Web UI** | 窗口加载 `http://{pi-ip}:8765/`，前端完全不动 | **0 行** | 最快；66 个无扩展名链接/78 个根路径资源全部照旧 | UI 由 Pi 提供；需信任局域网；离线无壳 | ✅ **一期首选** |
| **B：前端打进安装包 + 远端 API** | `web/` 作为 `frontendDist`，注入 `API_BASE`，Pi 加 CORS | 改 66 个链接 + 78 个资源路径 + `api()`/图片 URL | 离线可开壳、CSP 可控、Pi 不暴露 UI | 2–3 人日 + 回归风险 | 二期可选 |
| C：Electron | 同上但用 Electron | 同 B | 生态成熟 | 体积/内存大、无明确收益 | 不推荐 |

**推荐路径**：一期用 A（把"桌面化"与"边缘化"解耦，先拿到可用产品），二期视安全需要再评估 B。

> 注意：`frontend-audit` 子审计曾建议"Tauri + 本地 Python sidecar"，那是**后端仍在 Windows** 的假设。新架构后端在 Pi，**这个 sidecar 完全不需要**——反而省掉 PyInstaller 打包 250–500MB 的最大工程量。

### 12.3 Tauri 2 能力对照（全部为官方能力）

| 需求 | Tauri 2 方案 | 状态 |
|---|---|---|
| 独立窗口 | `WebviewWindowBuilder` + `WebviewUrl::External("http://{pi}:8765")` | ✅ 官方 |
| 固定任务栏/开始菜单 | MSI(WiX)/NSIS 安装包 | ✅ 官方 `[V]` |
| 系统托盘 | **内置 `TrayIcon`**（非插件） | ✅ 官方 `[V]` |
| 桌面通知 | `@tauri-apps/plugin-notification`（Windows ✓） | ✅ 官方插件 `[V]` |
| 开机自启 | `tauri-plugin-autostart`（注册表 Run 项） | ✅ 官方插件 `[V]` |
| 自动更新 | `tauri-plugin-updater`（NSIS/MSI） | ✅ 官方插件 `[V]` |
| 单实例 | `tauri-plugin-single-instance` | ✅ 官方插件 |
| 窗口状态记忆 | `tauri-plugin-window-state` | ✅ 官方插件 |
| 依赖 | **WebView2 运行时**（Win10/11 通常已内置） | ✅ 官方 `[V]` |
| 当前版本 | tauri-cli 2.12.6（2026-11-18） | `[V]` |

### 12.4 桌面端 ↔ Edge Core 通信

```mermaid
graph LR
    subgraph DESK["Windows 桌面（Tauri 2）"]
        W["WebView2<br/>加载 Pi 的 web UI"]
        R["Rust 壳<br/>托盘/通知/自启/更新"]
        S["安全存储<br/>设备令牌（DPAPI）"]
    end
    subgraph PI["Raspberry Pi 5（Edge Core）"]
        API["FastAPI<br/>/api/v2/* + 静态 UI"]
        AUTH["鉴权中间件<br/>Bearer device-token"]
        SRV["采集/变化检测/VLM 调度/SQLite"]
    end
    W -->|"HTTP 局域网<br/>Bearer token"| AUTH --> API
    R -->|"可选：本机通知<br/>（由页面事件触发）"| W
    S --> W
```

| 议题 | 方案 |
|---|---|
| **认证** | 当前**无认证**（`[C]` 无任何 auth 中间件）。必须新增：Pi 首次启动生成 6 位配对码（显示在本地屏幕/Web），桌面输入后换发长期 `device_token`（HMAC-SHA256，绑定 device_id），所有 `/api/v2/*` 与图片端点校验 Bearer；令牌存 Windows DPAPI（Tauri `stronghold`/keyring），不进代码库 |
| **局域网发现** | Pi 侧 avahi/mDNS 广播 `_findy._tcp`（`hostname.local:8765`）；桌面启动先 mDNS 扫描，失败回退"上次地址"→"手动输入 IP"；提供二维码（现有 `mobile.html` 已有手机配对思路可复用） |
| **断连与恢复** | 心跳 `GET /api/v2/health` 每 5 s；连续 3 次失败 → 进入离线态（托盘变灰 + 通知一次）；指数退避重连（5s→10s→30s→60s 上限）；恢复后自动刷新当前页 |
| **离线体验** | 一期：窗口显示"离线"占位页（可选上次缓存的 items 列表）；二期方案 B 可做只读缓存 |
| **不要做的事** | 桌面端**不承担**摄像头采集、视觉算法、VLM 调用、数据库；关闭桌面不影响 Pi（Pi 是 systemd 常驻） |

### 12.5 前端需要调整的点（一期几乎为零）

| 项 | 一期（方案 A） | 二期（方案 B） |
|---|---|---|
| 页面/组件 | 不改 | 不改 |
| `api()` 封装 | 不改（相对路径） | 注入 `API_BASE` |
| 图片 URL | 不改 | 前缀 `API_BASE` |
| 66 个无扩展名链接 | 不改（Pi 的 FastAPI 路由处理） | 改为 `xxx.html` 或加 SPA fallback |
| 78 个 `/static`、`/brand` 绝对路径 | 不改 | 改为相对或注入 |
| `mobile.html` | 从桌面导航隐藏（保留给手机浏览器） | 剔除打包 |
| `workbench.html` | 隐藏到"开发者"入口 | 同 |
| CORS | 不需要 | 需要白名单 |
| CSP | 由 Pi 侧可选加响应头 | Tauri 配置 CSP + 5 处 inline script 需 hash/`unsafe-inline` |

### 12.6 打包、安装与更新

| 项 | 方案 |
|---|---|
| 安装包 | **NSIS `-setup.exe`**（用户可双击安装、可选目录）或 MSI(WiX)（企业部署） |
| 图标 | 用现有 `findy-app-{32,128,256}.png` + `favicon.ico`，`cargo tauri icon` 生成 `.ico/.icns` |
| 签名 | 代码签名证书（无签名会触发 SmartScreen 警告，需评估） |
| 更新 | `tauri-plugin-updater` 指向自托管更新端点（或 GitHub Releases），签名校验 |
| Pi 侧更新 | 与桌面端解耦：`git pull` + systemd restart + 数据库迁移（受控、可回滚） |
| 版本兼容 | 桌面端启动时读 `GET /api/v2/health` 的 `architecture` 字段（当前返回 `v8` `[R]`），做最低版本校验并在不兼容时提示升级 |

### 12.7 工作量估算（人日）

| 任务 | 估时 |
|---|---|
| Tauri 2 工程骨架（窗口/托盘/单实例/自启/图标） | 2–3 |
| 直连 Pi + 启动健康检查 + 离线态 | 1–2 |
| 设备配对 + Bearer 鉴权（Pi 侧中间件 + 桌面存储） | 2–3 |
| mDNS 发现 + 手动地址回退 | 1–2 |
| 通知/更新/安装包/签名 | 2–3 |
| 跨机冒烟（五页 + 图片 + 6s 轮询稳定性） | 1–2 |
| **合计（一期）** | **9–15 人日** |

---

## 13. 数据库迁移方案

### 13.1 现状（只读实测）

| 项 | 事实 |
|---|---|
| 库文件 | `data/findy.sqlite` 126,435,328 B（120.58 MiB），`page_size=4096`，**WAL**，`user_version=8`，`integrity_check=ok`，`foreign_key_check` 0 违规 |
| 空间浪费 | `freelist_count=13,469`（**52.6 MiB / 43.6%**）——一次清理脚本删除 14,190 条 observation 后 VACUUM 未生效 |
| 表 | 43 张（旧 29 / 新 14 代际划分见 §2 与 `schema.sql:519-523`） |
| 关键行数 | captures 30,081；objects 407；observations 2,214；identity_candidates 1,356；legacy_id_map 2,631；migration_runs 1；position_samples 1,439；vlm_observations 4,036；vision_results 59 |
| 迁移锚点 | `migration_runs` 单条 `v8.0 / done / 2026-11-23T05:16:30Z`；stats 记录 388 legacy tracks → 377 unconfirmed objects、1,855 observations |
| 媒体 | 67,426 文件 / 3,878.6 MB（images 1,026.1 / originals 511.1 / long_observe 1,948.8 / crops 29.5 / memory_fifo 1.0） |
| 路径 | **全部反斜杠**；**3,839 条绝对路径**（`D:\…`）；`objects.cover_path` 19 条中 **18 条已断链**；其余路径 0 缺失 |
| 备份现状 | `backup.py` 的备份**不含 images/crops/originals**（只含 db + user_logs + object_covers + memory_fifo）`[C] backup.py:1-8`；现存 8 个 db 备份共 150.5MB |
| 重要发现 | `.tmp_store/findy_before_cleanup_20261125_121032.sqlite`（120.58MB）中 observations=**16,404**、captures=**31,024**，比当前库多 14,190 条观测 —— **这是唯一能反悔那次清理的资产** |

### 13.2 迁移目标与硬约束

| 约束 | 要求 |
|---|---|
| 不丢历史档案 | objects/observations/identity_candidates/claims/identity_events/legacy_id_map 全部保留 |
| 不破坏关联 | `observations.object_uid`、`object_tracks`、`observation_tracks` 引用完整（当前孤儿引用 0） |
| 不重置记忆 | `migration_runs` 保持 done，**禁止二次触发 v8 迁移**；1,855 条 legacy 观测保持 `legacy_unverified` |
| 可验证 | 行数 + 覆盖率 + 媒体存在性 + `integrity_check` 四类校验 |
| 可回滚 | Windows 机器保持 master 至少 2 周；每一步失败可回到快照 |
| 不自动执行 | 本轮不迁移；实施阶段也必须人工确认每一步 |

### 13.3 迁移流程（设计）

```mermaid
flowchart TD
    S0["0. 冻结：停服务、确认无进程持库"] --> S1["1. PRAGMA wal_checkpoint(TRUNCATE)"]
    S1 --> S2["2. sqlite3 .backup 生成 findy_final_{stamp}.sqlite<br/>+ integrity_check + sha256"]
    S2 --> S3["3. 媒体冷拷：rsync -a / robocopy<br/>data/images, crops, originals, memory_fifo, long_observe(可选)"]
    S3 --> S4["4. Pi 上解包到 /opt/findy/data<br/>保持 data/ 内部相对布局"]
    S4 --> S5["5. 路径重写（独立事务、独立可回滚）"]
    S5 --> S6["6. init_schema()：补列/补索引，user_version 保持 8"]
    S6 --> S7["7. 校验：行数/覆盖率/媒体存在性/integrity"]
    S7 --> S8["8. 清运行态：processing_jobs / vision_jobs / capture_tasks"]
    S8 --> S9["9. 起服务（systemd），验证 /api/v2/health + 新采集"]
    S9 -->|"失败"| R["回滚：恢复 DB 快照 + 媒体原副本"]
```

### 13.4 路径重写规则（关键步骤）

| 字段 | 现状 | 重写规则 |
|---|---|---|
| `captures.file_path` / `original_path` / `enhanced_path` | 相对 + `\`（30,081 / 5,934 / 3,239） | `\` → `/` |
| `observations.image_path` | 1,855 条 `D:\…` 绝对 + 359 条相对 | `D:\\Findyy\\data\\` → `/opt/findy/data/`，其余 `\`→`/` |
| `detections.crop_path` | 1,855 条绝对 | 同上 |
| `position_samples.roi_path` | 129 条绝对 | 同上 |
| `objects.cover_path` | 19 条相对（18 条断链） | `\`→`/`；断链标记为 NULL 或保留（需用户确认） |
| `long_observe` 引用 | 24,081 条 | 取决于是否随迁（1.9GB；建议随迁，否则 history 页失效） |

**安全做法**：先 `SELECT count(*)` 统计预期行数并记录；在一个事务内 `UPDATE` 并检查 `changes()` 与预期一致；不一致立即 `ROLLBACK`。

### 13.5 校验清单（必须全过才算成功）

| # | 校验 | 期望 |
|---|---|---|
| 1 | 43 张表行数逐表比对 | 与 §13.1 完全一致 |
| 2 | `observations` 中 `object_uid IS NOT NULL` 覆盖率 | 1,615 / 2,214 = 72.9% |
| 3 | 孤儿引用 | 0 |
| 4 | `PRAGMA integrity_check` / `foreign_key_check` | ok / 0 |
| 5 | `PRAGMA user_version` | 8 |
| 6 | `migration_runs` 最新状态 | `done`（且 `/api/v2/migration/status` 返回 skipped） |
| 7 | 媒体存在性 | 按字段解析后 `exists()` 100%（白名单：objects.cover_path 18 条已知缺失） |
| 8 | 媒体总量 | 与 §13.1 一致（±0） |
| 9 | 时区 | 新写入 `captured_at_local` 与 UTC 差 8h |
| 10 | 新采集 | `source_kind` 正确、privacy_status=passed、observations 正常生成 |

### 13.6 回滚策略

1. **Windows 保持 master**：迁移完成后至少 2 周不删除、不修改原库与原图。
2. Pi 侧任何一步失败 → 停服务 → 用 §13.3 步骤 2 的 DB 快照 + 媒体原副本覆盖 → 重启旧环境。
3. 不使用 `migrate.py` 的"自动回滚"——它**没有回滚**，只有执行前备份 `[C] findy/refactor/migrate.py:26-37`。
4. `backup.py restore(confirm=True)` 已实现"先建安全备份再覆盖"，可用于回退，但**不含媒体**，媒体需单独恢复。

### 13.7 数据层面的已知债务（迁移时应处理或明确搁置）

| 债务 | 影响 | 建议 |
|---|---|---|
| 377 个 `UNCONFIRMED_LEGACY` objects | UI 混乱、身份候选爆炸 | 迁移后做一次"归档/清理"人工决策，**不得自动删除** |
| 599 条无归属 observation | 待确认队列积压 | 迁移后提供批量确认/丢弃工具 |
| 894 pending candidates | 同上 | 同上 |
| 5,944 张未打码历史原图（511MB） | **隐私债** | 用户决策：删除 / 加密归档 / 保留；默认建议**离线加密归档后删除** |
| 24,082 条 `captured` 从未识别的抓拍 | 数据噪音 | 可归档到冷存储 |
| 52.6 MiB 空闲页 | 库体积虚高 | 在**副本**上 VACUUM（不要在生产库上做） |
| `vlm_observations`(4,036) vs `vision_results`(59) | 两代 VLM 记录并存 | 保留只读，不再写入 |
| 明文 API Key（`data/vlm_providers.json`） | 安全 | Pi 上改用环境变量/密钥文件（600 权限） |

---

## 14. 新旧模块映射表

| 目标模块 | 现有资产 | 处置 | 理由 |
|---|---|---|---|
| **Edge Core / Camera Service** | `sources.py`（抽象）、`camera.py`、`tools/camera_daemon.py` | **重构 + 新增** | 抽象可复用；Windows 实现退役；新增 Picamera2/V4L2 源 |
| **Edge Core / Local Vision Engine** | `camera_daemon.detect_motion`（帧差/形态学/轮廓）、`continuous.average_hash` | **新建包 `findy/edge/`**，复用算法片段 | 现有只是探针，缺事件/参考帧/评分/去重 |
| **Edge Core / Change Detection** | 同上 | **新建** | 见 §9 |
| **Edge Core / Event Manager** | 无 | **新建** | `change_events` 表 |
| **Edge Core / Reference Frame Manager** | 无（仅内存 `_motion_prev`） | **新建** | 见 §9.11 |
| **Edge Core / Privacy Processor** | `privacy.py`（完整可用） | **保留** | 已验证 fail-closed |
| **Edge Core / Keyframe Selector** | 无 | **新建** | 抽取自 capture 流程 |
| **Edge Core / Upload Scheduler** | `refactor/pipeline.py` 的 vision_jobs、`vlm/providers.py` 预算 | **扩展** | 增加限速/去重/双图 |
| **Edge Core / Local Database** | `db.py` + `schema.sql` | **保留 + 升版** | 新增 change_events 等 |
| **Edge Core / Edge API** | `findy/api.py` + `refactor/api.py` | **拆分重构** | 拆成 edge 内部 API / desktop API |
| **Cloud Intelligence / VLM** | `vlm/providers.py` + `refactor/vision.py` | **保留 + 扩展双图** | 已有 `image_bytes_b` 与 pair prompt |
| **Existing Business Core / Observation** | `refactor/observations.py` | **保留 + 扩展** | 增加"消失"观察、change_event_uid |
| **Existing Business Core / Identity** | `refactor/identity.py` | **升级**（§6） | 补外观向量/时间局部 kNN/位置字段 |
| **Existing Business Core / Object** | `refactor/store.py`、`objects` 表 | **保留** | — |
| **Existing Business Core / Memory** | `refactor/memory.py`、`memory_events.py`、`lifecycle.py`、`position_memory.py` | **保留 + 移植生命周期到 v8** | 旧链路判据已验证 |
| **Existing Business Core / Search** | `query.py` | **保留** | — |
| **Desktop Client** | `web/`（10 页） | **保留 + Tauri 壳** | 零改前端（方案 A） |
| 退役/归档：OWLv2 检测 | `detector.py` + `models/owlv2-base`(592MB) | **退役**（`detector_mode: deprecated`） | v8 不用、Hailo 不支持、5.3s/帧 |
| 退役/归档：DINOv2 主链路 | `embedder.py` + `models/dinov2-small`(88MB) | **降级为离线评估/ReID 候选** | 仅用于补外观向量的可行性验证 |
| 退役/归档：旧身份链路 | `pipeline.py`、`identity.py`、`matcher.py`、`continuous.py`、`vlm_identity.py` | **冻结只读**，不再新增功能 | 双链路并存是最大维护负担 |
| 退役/归档：ESP32 固件与串口桥 | `serial_bridge.py`、`serial_protocol.py`、`tools/esp32_*` | **归档**（代码保留、不删） | 新架构无 ESP32；接口保留为可选传感器 |
| 退役/归档：Windows 采集 | `camera.py` 的 ffmpeg/dshow 段、`tools/camera_daemon.py` | **归档** | Pi 不适用；Windows 开发机可留作调试 |
| 关闭/延后：超分 | `superres.py` | **Pi 上禁用**（配置项） | 无收益、+835MB |
| 延后：cloud/ 服务 | `cloud/server/*` | **保持 disabled** | 无真实闭环 |
| 延后：历史实验室 | `history_lab.py`、lab.html | 保持 | 数据清理工具，迁移后可下线 |

---

## 15. 技术风险及解决方案

| # | 风险 | 概率 | 影响 | 证据/依据 | 解决方案 | 验证方式 |
|---|---|---|---|---|---|---|
| 1 | **未提交代码丢失**（v8 全量在未跟踪文件） | 中 | **极高**（架构全失） | `[R] git status`：`findy/refactor/` 等未跟踪 | 立即提交到 feature 分支（**需用户授权**） | `git ls-files` 覆盖率 |
| 2 | Pi 采集层不可用（CSI 不能 `cv2.VideoCapture`） | 高 | 高（无法采集=无法运行） | `[V]` Bookworm libcamera 不暴露 V4L2 | 用 Picamera2 实现新源；USB UVC 作回退 | `rpicam-hello --list-cameras` + 实际取帧 |
| 3 | CSI + USB 双摄不能并存 | 中 | 中 | `NOT VERIFIED`（官方无保证） | 先单摄跑通；双摄作为可选特性 | 同时开两路实测 30min |
| 4 | 变化检测漏检（小物品/遮挡） | 中 | 高（产品价值） | 现有只有 160×90 帧差 | 多尺度分块 + 小区域保护 + 揭示事件（§9.7/9.10） | 复杂桌面 GT 集 Recall 评测 |
| 5 | 变化检测误报（光照/线缆/人） | 高 | 中（成本/信任） | `[H]` 历史大量无效云调用（228 次/13.5h） | 光照判别 + 动态区掩码 + 持续性确认 | 干扰集 FPR/h |
| 6 | 重复事件上传 | 中 | 中（成本） | v8 非幂等缺陷（历史 P0） | dedupe_key + 内容 pHash + vision_jobs 幂等 | 重复率统计 |
| 7 | 物品身份混淆（同款/遮挡） | 高 | 高（记忆错误） | v8 无外观向量（§5） | 补外观向量 + 时间局部 kNN + 可见性状态 + 人工确认 | 同款互换场景准确率 |
| 8 | 摄像头断连/重插 | 高 | 中 | 现有重连逻辑在 Windows 侧 | Pi 侧独立重连 + 状态上报 + 通知桌面 | 拔插 20 次自动恢复 |
| 9 | 内存不足（超分/ONNX/累积） | 中 | 高（OOM 崩） | `[H]` FSRCNN +835MB | Pi 关闭超分；限制并发现；内存水位监控 | 24h RSS 曲线 |
| 10 | CPU 过载（隐私 + 变化检测 + VLM 调度） | 中 | 中 | 无 Pi 实测 | 只对关键帧做隐私；变化检测 1fps；必要时上 NPU | 24h CPU/温度曲线 |
| 11 | NPU 不可用（版本矩阵/无 OWLv2） | 高 | 低（v1 不用） | `[V]` HailoRT 版本地狱；`[H]` 无 OWLv2 | v1 不上 NPU；v2 前先做 HEF 可行性验证 | `hailortcli run` 吞吐 |
| 12 | 云端 API 失败/超时/涨价 | 中 | 中 | 2–18s 抖动，单次失败曾产生无效费用 | 重试 + 退避 + 每日预算 + 失败保留关键帧 | 注入 500/超时测试 |
| 13 | 网络中断（Pi 离线） | 中 | 低（可本地继续） | 设计目标：Pi 独立运行 | 事件本地落库，恢复后补传 | 断网 1h 恢复 |
| 14 | **历史数据迁移失败/断链** | 中 | 高 | 3,839 条绝对路径 + 反斜杠 | §13 流程 + 四类校验 + master 保留 2 周 | 校验清单全过 |
| 15 | 桌面端连不上 Pi（IP 变化/防火墙） | 高 | 中 | 当前无发现机制 | mDNS + 手动回退 + 二维码配对 | 路由器重启后自动发现 |
| 16 | 桌面端无认证（局域网暴露） | 高 | 高（隐私） | `[C]` 无 auth/CORS | Bearer token + 配对码 + 可选 IP 白名单 | 未授权请求 401 |
| 17 | 隐私边界退化（原图落盘/上传） | 中 | **极高**（合规） | `[C]` `store_original:true` 与 `retain_original:false` 并存；`[R]` 5,944 张历史原图 | 统一为"原图内存即焚"；迁移前清理历史原图；入口枚举复查 | 静态扫描 + 像素验证 |
| 18 | 长期运行 SD 卡损坏/掉电 | 中 | 高 | `[H]` 13.47h 测试因断电中断 | USB SSD + journald volatile + 只读 overlay + 看门狗 | 断电 10 次测试 |
| 19 | Pi 上 Python 依赖不兼容（3.14/onnxruntime/opencv） | 中 | 中 | 开发机用 3.14.3，Pi OS 非 3.14 | 锁定 Pi 上 Python 3.11/3.13 + requirements freeze | 干净环境安装 |
| 20 | 前端 UI 与 Pi 版本不匹配 | 中 | 中 | 无版本协商 | `/api/v2/health` 返回 architecture/schema 版本供桌面校验 | 版本错配提示 |
| 21 | AI Kit 硬件停产/备件 | 低 | 低 | `[V]` AI Kit 停产 | v1 不依赖 NPU；备件可换 AI HAT+ | — |
| 22 | 约束冲突（树莓派冻结令仍有效） | **确定** | 高 | `AGENTS.md`、`docs/long_term_roadmap.md:142-144` | **需用户显式解除**，并更新 AGENTS.md | 用户书面确认 |

---

## 16. 后续研发顺序

> 原则：**先固化、再上硬件、再做算法、最后做桌面**。每一步都有可证伪的验收，不允许"跳过验证去做下一层"。

```mermaid
graph TB
    R0["R0 基线固化<br/>提交工作区 / 打 tag / 备份库"] --> R1["R1 Pi5 裸机与相机<br/>OS/驱动/两路取帧/性能标定"]
    R1 --> R2["R2 变化检测引擎（离线）<br/>录制数据回放 + GT + 扫参"]
    R2 --> R3["R3 事件层与上传<br/>change_events + 双图 VLM + 幂等"]
    R1 --> R4["R4 数据迁移<br/>库+媒体+路径+校验"]
    R3 --> R5["R5 身份升级<br/>外观向量 + 位置字段 + 可见性"]
    R4 --> R6["R6 桌面端<br/>Tauri 壳 + 配对 + 托盘"]
    R5 --> R7["R7 长稳与发布<br/>24h soak + 断电 + 安装包"]
    R6 --> R7
```

| 阶段 | 任务 | 交付物 | 依赖 | 人日（估） |
|---|---|---|---|---|
| **R0 基线固化** | 提交未提交的 v8 工作区；tags；三份备份；冻结 legacy 写入口 | 干净 Git 状态 + 备份清单 | 用户授权 | 1–2 |
| **R1 Pi 裸机** | 系统安装、相机驱动、Picamera2/V4L2 源实现、双摄测试、性能标定脚本 | `findy/edge/capture_service.py` + 标定报告 | R0 | 6–10 |
| **R2 变化检测（离线）** | 录制数据集、GT 标注、多尺度/SSIM/pHash/区域/评分实现、扫参 | `findy/edge/*` + `config/change_detection.yaml` + 标定报告 | R1（也可在 PC 上先做） | 10–15 |
| **R3 事件层与上传** | `change_events`、参考帧管理、双图 VLM 接入、幂等与去重、上传调度 | schema v9 + `findy/edge/event_manager.py` + `upload_scheduler.py` | R2 | 8–12 |
| **R4 数据迁移** | 迁移脚本（只读→副本）、路径重写、校验工具、回滚演练 | 迁移手册 + 校验报告 | R0 | 4–6 |
| **R5 身份升级** | 外观向量表、时间局部 kNN、三个位置字段、可见性状态、阈值标定 | schema v9 + identity 改造 | R2/R3 | 8–12 |
| **R6 桌面端** | Tauri 骨架、直连、配对鉴权、mDNS、托盘/通知/自启、安装包 | Windows 安装包 | R1（需 Pi 在线） | 9–15 |
| **R7 长稳发布** | 24h soak、断电恢复、SD/SSD 评估、文档、发布 | 验收报告 | R3–R6 | 6–10 |
| **合计** | — | — | — | **52–82 人日**（约 2.5–4 人月） |

**并行建议**：R2 在 PC 上用录制数据先做（不阻塞 R1）；R4 与 R5/R6 可并行；R6 的前端壳可与 R3 并行。

---

## 17. 每一阶段的验收标准

| 阶段 | 必须通过的验收项 | 反作弊/证伪要求 |
|---|---|---|
| **R0** | ① `git status` 干净（除本报告）② 工作区代码全在 Git ③ DB/媒体三份备份可读且 sha256 一致 ④ legacy 写入口全部关闭 | 用干净 clone 能跑起 `pytest --collect-only` 与 `python -m findy serve` |
| **R1** | ① `rpicam-hello --list-cameras` 识别 IMX219 ② 1080p 连续取帧 ≥30min 无丢帧（丢帧率 <1%）③ USB UVC 可同时取帧（或明确记录不可行）④ 单帧解码+缩放耗时实测 ⑤ 温度/降频监测 ⑥ **完整采集一次 → 隐私 → 落盘 → DB** 闭环 | 每一项附命令输出与日志；禁止只说"能跑" |
| **R2** | ① 复杂桌面 GT 集 Event Recall ≥95%（小物品 ≥90%）② FPR ≤5/h ③ 光照不误报 ④ 线缆误报 ≤1/h ⑤ Pi 上 1fps 分析单核 ≤10% ⑥ 与 PC 回放结果一致（同一 GT） | 报告必须含 ROC/PR 曲线、失败样本清单；**必须包含用户真实桌面照片**（若未提供则 R2 不得判 PASS） |
| **R3** | ① 每个事件有唯一 event_id + before/after ② 双图请求 schema 合法率 ≥95% ③ 重复上传 = 0（同一 dedupe_key）④ 未授权时 0 上传 ⑤ 隐私失败时 0 落盘/0 上传 ⑥ 断网 1h 后恢复补传 | 关键帧与上传记录可对账；用 `vision_results` 反查 |
| **R4** | ① 43 表行数一致 ② 覆盖率 72.9% ③ 孤儿 0 ④ `integrity_check` ok ⑤ 媒体存在性 100%（18 条白名单除外）⑥ 迁移后新采集正常 ⑦ 回滚演练成功 | 校验脚本输出存档；回滚必须真做一次 |
| **R5** | ① 同款互换场景身份正确率 ≥90%（或全部进"待确认"而非错配）② 遮挡重现后能恢复原身份 ③ `last_seen_position` 与 `estimated_position` 严格分离（代码审查 + 单测）④ 不出现"预测覆盖真实" | 必须有用例证明"预测不会写回 last_seen" |
| **R6** | ① 双击安装、独立窗口、托盘、开机自启 ② Pi IP 变化后能自动发现（或 3 步内手动恢复）③ 关闭桌面不影响 Pi 采集 ④ 未授权请求 401 ⑤ 断连/恢复提示正确 | 录屏 + 网络抓包；禁止"看起来能用" |
| **R7** | ① 24h 连续运行无重启、RSS 无增长 ② 断电 3 次均自动恢复 ③ 相机拔插 20 次恢复 ④ 磁盘写满后不崩（只读降级）⑤ 温度不触发降频 | 24h 日志 + 资源曲线；断电测试必须真实断电 |

---

## 18. 需要用户确认的问题

> 以下每一项都会实质影响方案与工作量，**请逐条确认**。未确认前不应进入对应阶段。

| # | 问题 | 选项/建议 | 影响 |
|---|---|---|---|
| Q1 | **树莓派冻结令是否正式解除？** `AGENTS.md` 与 `docs/long_term_roadmap.md:142-144` 要求"暂停树莓派、ESP32-S3 唯一硬件主线"，与本次目标直接冲突 | 建议：**解除**，并把 AGENTS.md 更新为"Pi5 为主线，ESP32 归档" | 无授权则 R1 之后全部无法开展 |
| Q2 | **工作区代码是否可以提交？** 当前分支 `feature/product-identity-autonomy`（不在 `dev/esp32-mainline`），v8 全部实现未提交 | 建议：**新建分支 `feature/pi5-edge-architecture` 提交**，不动 main、不 push | 不提交则 R0 无法完成，风险最高 |
| Q3 | **复杂桌面基准照片与 GT 标注**：本轮未获得该照片，无法做任何基于它的测试 | 建议：提供 10–20 张（含不同光照/遮挡），并允许录 3 段短视频 | R2 无法验收 |
| Q4 | **Pi 上是否允许重装系统/安装 Hailo 驱动？** 需要登录 Pi、改 `/boot/firmware/config.txt`、apt 安装 | 建议：允许（否则 R1 无法开始）；本轮不执行 | 采集与 NPU 均依赖 |
| Q5 | **AI Kit 版本确认**：`cat /proc/device-tree/model` + `lspci` 确认是 Hailo-8L 13TOPS（AI Kit）还是 AI HAT+ 26T | 建议：先按 8L 规划（v1 不用） | 决定 v2 NPU 路线 |
| Q6 | **隐私与数据保留策略**：① 5,944 张历史未打码原图如何处理（删除/加密归档）② 关键帧本地保留多久 ③ 是否需要磁盘加密 | 建议：历史原图加密归档后删除；关键帧保留 30 天；磁盘加密可选 | 合规与存储 |
| Q7 | **云端 VLM 预算与 provider**：是否继续 deepseek-flash？每日/每月费用上限？双图请求成本约为单图 1.6–2× | 建议：每日预算上限 ¥2，事件驱动后实际远低于历史 ¥1.19/13.5h 的浪费 | 成本模型 |
| Q8 | **上传授权默认值**：新设备首次是否默认允许上传（当前 `upload_authorized: true`） | 建议：**默认关闭**，配对时由用户显式开启 | 隐私红线 |
| Q9 | **是否接受新增 `change_events`/`reference_frames`/`position_estimates` 表并升 `user_version=9`** | 建议：接受 | 事件层与位置模型的前提 |
| Q10 | **是否接受推翻"v8 不引入外观模型"的架构约束**（为 Identity 补实例外观向量） | 建议：接受，但只对关键帧计算（离线可接受） | 同款物品无法区分 |
| Q11 | **是否接受"桌面端直连 Pi Web UI"（方案 A）而非"前端打进安装包"（方案 B）** | 建议：一期 A，二期视需要再评估 B | 工作量差 4–6 人日 |
| Q12 | **验收阈值**：Recall ≥95% / FPR ≤5/h / 上传降幅 ≥90% 是否认可 | 建议：先按此目标，R2 后按实测校准 | 决定"什么时候算成功" |
| Q13 | **是否接受 ESP32 相关代码仅归档不删除**（本轮约束要求不删） | 建议：归档到 `archive/`，保留只读 | 代码整洁 vs 可回溯 |
| Q14 | **是否需要在 Pi 上保留 `cloud/` 服务** | 建议：不保留（无真实闭环） | 资源与维护 |
| Q15 | **交付节奏**：是否接受"先 Pi 无 UI 跑通（R1–R3），再桌面（R6）" | 建议：接受（桌面依赖 Pi 在线） | 排期 |

---

## 19. 对最终 13 个问题的明确回答

### Q1. 当前 Findy 有哪些功能真正可以保留？

**保留（有代码 + 有测试或真机证据）**：
- 隐私处理（YOLO/Haar/HOG + fail-closed）`[C] privacy.py`
- 质量门控 `[C] imaging.py`
- 云端 VLM provider 抽象（4 家 + 预算 + schema 校验 + 双图能力）`[C] vlm/providers.py`
- Observation / Object / Identity 状态机 / 认领 / 合并 / 拆分 / 事件审计 `[C] refactor/*`
- 搜索与查询意图解析 `[C] query.py` + `test_query_parse.py`(12)
- 位置学习 FIFO + 移动事件去抖 + 生命周期判据 `[C] position_memory.py`、`memory_events.py`、`lifecycle.py`
- 备份/恢复框架 `[C] backup.py`（需扩展媒体）
- 前端 10 页 UI（复用率 ≈100%，方案 A）`[C] web/`
- 数据库主结构与 v8 影子迁移 `[C] schema.sql`、`refactor/migrate.py`

### Q2. 哪些旧模块应该迁移？

| 模块 | 迁移形态 |
|---|---|
| `sources.py` 的 `Frame/CaptureMeta` 抽象 | 原样迁，新增 Pi 源实现 |
| `privacy.py` | 原样迁，改为关键帧级调用 |
| `imaging.py`（质量） | 原样迁 |
| `vlm/*`（含双图能力） | 原样迁 + 接入 pair |
| `refactor/*`（v8 业务链） | 原样迁 + 扩展事件层 |
| `memory_events.py` / `lifecycle.py` / `position_memory.py` | 迁，并把生命周期补到 v8 |
| `web/` | 原样迁（由 Pi 提供或打进桌面包） |
| `schema.sql` / `db.py` | 迁 + 升版 |
| `tools/eval_dataset.py`、`dataset_manifest.py` | 迁（标定必备） |

### Q3. 哪些模块应该重构？

1. **采集层**：新增 `findy/edge/capture_service.py`（Picamera2 + V4L2），退役 Windows DSHOW 路径。
2. **事件层**：新建 `findy/edge/`（变化检测、参考帧、事件、关键帧、上传调度）。
3. **API 层**：`findy/api.py`（2,700+ 行）拆分为 Edge API（仅本机/局域网设备）与 Desktop API（只读为主）。
4. **Identity**：补外观向量 + 时间局部 kNN + 位置字段 + 可见性状态。
5. **幂等性**：v8 处理链补齐幂等（历史审计 P0）。
6. **超分**：Pi 上禁用（配置层）。

### Q4. 哪些历史技术应该退役？

| 技术 | 结论 | 依据 |
|---|---|---|
| **OWLv2** | **退役**（v8 已不调用；Hailo 无官方支持；5.3s/帧） | `[C]` `detector_mode: optional`；`[H]` Model Zoo 无 OWLv2 |
| **DINOv2 作为主链路特征** | **退役主链路**，保留为"补外观向量的可行性验证" | `[C]` v8 无 embedding、测试强制不 import |
| **多视角 track_views 原型** | 旧链路专有，暂不迁移（可作 v2 ReID 参考） | `[C]` `pipeline.py:728-763` |
| **aHash 场景跳帧** | 退役（改用新引擎的 pHash/SSIM） | `[C] continuous.py:51-66` |
| **ESP32-S3 采集与设备端打码** | **归档**（新架构无对应物） | 用户已定方向 |
| **Windows ffmpeg/DirectShow 采集** | 归档 | Pi 不适用 |
| **FSRCNN 超分** | Pi 上退役（无收益、内存重） | `[H]` 超分评测 |
| **YOLO26s（AGPL）** | 不并入产品（仅隐私 ONNX 例外，需法务确认） | `[H] docs/audit/yolo_pilot.md` |

### Q5. 树莓派 5 是否能够独立承担正式运行任务？

**能，但有前置条件。**
- 算力：变化检测 25–45ms/次（估）、1fps 常态 → 单核 2.5–4.5%；VLM 在云端不占本地；SQLite 万级数据无压力 → **算力足够**。
- 内存：工作集 <1.2GB / 8GB → **充足**（前提：关闭超分、限制并发）。
- 缺口：① **采集层不存在** ② 隐私单帧在 Pi 上耗时未知 ③ 无 ARM/Linux soak 证据 ④ 无 H.264 硬编（本方案不需要）。
- 结论：**R1 + R2 验收通过后即可独立运行**；在此之前只能说"理论上可行"。

### Q6. AI Kit 是否有必要参与第一版变化检测？

**没有必要。** 变化检测是传统 CV（帧差/SSIM/形态学），NPU 无收益；隐私处理只需覆盖关键帧（每小时几十张），CPU 够用；引入 Hailo 会带来驱动/运行时/DFC 三重版本风险。**建议 v1 纯 CPU，v2 再评估 NPU（隐私常开检测或区域语义化）。**

### Q7. 本地视觉变化检测如何与原有业务链路衔接？

新建"事件层"作为**采集与云端识别之间的适配器**：

```text
采集 → [Local Vision Engine] → change_events → 上传调度 → 双图 VLM
                                   ↓
                    before/after capture（已有 captures 表 + 隐私链）
                                   ↓
              observations（已有）→ identity（已有/升级）→ object/memory（已有）
```

关键点：**不绕过隐私链**（before/after 都走 `V8CaptureEngine` 的隐私处理），**不绕过 Observation**（VLM 结果仍转成 observation，不允许直接建 Object），**只新增事件对象**。这保护了既有业务资产。

### Q8. 当前 Identity Engine 是否需要升级最近邻匹配？

**需要，但不是"先加算法"。** 顺序是：
1. **补实例外观向量**（没有它，NN 无法区分同款）；
2. 打分改为**时间局部 kNN**（最近 20 条/72h，而非全历史 max）；
3. 位置分改为 `IoU + 质心距离`；
4. 新增 `last_seen_position / position_confidence`，`estimated_position` 独立表；
5. 派生对象级可见性状态；
6. 用真机数据标定，再决定是否需要 Hungarian。
**Kalman 不建议现在做**（离散秒级帧 + 固定机位 + 区域级位置语义）。

### Q9. 如何保证复杂桌面场景下的小物品变化不被漏掉？

五项措施叠加（§9.7）：
1. **决策不看全局相似度**——G1 任一尺度/任一区域命中即候选；
2. **多尺度分块 z-score**——按区域噪声自适应，不用固定阈值；
3. **最小面积按原图像素算**（默认 ≤185 px）；
4. **细长结构降权但不丢弃**；
5. **揭示事件**——大物品移走后把"露出的区域"作为同一事件送上，避免"只看到消失、看不到出现"。

### Q10. 如何将现有前端迁移成 Windows 桌面应用？

**Tauri 2 壳 + 窗口直连 Pi 的 Web UI（方案 A）**：前端 0 行改动，Pi 继续用 FastAPI 提供页面；桌面只增加窗口、托盘、通知、自启、更新与**设备配对鉴权**。工作量 9–15 人日；无需 PyInstaller、无 sidecar、无 CORS。二期若需要离线壳/CSP，再评估方案 B（+4–6 人日）。

### Q11. 如何保证历史物品记忆不丢失？

- **迁移前**：三份备份（DB 快照 + 清理前快照 + 媒体副本）+ `integrity_check`；
- **迁移中**：只改路径，不改语义；保持 `migration_runs=done`、`legacy_id_map`、`identity_events`；1,855 条 legacy 观测保持 `legacy_unverified`；
- **迁移后**：10 项校验（§13.5）+ Windows 保留 master 2 周 + 回滚演练；
- **原则**：**不自动删除任何 Object/Observation**；377 个未确认 legacy 档案由用户决定去留。

### Q12. 整个升级最合理的研发顺序是什么？

**R0 固化 → R1 Pi 采集 → R2 变化检测（离线标定）→ R3 事件与上传 → R5 身份升级 → R4 数据迁移 → R6 桌面端 → R7 长稳发布**（R2 可与 R1 并行在 PC 上做；R6 可与 R3/R5 并行）。见 §16。

### Q13. 哪些技术决策仍然需要用户确认？

见 §18 全部 15 项。**最关键的 5 项**：Q1 解除树莓派冻结、Q2 允许提交代码、Q3 提供真实桌面基准照片、Q6 隐私数据处置、Q10 是否接受补外观向量。

---

## 20. 最终总结

### 20.1 当前项目真实状态

- **业务内核是资产**：Capture→Privacy→VLM→Observation→Identity→Object→Memory 七段链路在 v8 里已完整落地（`findy/refactor/*`），有清晰的状态机、事件审计与前端。
- **运行形态是负债**：唯一真实链路绑死 Windows + USB 相机守护进程 + ESP32 串口；Pi 上等于"没有采集层"。
- **代码状态是风险**：v8 全部实现（13 个模块 + 11 个测试文件）**未提交 Git**；HEAD 落后工作区一个架构代际。
- **数据状态是"可用但需清理"**：30,081 抓拍、407 档案、2,214 观测，但 377 个档案未确认、599 条观测无归属、894 个候选积压、5,944 张未打码原图、3,839 条 Windows 绝对路径。
- **测试状态是"业务有、感知无"**：381 例可收集（286 例在 Git），采集/变化检测/Pi/Tauri 零测试。

### 20.2 目标架构建议

```mermaid
graph TB
    subgraph PI["Raspberry Pi 5（Edge Core，独立常驻）"]
        CAM["Camera Service<br/>Picamera2(CSI) / V4L2(USB)"]
        LVE["Local Vision Engine<br/>分块帧差+SSIM+pHash+区域+评分"]
        EVM["Event Manager + Reference Frame Mgr<br/>change_events"]
        PRV["Privacy Processor<br/>仅关键帧"]
        KFS["Keyframe Selector<br/>before/after"]
        UPS["Upload Scheduler<br/>授权/限速/去重/预算"]
        EDB[("Local DB<br/>schema v9")]
        EAPI["Edge API<br/>/api/v2 + 鉴权"]
    end
    subgraph CLOUD["Cloud Intelligence"]
        VLM["VLM 双图识别<br/>before+after"]
        SEM["语义分析"]
    end
    subgraph CORE["Business Core（仍在本机执行，数据在 Pi）"]
        OBS["Observation"]
        IDE["Identity（+外观向量/位置字段）"]
        OBJ["Object"]
        MEM["Memory"]
        SRCH["Search"]
    end
    subgraph WIN["Windows Desktop（Tauri 2）"]
        UI["复用现有 Web UI"]
        TRAY["托盘/通知/自启/更新"]
    end

    CAM --> LVE --> EVM
    EVM --> KFS --> PRV
    PRV --> UPS
    UPS -->|"仅打码后的关键帧"| VLM
    VLM --> OBS --> IDE --> OBJ --> MEM
    IDE --> EDB
    EVM --> EDB
    EAPI --> EDB
    UI -->|"HTTP + Bearer"| EAPI
    TRAY --- UI
```

**模块边界**：Pi 负责"看得见的变化 + 数据 + 接口"；云端只负责"语义识别"；业务内核留在 Pi 的数据库与代码里；Windows 只是"遥控器 + 显示器"。

### 20.3 必须优先解决的问题（P0）

| # | 问题 | 动作 | 责任方 |
|---|---|---|---|
| P0-1 | 未提交代码 | 提交 v8 工作区（需授权） | 用户 |
| P0-2 | 树莓派冻结令 | 显式解除并更新 AGENTS.md | 用户 |
| P0-3 | 采集层缺失 | 实现 Picamera2/V4L2 源 | 研发 |
| P0-4 | 无事件层 | 新建 `findy/edge/` + `change_events` | 研发 |
| P0-5 | 隐私边界不一致 | 统一"原图内存即焚"，清理历史原图 | 用户 + 研发 |
| P0-6 | v8 幂等缺陷 | 修 vision 处理幂等（历史 P0 遗留） | 研发 |
| P0-7 | 身份无外观证据 | 补实例外观向量 | 研发 |

### 20.4 后续研发任务清单（可直接排期）

1. [R0] 提交工作区、打 tag、三份备份、关 legacy 写入口。
2. [R1] Pi 系统 + 相机驱动 + 两路取帧 + 性能标定。
3. [R1] 实现 `Picamera2Source` / `V4L2Source`（含断线重连、时间戳）。
4. [R2] 录制复杂桌面数据集（含用户真实桌面照片）+ GT 标注。
5. [R2] 实现 `findy/edge/change_features.py` + `region_analyzer.py` + `change_scorer.py`。
6. [R2] 实现 `scene_model.py`（参考帧 + 背景中位数 + 动态区掩码）。
7. [R2] 扫参与标定报告（含 ROC/PR、失败样本）。
8. [R3] 新增 `change_events` / `reference_frames` 表（schema v9）。
9. [R3] 实现 `event_manager.py`（状态机 + 合并 + 去重 + 冷却）。
10. [R3] 实现 `keyframe_selector.py`（before/after + 隐私）。
11. [R3] 接入双图 VLM（复用 `VLM_PAIR_PROMPT` / `image_bytes_b` / `validate_vlm_payload`）。
12. [R3] 实现 `upload_scheduler.py`（授权/限速/预算/幂等）。
13. [R4] 迁移脚本 + 路径重写 + 10 项校验 + 回滚演练。
14. [R5] `observation_embeddings` 表 + 时间局部 kNN + 三个位置字段 + 可见性状态。
15. [R6] Tauri 壳 + 配对鉴权 + mDNS + 托盘/通知/自启 + 安装包。
16. [R7] 24h soak + 断电/拔插/磁盘满/网络断 + 发布文档。

### 20.5 预计研发工作量

| 阶段 | 人日 |
|---|---|
| R0 基线固化 | 1–2 |
| R1 Pi 采集 | 6–10 |
| R2 变化检测（含标注/标定） | 10–15 |
| R3 事件与上传 | 8–12 |
| R4 数据迁移 | 4–6 |
| R5 身份升级 | 8–12 |
| R6 桌面端 | 9–15 |
| R7 长稳发布 | 6–10 |
| **合计** | **52–82 人日（约 2.5–4 人月）** |

> 不含：数据标注外包、硬件采购等待、法务（YOLO 许可）、设计重做。若需要做方案 B（前端打包 + CORS）另加 4–6 人日。

### 20.6 主要技术风险（Top 5）

1. **Pi 采集层**是"必须成功"的一步，失败则整个方案不成立（CSI 必须走 Picamera2，不能用 `cv2.VideoCapture`）。
2. **变化检测在复杂桌面的召回率**无法用现有数据证明（用户基准照片缺失），这是产品价值的核心风险。
3. **身份同款混淆**在补外观向量前无解；补了之后仍需真机标定。
4. **隐私边界**：历史 5,944 张未打码原图 + `store_original/retain_original` 配置并存，是合规风险，必须先清。
5. **未提交代码**是"零成本可消除"的最大风险，但需要用户授权。

---

## 21. 本轮检查范围与验证记录

### 21.1 检查范围（只读）

| 范围 | 内容 |
|---|---|
| Git | `rev-parse`、`status --porcelain`、`ls-files`、`log`、`diff --stat`、`cat-file`（确认文件在 HEAD 是否存在） |
| 代码 | `findy/`（57 个 py：根 39 + `refactor/` 13 + `vlm/` 5）、`tools/`（40+）、`tests/`（51）、`web/`（10 页 + 3 JS + 7 CSS）、`cloud/` |
| 配置 | `config/findy.yaml`、`.tmp_store/friday_hw.yaml`（运行中配置）、`.tmp_store/friday_live*.yaml`、`requirements.txt`、`.gitignore` |
| 数据库 | `data/findy.sqlite` 以 `mode=ro` 打开：43 表行数、`pragma user_version/journal_mode/page_size`、样本行、路径统计 |
| 媒体 | `data/images|originals|crops|long_observe|memory_fifo` 文件数与字节数 |
| 运行态 | `GET /api/v2/health`、`GET /api/v2/status`、`GET /api/v2/captures?limit=3`（只读）；进程命令行 |
| 文档 | `docs/reports/`、`docs/audit/`、`docs/design/`、`docs/evidence/`、`research/hardware/` 中与本次相关的部分 |
| 外部资料 | Pi5 / AI Kit / Hailo / IMX219 / Tauri 2 官方或一手资料（附 URL） |

### 21.2 已验证内容（有直接证据）

- Git 状态、分支、HEAD、未跟踪文件清单。
- 启动链路与线程模型、legacy/v8 挂载条件、默认配置下"无采集在跑"。
- 现有变化检测的真实算法与全部阈值数字。
- v8 身份打分公式、阈值、状态机、无 embedding 的事实。
- 数据库 43 表行数、代际划分、路径形态、媒体体积、迁移锚点、备份范围。
- 前端技术栈、页面清单、请求方式、复用障碍。
- 测试可收集数量与 tracked 比例、测试缺口。
- 双图 VLM 能力已存在但未接入。
- 运行中服务的健康状态与队列积压。

### 21.3 未验证内容（`NOT VERIFIED`，必须在下一阶段实测）

| # | 未验证项 | 原因 |
|---|---|---|
| 1 | 树莓派 OS 版本、内核、驱动、可用内存 | 无 Pi 访问权限 |
| 2 | CSI 摄像头是否已连接、实际分辨率/帧率 | 同上 |
| 3 | USB 摄像头在 Pi 上的实际帧率/曝光 | 同上 |
| 4 | AI Kit 实际型号（8L/26T）、PCIe 协商速率 | 同上 |
| 5 | Hailo 软件栈是否安装、版本是否一致 | 同上 |
| 6 | Pi 上 OpenCV/Python 依赖可安装性 | 同上 |
| 7 | 变化检测与隐私处理在 Pi 上的实际耗时/内存/温度 | 同上（本报告数字均为估算或 x86 实测外推） |
| 8 | CSI + USB 双摄能否同时工作 | 官方无明文保证 |
| 9 | 用户提供的复杂桌面基准照片 | **本轮未获得**，未做任何基于它的测试 |
| 10 | 全量 pytest 通过率 | 按约束未执行测试（只做 `--collect-only`） |
| 11 | 真实 VLM 双图请求的准确率与成本 | 未调用云端（避免费用与越权） |
| 12 | Tauri 打包产物体积/内存 | 未构建 |
| 13 | 历史 24,081 帧数据能否直接用于识别评估 | 该批数据为 capture-only（0 检测） |

### 21.4 附带发现（不在原任务范围，但值得记录）

1. `config/findy.yaml`（工作区）中 `privacy.store_original: true` 与 `retain_original: false` **语义并存**，且 `original_retention_days` **无任何代码消费** → 一旦打开保留即无限膨胀。
2. `reset` 类接口（`/api/service/resume`、`/api/device/connect`、`/api/source/reset`）**未被 legacy 写入口白名单覆盖**，可把旧采集线程拉起来与 v8 抢设备（历史审计已列为 P0，本轮复核仍存在）。
3. `.tmp_store/findy_before_cleanup_20261125_121032.sqlite` 比现库多 **14,190 条 observation**，是被一次性清理脚本删除的数据；当前库仍保留 52.6 MiB 空闲页（VACUUM 未生效）。
4. `migrate.py:142` 读取不存在的列 `last_camera_id`，导致迁移后 `object_tracks.camera_id` 全部为 1（多机位时需修）。
5. `architecture_meta` 表 43 张表中唯一 0 引用（死表）；`tracks` 有 7 列只由 `db.py:_ensure_column` 补出、`schema.sql` 未声明 → **Pi 上不能用 schema.sql 单独建库**，必须走 `init_schema()`。
6. 仓库内共有 **843 个 sqlite 文件 / 794MB**（其中约 800 个是 pytest 临时库），迁移时需明确排除。

---

## 附录 A：关键代码位置索引

| 主题 | 位置 |
|---|---|
| 启动入口 | `findy/__main__.py:114-125` → `findy/api.py:177` |
| 启动线程 | `findy/api.py:424-442`（warmup / vision worker / auto-observe supervisor） |
| legacy 写拦截 | `findy/api.py:273-294`、`:328-333` |
| v8 路由挂载 | `findy/api.py:315`、`findy/refactor/api.py:68` |
| 采集与隐私落盘 | `findy/refactor/capture.py:55-204` |
| 采集节拍/运动探针 | `findy/refactor/pipeline.py:280-323,383-445` |
| 帧差算法（当前） | `tools/camera_daemon.py:57-58,115-182` |
| aHash（旧） | `findy/continuous.py:51-66,371-402` |
| VLM 单图 | `findy/refactor/vision.py:19-69,96-221` |
| VLM 双图能力 | `findy/vlm/providers.py:73-92,145-165,238-312,576-586` |
| Observation | `findy/refactor/observations.py:50-68` |
| Identity 打分 | `findy/refactor/identity.py:115-167` |
| Identity 决策 | `findy/refactor/identity.py:193-275` |
| 旧打分（DINOv2） | `findy/matcher.py:78-136` |
| 生命周期/重现 | `findy/lifecycle.py:35-84,125-150` |
| 位置记忆 | `findy/position_memory.py:120-227` |
| 迁移 | `findy/refactor/migrate.py:26-37,49-80` |
| 备份 | `findy/backup.py:44-186` |
| 表结构 | `findy/schema.sql`（43 表） |
| 建表/补列 | `findy/db.py:44-145` |
| 前端请求封装 | `web/static/app.js:67-77` |
| 前端轮询 | `web/static/app.js:5256-5270` |
| 页面服务 | `findy/api.py:467-510` |

## 附录 B：本轮新增文件

| 文件 | 说明 |
|---|---|
| `docs/architecture/findy_pi5_desktop_migration_audit.md` | 本报告（唯一新增文件） |

> 未修改任何源码、配置、数据库、固件；未执行数据库迁移；未运行测试用例；未提交/推送 Git。