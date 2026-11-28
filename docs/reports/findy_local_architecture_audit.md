# Findy 本地系统架构审计报告

> 审计定位：Findy 下一阶段底层闭环重构前的**只读**技术审计。
>
> 审计对象：`D:\Findyy`（主仓库）、`D:\Findy\Findy-Firmware`（固件，仅核对采集协议）。
>
> 审计时间：2026-11-23 10:38–10:47（Asia/Shanghai）。
>
> 审计方式：源代码阅读、Git 历史与工作区检查、运行配置读取、SQLite `mode=ro` 只读查询、只读 GET `/api/status` 与 `/api/vision/settings`、日志阅读、静态调用关系分析。
>
> 未执行：任何写数据库的操作、数据库迁移、模型调用、设备抓拍、测试写入、文件清理、代码修改。
>
> 本报告以**当前工作区实际代码**和**当前运行配置/数据库**为准。历史报告只作为对照，不作为事实来源。

---

## 0. 审计边界、证据与总体结论

### 0.1 审计时工作区基线

| 项目 | 实际值 |
|---|---|
| 主仓库 | `D:\Findyy` |
| 当前分支 | `feature/product-identity-autonomy` |
| HEAD | `161125f feat: unify item identity, observations, movement and lifecycle` |
| 同提交分支 | `dev/esp32-mainline` 也指向该提交 |
| 工作区 | **脏**：审计开始时已有 30 个 tracked 文件修改、74 个未跟踪项 |
| 未提交的核心新模块 | `findy/continuous.py`、`findy/identity.py`、`findy/privacy.py`、`findy/vlm_identity.py`、`findy/history_lab.py` 等 |
| 固件仓库 | 实际位于 `D:\Findy\Findy-Firmware`；`D:\Findy-Firmware` 不存在 |
| 固件分支/状态 | `main`，`8294b4d docs: refresh M1 acceptance evidence from final HEAD build`，工作区干净 |
| 运行中的服务 | `python -m findy --config .tmp_store\friday_live.yaml serve --host 127.0.0.1 --port 8765`，PID 158560/107148 |

**重要：**仓库处于大量未提交状态。以下所有结论以这些未提交文件为准，而不是 HEAD 已提交版本。审计没有创建分支、没有 commit、没有修改任何 tracked 文件。

### 0.2 证据等级

| 等级 | 含义 | 本报告用法 |
|---|---|---|
| E1 | 当前实际代码路径 | 函数体、调用点、配置读取点 |
| E2 | 当前运行配置/运行状态 | `.tmp_store/friday_live.yaml`、`data/vision_runtime.json`、`data/vlm_providers.json`、`GET /api/status` |
| E3 | 当前数据库只读事实 | `data/findy.sqlite`，`mode=ro` 查询 |
| E4 | 历史文档/旧报告 | 只用于对照，不作为“当前实现”证据 |
| NV | NOT VERIFIED | 当前无法用代码/数据证明 |

### 0.3 总体结论（先给结论）

1. **当前系统不是“单一 VLM 主链路”，而是两套识别体系并存：**
   - 新：`ContinuousObservationService` + Privacy + FSRCNN + 云端 VLM + `VlmIdentityIngestor`；
   - 旧：`FindyPipeline` + OWLv2 + DINOv2，仍被 `/api/capture`、`/api/observe`、replay、`/api/record/analyze-latest`、工作台使用。
   两条链路的结果结构、隐私处理、身份逻辑都不同。

2. **数据模型把 Object、Track、Observation 混在两张表里：**
   - `tracks` 实际上就是“物品档案/Object”，不是连续跟踪 Track；
   - `detections` 实际上是“物品观察/Observation”；
   - 没有独立的 `objects`、`observations`、`observation_tracks`、`tracks` 会话表。
   `findy/identity.py:3-7` 自己明确写了“Object ID = tracks.id，Observation = detections”。这不是命名瑕疵，而是当前身份体系的结构性根因。

3. **“待确认物品”不是“未知物品池”：**
   - `/api/unknown` 的数据源是 `pending_links`，它表示“与已有 Object 的匹配处于灰区”；
   - VLM 一旦判断为 `NEW`，`VlmIdentityIngestor` 立刻创建正式 `tracks` 档案（`findy/vlm_identity.py:325-349`），不会进入待确认。
   当前 381 个 active Object 中，377 个从未经过用户确认；只有 4 个是 `user_confirmed=1`。

4. **用户确认后的历史回溯只处理“未归属”检测，无法处理已经归属别的 Track 的历史：**
   - `IdentityService.backfill()` 唯一候选来源是 `db.unassigned_detections()`，SQL 条件为 `d.track_id IS NULL`（`findy/db.py:256-269`）；
   - 历史观察只要已经挂到另一个档案，就不会被重新评估、合并或拆分；
   - 在重复档案大量存在时，`margin` 保护又会阻止唯一正确的回溯。
   因此“同一个 ESP32 盒子三次出现后用户确认，三条历史自动闭环”在**当前实现下不成立**。

5. **数据库身份数据已经明显过分割：**
   - 381 个 active Object，只有 1,855 条 detections；
   - 233 个 Object 只有 1 条观察（单次建档）；
   - 同标签大量重复，例如“笔”20 个 Object、“白色线缆束”20 个、“白色纸堆”18 个；
   - 381 个 active 原型中，有 280 对余弦相似度 ≥ 0.9，15 对同标签相似度 ≥ 0.9，最高 1.0（跨类别也出现 1.0）。

6. **“云端识别”当前是本地 PC 直接调用第三方 VLM，不是 `cloud/` 里的自建云视觉服务。**
   - `cloud/` 是元数据同步/设备授权服务，默认 `cloud.enabled=false`；
   - 实际视觉调用是 `https://api.deepseek.com` 的 `deepseek-flash`，整张增强图 base64 上传；
   - 但多个页面仍写着“图像与查询不上传”（`web/index.html:113`、`web/observe.html:120` 等），与实际行为直接冲突。

7. **运行稳定性已经出现系统性问题：**
   - 当前实际运行配置是 5 秒采集，但 100 个已完成处理任务的中位总耗时 8.6 秒，VLM 中位 4.47 秒，身份阶段中位 2.25 秒；
   - 数据库快照中 `queue_full` 2,730 帧、`no_scene_change` 1,135 帧；
   - 1,965 个 capture 处理失败，其中 1,920 个为 `sqlite3.OperationalError: unable to open database file`；
   - 失败重试导致同一 capture 被重复调用 VLM，`vlm_observations` 达到 4,036 条；新链路成功入库约 104 个 capture（总 `done` 129 含旧链路），绝大多数调用来自 1,965 个失败 capture 的重试。

**结论：当前最需要的不是继续调 Prompt 或换模型，而是先统一“Observation 是什么、Object 是什么、Track 是什么、确认后如何回溯”这四个数据契约。** 否则继续增加模型能力，只会把错误身份和重复档案放大。

### 0.4 最严重的五个底层问题

1. **Object / Track / Observation 三者共用 `tracks` 行，数据模型没有身份层。**
   这是后面所有“重复档案、历史断链、撤销不干净”的总根因；不是 UI 或阈值问题。

2. **“未知物品”没有待确认状态，`new` 直接建正式 Object。**
   `/unknown` 只展示“与已有 Object 匹配不确定”的 `pending_links`；377/381 个 active Object 从未经过用户确认，产品闭环从入口就断了。

3. **用户确认后的历史回溯只扫描 `track_id IS NULL`。**
   已归属其他 Track 的历史永远不会被重新评估；重复档案又通过 margin 阻断唯一正确的回溯。ESP32 盒子三次出现的场景在当前代码下必然无法完整闭环。

4. **视觉相似度被当成身份真相，但没有足够证据。**
   381 个 active 原型中 280 对相似度 ≥0.9，最高 1.0 且跨类别；同时 233 个 Object 只有 1 条观察。相似并不等于同一物，当前却用固定阈值和全量候选池直接决定关联。

5. **多入口并行 + 云端上传事实与“全本地”声明冲突。**
   `/api/capture/vlm`、`/api/capture`、`/api/observe`、replay、工作台各走不同链路；`/api/observe` 绕过隐私；同时整图已上传第三方 VLM，页面仍写“不上传”。这使数据、隐私、身份三条线都无法统一验收。

---

## 1. 当前系统真实运行方式与入口

### 1.1 启动与配置

实际运行命令（来自 `Win32_Process`）：

```text
D:\Findyy\.venv314\Scripts\python.exe -m findy
  --config .tmp_store\friday_live.yaml
  serve --host 127.0.0.1 --port 8765 --log-level info
```

这意味着：

- **`config/findy.yaml` 不是当前正式运行配置**；它只是默认示例/测试配置；
- 实际配置是 **`.tmp_store/friday_live.yaml`**；
- 因此 `config/findy.yaml` 中较新的 `privacy`、`superres`、`vision`、`processing` 段，在运行实例中并没有显式配置，而是由 `findy/config.py` 的 dataclass 默认值补齐；
- 运行开关 `auto_vlm_enabled` 又由 **`data/vision_runtime.json`** 覆盖。该文件当前为：

```json
{
  "auto_vlm_enabled": true,
  "vlm_min_interval_seconds": 60.0,
  "scene_change_threshold": 0.12
}
```

**配置优先级（实际）**：

```text
config.py dataclass 默认值
  < .tmp_store/friday_live.yaml
  < 环境变量 FINDY_*（少量）
  < data/vision_runtime.json（仅 auto_vlm/scene 参数）
  < data/vlm_providers.json（Provider 选择）
```

这导致“代码仓库里的配置”和“实际运行配置”长期分叉，是审计中必须单独记录的事实。

当前 `GET /api/status` 的关键实际值：

| 项目 | 值 |
|---|---|
| 采集源 | `esp32` |
| ESP32 地址 | `http://10.156.185.63` |
| 采集间隔 | 5.0 秒 |
| 视觉主链路 | `vision.primary=vlm` |
| 自动 VLM | `true`（运行时覆盖） |
| OWLv2 | `detector_mode=optional`，实际 `loaded=false` |
| DINOv2 | `embedder_mode=optional`，实际 `loaded=true`, dim=384 |
| 隐私门 | enabled=true, fail_closed=true, sources=`[esp32, webcam]` |
| 超分 | enabled=true, min_edge=1000 |
| 云端元数据同步 | `cloud.enabled=false` |
| 数据库 | `D:\Findyy\data\findy.sqlite` |

### 1.2 十类入口的真实调用链

> 说明：下表中的“当前前端使用”指当前 `web/` 页面实际会调用的入口；“仍可达”指 API 仍存在且可能被工作台、脚本、旧页面调用。

| # | 入口 | 触发者 | 入口函数/路由 | 实际视觉链路 | 结果是否持久化 |
|---|---|---|---|---|---|
| 1 | ESP32 图像采集 | 自动观察 / 手动抓拍 | `ContinuousObservationService.capture_once` → `Esp32Source.capture` | 设备 `POST /api/capture` 拍 JPEG，PC 再 `GET /api/photo?seq=` 拉取；设备不做识别/隐私/上传 | 是，写 `captures` + `processing_jobs` |
| 2 | 本地手动抓拍 | `/observe` 的“立即抓拍” | `POST /api/capture/vlm`（`findy/api.py:707`） | `ObservationStore.capture` → `prepare_for_recognition` → `analyze_bytes` → `VlmIdentityIngestor.ingest` | 是 |
| 3 | 自动观察 | `findy-auto-observe-supervisor` / `/api/service/start` | `ContinuousObservationService.start/_loop`（`findy/continuous.py:599,679`） | 同上，经 `ProcessingWorker` 队列 | 是 |
| 4 | Replay 回放 | CLI `python -m findy replay` | `cmd_replay` → `FindyPipeline.observe`（`findy/__main__.py:64-111`） | **旧链路**：可选静态遮罩 → OWLv2 → DINOv2 → tracks | 是，但 `simulated`/来源是 replay |
| 5 | 测试图片上传 | `/mobile`、外部客户端 | `POST /api/observe`（`findy/api.py:847`） → `FindyPipeline.observe` | **旧链路**，并且 `source_type=upload/android` 不在 `privacy.sources` 默认范围 | 是 |
| 6 | VLM 调用入口 | 自动 worker、手动快速路径、历史实验室、旧 cloud-analyze | `findy/vlm_capture.analyze_bytes`（`findy/vlm_capture.py:74`） | DeepSeek/Qwen 等 Provider 的 `generate()`；主路径实际 DeepSeek | 原始结果写 `vlm_observations`；只有调用方显式 ingest 才写 detections/tracks |
| 7 | 待确认物品入口 | `/unknown` | `GET /api/unknown`（`findy/api.py:895`） | 无视觉调用；读 `pending_links` | 否（读） |
| 8 | 用户确认物品入口 | `/unknown` 弹窗 | `POST /api/identity/claim`（`findy/api.py:936`）或旧 `PATCH /api/unknown/{id}` | `IdentityService.claim` → 建/选 track → attach detection → optional backfill | 是 |
| 9 | 历史观察回溯入口 | 用户确认后自动触发；开发入口 | `IdentityService.backfill`（`findy/identity.py:361`）；`POST /api/identity/reconcile-pending` | 仅扫描 `track_id IS NULL` 的 detections，DINO/颜色/区域打分 | 是 |
| 10 | 前端物品详情入口 | `/items` 点击卡片 | `GET /api/tracks/{id}`（`findy/api.py:1369`） | 无视觉调用；读 tracks/detections/track_events/position/memory/logs | 否（读） |

补充的仍可达入口：

- `POST /api/capture`（`findy/api.py:818`）：**旧链路**，`AutoCaptureService.capture_once()` → `FindyPipeline.observe`；工作台“立即抓拍”使用它。
- `POST /api/captures/{id}/process`（`findy/api.py:677`）：重新入队，走新 VLM 处理链。
- `POST /api/captures/{id}/cloud-analyze`（`findy/api.py:696`）：`analyze_capture` → 隐私/超分/VLM，但**只返回结果，不 ingest**，不会产生 detections/tracks。
- `POST /api/record/analyze-latest`（`findy/api.py:2269`）：读旧录制帧 → `FindyPipeline.observe`。
- `HistoryLab`（`findy/history_lab.py`）：隔离批次做隐私/超分/VLM，不写主 `captures/tracks`；这是目前最清晰的一条“实验链路”。

### 1.3 新 VLM 主链路的逐步数据流

```text
[ESP32 OV2640 800x600 JPEG]
        │  POST /api/capture + GET /api/photo?seq=N（PC 主动拉取）
        ▼
Esp32Source._capture_once                    findy/sources.py:89
  - 校验 capture.ok / jpeg_valid / seq / X-Capture-Seq / bytes
  - 写入 CaptureMeta（source=esp32, time_synced, captured_at_utc）
        ▼
ContinuousObservationService.capture_once    findy/continuous.py:584
        ▼
ObservationStore.capture                    findy/continuous.py:116
  1. 解析 JPEG -> RGB
  2. privacy.store_original=true：先保存未打码原图 data/originals/...
  3. PrivacyProcessor.process(image, esp32)  findy/privacy.py:294
       - YOLO ONNX: person / cell phone / laptop / tv
       - 回退 Haar 人脸 / HOG 行人 / 屏幕矩形
       - 纯黑遮挡 + 静态 privacy_masks
       - fail_closed=true：检测异常 => passed=false
  4. 质量评估 assess_image_quality          findy/imaging.py:77
  5. 保存处理图 data/images/... -> captures.file_path
  6. 写 captures（privacy_status、original_path、phash、processing_status=queued）
  7. 写 processing_jobs（queued）
        ▼
ProcessingWorker._loop                      findy/continuous.py:498
        ▼
ObservationProcessor.process_job            findy/continuous.py:329
  1. 校验 capture.privacy_status == passed
  2. prepare_for_recognition                 findy/continuous.py:237
       - 读 captures.file_path（已打码图）
       - 质量触发 FSRCNN x2 -> 写 *_sr.jpg，更新 enhanced_path
       - 对增强图再次执行 PrivacyProcessor.verify_enhanced
       - 失败 => processing_status=failed，拒绝 VLM
  3. 场景变化 / 最小间隔判断（phash + 上次 VLM 时间）
  4. VLM 调用 analyze_bytes(enhanced, cfg)   findy/vlm_capture.py:74
       - 读取 data/vlm_providers.json
       - 选择第一个 enabled 且有 key/model 的 Provider
       - VlmRequest(image_bytes=整张增强图, prompt=CLOUD_CAPTURE_PROMPT)
       - 失败/超时/结构不合法 => 返回 ok=false
  5. 写 vlm_observations（原始模型检测 JSON、耗时、错误）
  6. VlmIdentityIngestor.ingest             findy/vlm_identity.py:158
       - 对每个 detection：裁剪 enhanced 图 -> 色彩特征 + DINOv2 向量
       - 候选池 = 所有 active tracks（不是同类；见下）
       - 文本/外观/颜色/区域/时间/IoU 加权 -> matched/ambiguous/new
       - new: 立即创建 tracks；ambiguous: 创建 detections + pending_links
       - 写 detections、track_views、track_events
  7. record_confirmed_observation            findy/pipeline.py:765
       - position_samples（ROI 为 None、feature_bytes=0）
       - memory_events（满足移动条件时）
  8. 写 observation_opportunities（valid 仅看 source_kind）
  9. 更新 captures.processing_status=done / failed
        ▼
前端：
  /observe  -> /api/captures?limit=1, /api/captures/{id}, /api/observe/items
  /items    -> /api/objects, /api/tracks/{id}
  /unknown  -> /api/unknown
```

**关键事实：**

- 进入 VLM 的是**整张增强图**，不是逐目标裁剪图。这与“云端识别整张图片”的产品设计一致；
- 但 `VlmRequest` 的注释仍写着“应该是已经裁剪/脱敏后的物品 ROI；调用方不应默认上传整张桌面图”（`findy/vlm/providers.py:144-151`），与主链路实际行为矛盾；
- VLM 之前确实有隐私打码和超分后二次隐私校验（仅新链路）；
- 原始未打码图**在本机保存**（`privacy.store_original=true`），不是只保存打码图。

### 1.4 旧 OWLv2/DINOv2 链路

```text
FindyPipeline.observe                        findy/pipeline.py:193
  - 仅当 source_kind == esp32 且 capture.privacy_masks 非空时，手工涂黑静态矩形
  - 不做 PrivacyProcessor 的 YOLO/HOG/Haar 检测
  - 质量评估 / 保存处理图 / 写 captures
  - detector.detect(image) -> OWLv2            findy/detector.py:110
  - crop_with_margin + embedder.embed -> DINOv2
  - 对每个 detection：
      active_tracks_for_classes(class_groups) -> 候选
      combined_score(embedding/color/zone/recency/spatial)
      matched/ambiguous/new
      写 detections、track_views、pending_links、track_events
  - 写 position_samples / memory_events（仅 matched/new）
```

旧链路的隐私边界明显弱于新链路：

- 只有显式配置的 `capture.privacy_masks`，不检测人物/屏幕；
- `POST /api/observe` 的 `upload/android` 不进入 `PrivacyProcessor`；
- `/api/observe`、replay、`/api/record/analyze-latest` 都不会做 VLM 前隐私门，因为它们根本不调用 VLM。

### 1.5 实际数据流图（当前实现）

```mermaid
flowchart TD
    A[ESP32 OV2640<br/>800x600 JPEG] -->|POST /api/capture<br/>GET /api/photo?seq| B[Esp32Source]
    B --> C[ObservationStore.capture]
    C --> D[PrivacyProcessor<br/>YOLO/Haar/HOG/Screen]
    C --> O[data/originals<br/>未打码原图]
    D --> E[质量评估]
    E --> F[data/images<br/>打码处理图]
    F --> G[(captures)]
    G --> H[(processing_jobs)]
    H --> I[ProcessingWorker]
    I --> J[prepare_for_recognition<br/>FSRCNN x2]
    J --> K[PrivacyProcessor.verify_enhanced]
    K --> L{场景变化/最小间隔}
    L -->|跳过| M[processing_status=skipped]
    L -->|调用| N[VLM analyze_bytes<br/>整张增强图]
    N --> P[(vlm_observations)]
    N --> Q[VlmIdentityIngestor]
    Q --> R[裁剪 + 色彩特征 + DINOv2]
    R --> S{文本/外观/颜色/区域/IoU}
    S -->|matched| T[(tracks.update)]
    S -->|new| U[(tracks.create)]
    S -->|ambiguous| V[(pending_links)]
    T --> W[(detections)]
    U --> W
    V --> W
    W --> X[(track_views / track_events)]
    T --> Y[(position_samples / memory_events)]
    U --> Y
    W --> Z[前端: observe/items/unknown/logs]
    T --> Z
    U --> Z
```

### 1.6 与产品设计要求的偏差（先列结论）

| 产品设计要求 | 当前实际 | 偏差 |
|---|---|---|
| ESP32 负责采集，设备本地只做隐私打码和上传 | ESP32 只采集并把 JPEG 放在 `/api/photo`；PC 拉取后在 PC 上做隐私打码，再调用云端 VLM | 设备端没有隐私打码；执行位置是 PC，不是设备 |
| 云端识别整张图片 | PC 直接把整张增强图发给第三方 Provider；`cloud/` 自建服务不参与视觉识别 | “云端”是第三方模型，不是自建 Cloud Vision Engine |
| 先识别桌面背景，再以背景为参照发现物品 | Prompt 只要求“内部判断桌面主体颜色/材质”，输出没有 background 字段；无法验证模型是否真的执行第一步 | 不可审计、不可回放 |
| 开放类别、未知物品必须保留 | 类别会先被 `ObjectCatalog.match_alias` 子串归一到预设类别；无匹配才建立开放类。未知项不会进入待确认，而是直接建正式 Object | 开放类别存在，但“未知=待确认”不成立 |
| 小物体、遮挡、边缘物品 | Prompt 有要求，解析器对 bbox 做合法性过滤，无法验证召回 | 只有文字指令，没有量化验收 |
| 每个物品独立目标区域、视觉描述、识别结果 | 有 bbox/category/attributes/description；**没有模型置信度**，`confidence` 由 `uncertainty` 映射 | 结构有，但置信度是伪值 |
| 用户确认后回溯历史观察并关联 Object ID | 只回溯 `track_id IS NULL` 的检测；已归属其他 Track 的历史不处理；margin 还会阻止 | 闭环不成立 |

---

## 2. 视觉模型、Prompt 与图像处理

### 2.1 当前实际参与的模型

| 模型 | 运行位置/服务 | 当前角色 | 证据 | 实际是否参与正式识别 |
|---|---|---|---|---|
| **DeepSeek VLM** | 第三方 `https://api.deepseek.com`，OpenAI-compatible `/chat/completions` | 主视觉识别 | `data/vlm_providers.json`：`deepseek` enabled, model `deepseek-flash`, timeout 120；`findy/vlm/providers.py:918-931`；`GET /api/status` | **是**。数据库有 3,950 条 `vlm_observations(status=ok)` |
| **OWLv2** | 本机 CPU，`models/owlv2-base` | 旧本地开放词表检测 | `findy/detector.py:63-166`；`config/findy.yaml:35-42` | **否**（连续链路不调用；`GET /api/status` 显示 loaded=false）。但旧入口仍可达 |
| **DINOv2** | 本机 CPU，`models/dinov2-small` | 384 维外观向量 | `findy/embedder.py:35-109`；`GET /api/status` loaded=true, dim=384 | **是，且是新 VLM 身份链路的实际依赖**。`findy/vlm_identity.py:73-84` 每个 crop 调 `pipeline.embedder.embed([crop])` |
| **Privacy YOLO** | 本机 CPU，`models/privacy_yolo26s.onnx` | person/cell phone/laptop/tv 检测 | `findy/privacy.py:70-152` | **是**（新链路采集时调用） |
| **Haar/HOG/屏幕启发式** | 本机 OpenCV | YOLO 不可用时的回退 | `findy/privacy.py:154-261` | 条件启用 |
| **FSRCNN x2** | 本机 CPU，`models/FSRCNN_x2.pb` | 质量触发的真实超分 | `findy/superres.py:67-212` | **是**（800x600 输入触发 min_edge=1000，实际每帧都超分） |
| Qwen / Doubao / GLM / ERNIE | 未启用 | Provider 适配器/备用配置 | `findy/vlm_ui.py:27-62`、`config/vlm.yaml` | **否**；当前无 failover |

**结论：**

- 当前实际主模型是 **DeepSeek `deepseek-flash`**，但该 Provider 没有返回精确后端版本；“V4.1 Flash”是 UI 文案，不是可验证的模型版本。**精确版本 NOT VERIFIED。**
- **没有运行时备用模型**：`analyze_bytes` 只使用 `_pick()` 返回的第一个启用 Provider；Provider 失败不会切到第二个。
- `config/vlm.yaml`（Qwen/Doubao/ERNIE/GLM 示例）和 `data/vlm_providers.json`（主应用实际使用）是两套配置；前者不被主链路读取。
- OWLv2 权重仍保留（约 620 MB），但连续链路不加载；旧 API 仍可触发懒加载。它不是“已删除”，而是“仍可达的旧实现”。
- DINOv2 在配置上标为 `optional`，但新 VLM 链路对每个 detection 调用它。若 DINO 加载失败，`_embed_crop` 返回空向量并退回文本/颜色，不阻塞 VLM；但 `tracks.prototype` 会因此缺少稳定外观，后续匹配更依赖文本/颜色。

### 2.2 Prompt 清单

| 常量 | 文件/行 | 实际使用 | 主要字段 |
|---|---|---|---|
| `CLOUD_CAPTURE_PROMPT` | `findy/vlm_capture.py:25-41` | **主链路实际使用**：自动 worker、手动 `/api/capture/vlm`、`analyze_capture`、HistoryLab `cloud_vlm`、`tools/cloud_observer.py` | `detections[bbox, category, attributes, description]`, `candidate_matches`, `event_hypothesis`, `uncertainty`, `evidence_level` |
| `VLM_PROMPT` | `findy/vlm/providers.py:44-71` | 默认 `VlmRequest.prompt`；`vlm_ui.test_provider` 用它；benchmark 默认使用 | 同上，但更通用 |
| `VLM_PAIR_PROMPT` | `findy/vlm/providers.py:73-93` | 仅 `findy/vlm/pair_benchmark.py` 与测试 | 双图 `same_object`、`position_changed` |
| `config/vlm.yaml` | 配置示例 | 不被主链路读取；只用于 `findy.vlm.config` / benchmark | Provider 配置，不是 Prompt |

**Prompt 版本管理：** `vlm_observations` 只保存 `provider`、`model_id`、`detections_json`、`raw_text`、`latency_ms`，**没有保存 Prompt 文本、Prompt hash、Prompt 版本或模型返回的 response model/version**。因此无法从数据库追溯“这条结果由哪版 Prompt 生成”。这是后续重构必须补的审计字段。

### 2.3 对 `CLOUD_CAPTURE_PROMPT` 的逐项核验

实际 Prompt（节选）：

```text
你是 Findy 的桌面物品盘点助手。只根据这张图，输出一个 JSON 对象...
目标：先把整张桌面看一遍，在内部判断桌面的主体颜色和材质；
然后列出所有与桌面主体颜色/材质明显不同的、可以独立识别的物品...
JSON 必须严格包含：
{"detections":[{"bbox":[x1,y1,x2,y2],"category":"具体物品名称",
"attributes":{"颜色":"","材质":"","位置":"","状态":""},
"description":"只描述可见外观"}],"candidate_matches":[],
"event_hypothesis":"unknown","uncertainty":"low|medium|high",
"evidence_level":"direct_visual|weak_inference|unknown"}
```

逐条结论：

1. **Prompt 只有一份主用版本**（`CLOUD_CAPTURE_PROMPT`），不存在“新入口用新 Prompt、旧入口用旧 Prompt”的分裂；但 `VLM_PROMPT` 作为默认值仍存在，`vlm_ui.test_provider` 实际测试的是另一份 Prompt。
2. **不同入口共用 `analyze_bytes`，因此共用 Prompt**：自动、手动、HistoryLab、旧 `cloud-analyze` 都是。
3. **旧 Prompt 仍被调用**：`VLM_PROMPT` 被 `VlmRequest` 默认值和 Provider 连通性测试调用；`VLM_PAIR_PROMPT` 被 pair benchmark 调用。
4. **是否真的先识别桌面背景：无法验证。** Prompt 只要求“在内部判断”，输出没有 `background`、`desk`、`reference` 字段。模型即使跳过了这一步，后端也无法知道。
5. **是否开放类别：部分成立。** Prompt 要求具体名称、不要泛化词；但后端 `ObjectCatalog.match_alias()` 用**子串**把具体名称归一到预设类别。例如“白色87键机械键盘”会被归到“键盘”，“黑色鼠标垫”会被归到“鼠标”。因此模型输出是开放的，落库类别却是封闭/半封闭的。
6. **是否要求模型返回无法识别的物品：** Prompt 要求“看不清写 `未知物品-外观描述`”。但实际 `VlmIdentityIngestor` 对 `NEW` 直接建正式 Object，未知项不会进入待确认。
7. **小物体/遮挡策略：** Prompt 第 1、4、9 条有明确文字要求；没有量化阈值、没有单独字段，也没有用 ground truth 验证召回。
8. **输出解析丢失目标：** `analyze_bytes` 只接受 `bbox` 为 4 个可转 float 的数组且 `x2>x1,y2>y1`；非法 bbox 被静默 `continue`，没有计数、没有错误项。`vlm_max_detections` 默认 40（实际 Prompt 说最多 50），超过 40 直接截断。没有重叠框去重。
9. **是否有置信度和目标区域：** 有 bbox；**没有模型置信度字段**。`vlm_capture.py:141` 明确写入 `"confidence": None`。后端 `VlmIdentityIngestor` 用 `UNCERTAINTY_CONF` 把 `uncertainty` 映射为 `0.82/0.62/0.42` 的伪置信度（`findy/vlm_identity.py:34,170-171`）。
10. **是否有 JSON Schema 或结构化输出约束：** 没有调用 API 的 `response_format`/JSON Schema；只有 `extract_json_object()` + `validate_vlm_payload()` 的事后校验（`findy/vlm/providers.py:192-309`）。校验只检查字段存在/类型，不检查 bbox 是否在 [0,1]、不检查 category 是否在词表、不检查 `detections` 是否与 `candidate_matches` 一致。

**特别问题：Provider 连通性测试与生产 Prompt 不一致。** `vlm_ui.test_provider` 调用 `provider.generate(VlmRequest(image_bytes=_test_jpeg()))`（`findy/vlm_ui.py:177`），使用默认 `VLM_PROMPT`；生产使用 `CLOUD_CAPTURE_PROMPT`。所以“测试通过”不能证明生产 Prompt 能被该模型正确遵循。

### 2.4 完整图像处理链路

| 环节 | 实际实现 | 输入 | 输出 | 是否持久化 |
|---|---|---|---|---|
| 设备采集 | `Esp32Source._capture_once` | HTTP `/api/capture` 响应 | JPEG + `CaptureMeta` | 设备只保留最近一张 RAM 图；PC 收到后保存 |
| 原图保存 | `ObservationStore.capture` | JPEG | `data/originals/YYYY/MM/DD/*.jpg`（未打码） | `captures.original_path` |
| 隐私打码 | `PrivacyProcessor.process` | RGB 800x600 + static masks | 纯黑遮挡后的 RGB | 处理图 `data/images/...` |
| 质量评估 | `assess_image_quality` | 打码图 | flags/brightness/laplacian | `captures.quality_json` |
| 质量门控 | `ObservationStore` + worker | flags | `privacy_failed` 时 failed；质量仅在新链路用于触发超分，不阻塞 VLM | `captures.processing_status` |
| 超分 | `enhance_if_needed` | 打码图 + flags | FSRCNN x2 1600x1200 | `*_sr.jpg`, `captures.enhanced_path` |
| 增强图隐私复验 | `PrivacyProcessor.verify_enhanced` | 增强图 | 通过/失败 | `captures.privacy_json` |
| VLM 输入 | `analyze_bytes` | **整张增强图** | JSON detections | `vlm_observations.detections_json` |
| 目标裁剪 | `VlmIdentityIngestor` | 增强图 + bbox_norm | crop JPEG | `data/crops/{capture_id}/vlmXX_*.jpg` |
| 特征 | DINOv2 + 15 维 HSV | crop | 384 维向量 + 颜色直方图 | `detections.embedding/color_hist`, `tracks.prototype`, `track_views` |

**回答关键问题：**

- **上传整图还是裁剪图：** VLM 主链路上传**整张增强图**；裁剪图只用于本地身份特征和前端展示。
- **是否重复裁剪：** 没有“先 OWLv2 检测再 VLM”的重复裁剪。新链路直接整图 VLM；旧链路只 OWLv2，不调用 VLM。
- **是否存在先检测再 VLM 的旧流程：** 旧 `/api/capture`、`/api/observe`、replay 只做 OWLv2，不做 VLM；`/api/captures/{id}/cloud-analyze` 是“对已保存图直接 VLM”，不先 OWLv2。没有发现“先 OWLv2 再 VLM”的组合路径。
- **不同入口绕过图像处理：**
  - `/api/observe`（upload/android）→ `FindyPipeline.observe`，**绕过 PrivacyProcessor**；
  - `/api/record/analyze-latest` → 旧 pipeline；
  - `analyze_capture` 对 `privacy_status=passed` 的图不再重新检测，只在 `not passed` 时现场过隐私门；超分后**没有** `verify_enhanced`；
  - `/api/capture/vlm` 和自动 worker 使用 `prepare_for_recognition`，是唯一对超分后图像再验隐私的路径。
- **超分是否执行：** 是。当前设备 800x600，`min_edge=1000`，`enhance_if_needed` 触发 FSRCNN x2；数据库 `superres_json` 有 1600x1200 证据。100 个完成任务的超分中位 324 ms。
- **超分结果是否进入模型输入：** 是。`prepare_for_recognition` 返回 `enhanced` bytes，`process_job` 用它调用 `analyze_bytes`；`/api/capture/vlm` 也用 `prepared["bytes"]`。
- **原始图和处理图如何保存：** `original_path` 未打码原图，`file_path` 打码处理图，`enhanced_path` 超分图；三者都是本地文件路径。
- **隐私是否在上传前完成：** 对新链路是；对 `/api/capture/vlm` 是；对 `analyze_capture` 只在 `privacy_status != passed` 时补做；对 `/api/observe` 旧链路根本没有隐私门；对 `HistoryLab` 有隐私门但超分后不复验。

### 2.5 模型响应解析与结构

`findy/vlm_capture.py:120-146` 的实际转换：

```python
payload = result.payload if result.schema_valid else None
for d in payload["detections"]:
    bbox = d["bbox"]                  # 只接受 4 个 float
    bbox_norm = clamp(0, 1)
    if x2 <= x1 or y2 <= y1: continue # 静默丢弃
    detections.append({
        "category": str(d["category"] or "未知物品"),
        "bbox_norm": bbox_norm,
        "attributes": dict or {},
        "description": str or "",
        "confidence": None,           # 模型没有 confidence，后端也不补
        "source": "vlm",
    })
    if len(detections) >= cfg.vision.vlm_max_detections:
        break
```

**经过的转换次数：**

```text
Provider HTTP JSON
  -> extract_text (OpenAI choices[0].message.content)
  -> extract_json_object (裸 JSON/代码块/前后文字)
  -> validate_vlm_payload (结构/类型)
  -> analyze_bytes 规范化 (clamp bbox, drop invalid, cap 40, confidence=None)
  -> vlm_ingestor (bbox_norm -> bbox_px on enhanced image, crop, class alias, score, track)
  -> detections row (bbox_norm/bbox_px/conf/link_*)
  -> 前端 API view (_quality_from_row / detection view)
```

共 **6 层转换**。其中只有 `vlm_observations.detections_json` 保存“规范化后”的 detections；模型原始 `raw_text` 只截断保存前 2,000 字符（`findy/vlm_capture.py:162`），更长的原始输出不可恢复。

**实际某条 VLM 观测（数据库只读样本）：**

```json
{
  "category": "黑色笔记本电脑",
  "bbox_norm": [0.0, 0.0, 0.3, 0.36],
  "attributes": {"颜色": "黑色", "材质": "unknown", "位置": "左上角", "状态": "打开"},
  "description": "黑色笔记本键盘面局部",
  "confidence": null,
  "source": "vlm"
}
```

该条来自 `vlm_observations`，同一帧有 15 个 detection；说明模型能返回多个目标，但也出现了“黑色鼠标垫”“手部局部”“手腕及手链”等非目标/身体局部。

---

## 3. 识别结果数据结构

### 3.1 模型侧理想 Schema 与实际 Schema

Product 设计要求（推导）：

```text
background: {color, material, visual_features}
objects: [
  {object_key/bbox, name, category?, description, confidence, visual_features,
   is_unknown, target_region, ...}
]
```

当前实际模型输出：

```json
{
  "detections": [
    {
      "bbox": [x1, y1, x2, y2],
      "category": "中文物品类别",
      "attributes": {"颜色": "...", "材质": "...", "位置": "...", "状态": "..."},
      "description": "只描述可见外观"
    }
  ],
  "candidate_matches": [
    {"candidate_id": "...", "score": 0.0, "reason": "..."}
  ],
  "event_hypothesis": "...",
  "uncertainty": "low|medium|high",
  "evidence_level": "direct_visual|weak_inference|unknown"
}
```

模型输出**没有**：`background`、`object_id`、`confidence`、`is_unknown`、`visual_features`、`track_id`、`time`、`source_device`。

### 3.2 当前数据库中的“识别结果”字段

| 字段 | 所在表 | 来源 | 是否权威 | 说明 |
|---|---|---|---|---|
| `category` / `name_zh` | `object_classes` / `detections.class_id` | 模型 category → `match_alias` 或 `ensure_object_class` | 半权威 | 具体名称会因为子串匹配被折叠为预设类别 |
| `description` | `tracks.visual_description` / `tracks.description` | 模型 description / 用户输入 | 混合 | 同一个字段既存系统视觉描述又存用户备注（`tracks.description` 是用户） |
| `attributes_json` | `tracks` | 模型 attributes | 权威（原始可见属性） | 但只在 matched/new 时更新；不会保存每次观测的属性历史 |
| `conf` | `detections` | `uncertainty` 映射 | **伪值** | 不是模型置信度；`uncertainty` 缺失时默认 0.42 |
| `bbox_norm` | `detections` | 模型 bbox（clamp 0–1） | 权威（相对增强图） | 与 `captures.image_width/height` 可能不一致：后者记录原图 800x600，bbox_px 是增强图 1600x1200 坐标 |
| `bbox_px` | `detections` | `bbox_norm * enhanced.size` | 临时/可能错位 | 用增强图尺寸计算，但 captures 宽高是原图；UI 主要用 bbox_norm |
| `crop_path` | `detections` | 从增强图裁剪 | 派生 | 不是模型输出；超分后的 ROI 副本 |
| `embedding` | `detections` | DINOv2(crop) | 派生特征 | 384 维 float32 |
| `color_hist` | `detections` | `color_features(crop)` | 派生特征 | 15 维 HSV |
| `track_id` | `detections` | 匹配结果 | 身份关系 | NULL = 未归属（pending） |
| `pending_link_id` | `pending_links` | 证据 | 身份候选 | 不是 Object ID |
| `object_uid` | `tracks` | UUID | 稳定对外 ID | API 部分返回；数据库主键仍是 `tracks.id` |
| `captured_at_utc` | detections/captures | 设备 SNTP / 客户端 | 权威（未同步则 NULL） | 不得用 `received_at_utc` 冒充 |
| `source_kind` | captures | 采集源 | 权威 | 证据来源 |
| `vlm_provider/model_id` | captures/vlm_observations | 调用时 | 审计 | 但无 Prompt 版本 |

### 3.3 数据字段权威性分类

**权威字段：**

- `captures.id`（帧/抓拍）
- `captures.sha256`、`captured_at_utc`、`source_kind`、`device_seq_raw`
- `detections.id`（Observation ID）
- `detections.capture_id`、`bbox_norm`、`class_id`、`captured_at_utc`
- `tracks.id`（Object ID）、`tracks.object_uid`（对外稳定 ID）
- `tracks.first_detection_id`（永久首见证据）
- `pending_links`（匹配灰区状态）
- `vlm_observations`（原始调用证据）

**派生/临时字段：**

- `detections.conf`（由 `uncertainty` 映射）
- `detections.bbox_px`（从 bbox_norm 与增强图尺寸计算）
- `detections.crop_path`（可重新生成）
- `tracks.prototype`、`tracks.color_hist`（模型/裁剪派生物）
- `tracks.last_seen_utc`、`last_region_id`（从观测汇总）
- `captures.detections_count`（汇总）
- `captures.status`（处理状态混合了 `ok/low_quality/captured/recorded`）

**已经失去作用/历史遗留：**

- `captures.status='recorded'`（24,081 条）：旧 2 秒连续观察导入，只有原图，没有识别；`/api/diagnostics/consistency` 专门解释它。
- `detections.link_status='ambiguous'` 但同时 `track_id IS NULL`：351 条中很多已经通过 pending 处理或未被处理；这是历史状态，不是当前身份。
- `tracks.movement_status` 的 `NEVER_MOVED/MOVED_STABLE` 只在 `MemoryEventTracker` 中维护，但 `tracks.lifecycle_status` 从不因移动自动改变；二者语义容易混。
- `data/unknown_items.json`（10 条）：旧待认 JSON，当前 `/api/unknown` 不读它。

### 3.4 模型多物品丢失/重复排查

| 风险 | 代码事实 | 结论 |
|---|---|---|
| 模型返回多个，后端只保存部分 | `analyze_bytes` 遍历全部 detections，但非法 bbox 静默丢弃；上限 40 | 可能丢失；无丢弃计数 |
| 未知类别被丢弃 | `_resolve_class` 无别名时 `ensure_object_class` 创建开放类，不丢弃 | 不丢弃，但被自动建正式 Object |
| 一个物品生成多个候选 | `link_candidates` 每 detection 最多 3 条；pending 只 1 条 | 候选是正常设计；没有看到同一 detection 多个 pending |
| 一个目标重复写库 | `pending_links.detection_id UNIQUE`、`processing_jobs.capture_id UNIQUE` 保护；但 `vlm_observations` 每次重试都新增 | **同一 capture 重复 VLM 调用/重复观测记录**；detections 不重复，因为 ingest 只在成功时执行一次/重试时可能重复 |
| bbox 缩放不一致 | bbox_norm 相对增强图；bbox_px 用增强图尺寸；captures.width/height 是原图 | 存在单位不一致；UI 用 norm 尚可，但任何使用 bbox_px + captures 宽高的代码都会错 |
| 裁剪图与原始图不对应 | crop 从 enhanced 图裁剪，bbox 也是 enhanced 坐标；一致 | 对增强图一致；与 originals 不是同一坐标系 |
| Image ID / Observation ID / Track ID 混淆 | 无 `image_id`；`capture.id`、`detections.id`、`tracks.id` 三套；API 文档有时称为 object_id | 命名和类型不统一 |
| 不同入口结构不同 | 旧 `pipeline.observe` 返回 `class`/`confidence`；新 `VlmIdentityIngestor` 返回 `category`/`description`/`attributes` | **是**，前端/工作台需兼容两套 |

**关键数据异常：**

- `pending_links` 506 条，其中 350 条仍 `pending`，23 条 `confirmed`，133 条 `rejected`。
- `detections.link_status`：`matched 1101`、`ambiguous 351`、`new 247`、`manual 156`。
- 其中 351 条 `ambiguous` 中，350 条对应未归属 detections；1 条已归属（可能由后续确认/回溯造成），需在重构时清理状态定义。
- 当前 `captures.processing_status`：`done 129`、`failed 1,965`、`skipped 3,865`、`captured 24,081`（旧数据为主）。数据库是活动库，数字会随服务变化，本报告使用审计快照。

---

## 4. 物品身份管理体系

### 4.1 实际概念映射

| 产品概念 | 当前实际表 | 关键字段 | 问题 |
|---|---|---|---|
| Category | `object_classes` | `id`, `name_zh`, `name_en` | 127 个类中 104 个是 VLM 动态生成的描述性类别，概念层级混杂 |
| Object | `tracks` | `id`, `object_uid`, `class_id`, `label`, `prototype`, `lifecycle_status` | **tracks 同时承担 Object 和 Track 两种职责** |
| Observation | `detections` | `id`, `capture_id`, `track_id`, `bbox_norm`, `conf` | 没有独立 Observation 表；detection 只在 VLM/OWL 成功时创建 |
| Track | 没有独立实体 | — | `track_views` 是多视角身份样本，不是时间跟踪；`tracks` 不是 Track |
| Track View | `track_views` | `track_id`, `embedding`, `detection_id` | 身份 gallery，不是视频跟踪状态 |
| Track Event | `track_events` | `kind`, `detail_json` | 审计日志，不是跟踪事件 |
| Claim | `track_events.kind='identity_claim'` + `detail_json.claim_id` | 无表、无唯一键 | 不能可靠查询/撤销/审计 |
| Pending Link | `pending_links` | `detection_id`, `best_track_id` | 只表示“与已有 Object 的匹配灰区”，不是未知物品池 |

`findy/identity.py:3-7` 的原话是：

```text
Object ID：tracks.id，对外稳定号为 tracks.object_uid；
Observation：detections，track_id 为空表示尚未归属身份。
```

这不是文档疏漏，而是当前实现的核心抽象：**Object 与 Track 共用 `tracks` 行**。

### 4.2 Object ID 的生成与稳定性

- `Database.create_track()` 生成 `object_uid = f"obj-{uuid4().hex[:16]}"`（`findy/db.py:1303-1321`）。
- 当前库 388 个 track 全部有唯一 `object_uid`；`idx_tracks_object_uid` 存在且 unique。
- 但 API 对外大量使用整数 `track_id`：
  - `/api/objects` 返回 `track_id` + `object_uid`；
  - `/api/tracks/{id}` 用整数；
  - `/api/observe/items` 返回 `object_id` + `object_uid`；
  - `cloud_sync` 的 `object_ref` 用 `str(track_id)`（`findy/cloud_sync.py:137`），不是 `object_uid`；
  - `position_samples` / `memory_events` / `user_logs` 全部使用 `object_id`（整数）。
- `merge_tracks()` 把 source 的 detections/views/position/logs/lifecycle/ai/memory 迁到 target，然后 `source.status='merged'`；**source 的 `object_uid` 不再被任何对象引用**，没有 UID alias 表。若外部系统曾缓存 source 的 UID，合并后无法解析到 target。
- `split_track_detections()` 创建新 `object_uid`，迁移 detections/views/position/memory，但没有迁移 `user_logs`、`pending_links`、`lifecycle_events`、`ai_habit_inferences`（见 `findy/db.py:434-515`）。

**结论：** 数据库主键稳定，但“对外 Object ID”的语义不统一（integer vs uid），且 merge/split 后 UID 解析没有别名机制。重构时应把 `objects.object_uid` 作为唯一对外 ID，并禁止业务 API 暴露裸 `tracks.id`。

### 4.3 Category 与 Object 的关系

- `tracks.class_id` 是**单个**类别，创建时确定；后续 `update_track_visual()` 不更新 class_id。
- 物理物品在 VLM 中类别可能变化：
  - 第一次“普通盒子” → 盒子；
  - 第二次“米色盒子” → 米色盒子（可能是新开放类）；
  - 第三次“电子设备外壳” → 电子设备外壳。
- 当前 `_resolve_class` 只做“第一次建 Object 时”的类别归一；匹配到已有 Object 时不会更新其 `class_id`。因此**Object 的 Category 是首见快照，不是观测属性**。这是错误的建模方向：类别应是 Observation 的属性，Object 可以有多个候选类别/用户确认类别。

**数据证据：**

- 127 个 `object_classes`，23 个来自 `config/objects.yaml`，104 个是 VLM 动态创建（如 `白色纸堆`、`米色抽纸包`、`白色线缆束`、`手部局部`、`手腕及手链`、`黑色遮挡块`、`白色运动鞋`）。
- 这些类被直接用于建 Object，导致“类别爆炸”和“同一物品多类别多档案”。

### 4.4 待确认物品闭环

产品要求闭环：

```text
未知物品出现
→ Pending Candidate
→ 前端展示
→ 用户填写名称
→ Claim
→ Object 创建
→ 历史观察检索
→ Identity Linking
→ 后续观察关联
→ 轨迹和记忆更新
```

当前实际：

```text
VLM 识别
→ 若无高分候选（new）
→ 立即创建 tracks 正式档案（user_confirmed=0）
→ 出现在“我的物品”
→ 不会进入 /unknown
```

```text
VLM 识别
→ 若 0.72~0.72 或 top2 margin 不足（ambiguous）
→ detections.track_id=NULL + pending_links
→ /unknown 显示
→ 用户 claim
→ 新建/选择 tracks
→ attach 当前 detection
→ backfill 仅扫描 track_id IS NULL 的 detections
→ 写入 track_views / position_samples / memory_events
→ 若历史 detection 已属于其他 track，则完全不会被处理
```

**断点清单：**

1. **未知物品没有“待确认”状态**：`new` 直接建正式 Object，`user_confirmed=0`，前端“我的物品”会显示它。当前 377/381 active Object 属于未确认。
2. **`/unknown` 不是未知物品列表**：只显示 `pending_links`（与已有 Object 的灰区匹配），不显示“没有候选的新 Object”。
3. **用户确认后只 attach 当前 detection**：`IdentityService.claim` 先 `_attach_detection(det)`，然后 `backfill`。当前 detection 一定关联；历史不一定。
4. **backfill 只处理未归属**：`db.unassigned_detections()` 明确 `d.track_id IS NULL`。已属于其他 Track 的历史不会进入候选，也就不能被合并/拆分/重绑。
5. **margin 保护在重复档案下会阻止正确回溯**：回填要求目标分数比“最佳其他 track”高 `history_match_margin=0.04`。当前同标签重复档案大量存在，导致真正同一物品的旧 detection 被竞争档案“压住”。
6. **没有“确认后重新评估 pending”之外的全局一致性检查**：`backfill` 只跑一次；后续新观察靠实时匹配，不保证旧 pending 都会被重新评估。
7. **用户确认事件不是一等实体**：`claim_id` 只在 `track_events.detail_json` 中；没有 claim 表、没有唯一约束、没有“当前有效认领”状态。撤销靠扫描 detail JSON，性能和一致性都弱。
8. **最终两个用户命名 Object（track 387/388）没有 `identity_claim` 事件**：`tracks.user_confirmed=1`、detection.link_method=`claim_new`，但 `track_events` 无对应记录。说明当前审计链存在“关系已写、事件未写”的路径或历史版本差异；不能依赖事件表还原全部认领。
9. **`/api/identity/claims/{claim_id}` 只按 `detail_json LIKE` 查**：没有索引，claim_id 不是外键；撤销依赖事件 detail 中的 links 清单。
10. **前端撤销只在内存变量 `lastClaimId`**：刷新页面即丢失；没有“最近认领列表”或服务端未完成认领查询。

### 4.5 视觉重识别：真正执行身份匹配的代码

有两条：

**A. 新 VLM 链路：`VlmIdentityIngestor`**

候选池：

```python
def _candidate_tracks(self, class_id, class_zh):
    return self.db.list_tracks(status="active", limit=1000)
```

（`findy/vlm_identity.py:135-138`）

**不是同类候选池，而是所有 active tracks（上限 1000）。** 类别只通过 `cross_class_factor=0.92` 降权，不硬切。这是为了应对 VLM 类别漂移，但也会让键盘/鼠标/盒子互相比较。

打分（有 DINO 时）：

```text
score = 0.30 * text_sim
      + 0.40 * visual_sim
      + 0.10 * color_sim
      + 0.08 * zone
      + 0.07 * recency
      + 0.05 * IoU
```

- `visual_sim` = 主 prototype + 最近 8 个 track_views 的最大余弦；
- `text_sim` = 2-gram 重叠系数；
- `zone` = 同区域 1.0 / 异区 0.35 / 未知 0.5；
- `recency` = 24h 半衰；
- 跨类别 ×0.92；
- 阈值：`vlm_accept_threshold=0.72`，`vlm_uncertain_threshold=0.72`（实际代码用同一个值），`vlm_match_margin=0.04`；
- top1-2 margin 不足或分数落在 0.72 以下 => ambiguous/new。

**B. 旧 OWLv2 链路：`FindyPipeline.observe`**

候选池：

```text
同类 ∪ matching.class_groups（键盘/笔记本、手机/充电器）
```

打分：

```text
combined_score(embedding, color, zone, recency, weights, spatial_iou)
accept=0.82, uncertain=0.70, margin=0.04
```

**C. 历史回溯：`IdentityService.backfill`**

```text
score = 0.82 * visual + 0.13 * color + 0.05 * zone
要求 target_score >= 0.86
  且 emb_sim >= 0.84
  且 (target_score - best_other) >= 0.04
  且同一 capture 不重复
  且最多 100 条
```

### 4.6 视觉重识别的真实状态：数据库关联 ≠ 视觉身份成功

**不能因为 `detections.track_id` 相同就认为视觉重识别正确。** 当前证据：

- 381 个 active Object 中，233 个只有 1 条 observation（61.2%）；
- 只有 148 个 Object 有 >1 条 observation；
- 同标签重复严重：
  - `笔` 20 个 Object；
  - `白色线缆束` 20 个；
  - `白色纸堆` 18 个；
  - `黑色线缆束` 15 个；
  - `鼠标` 14 个；
  - `键盘` 10 个；
- 381 个 DINOv2 384 维原型中，280 对相似度 ≥0.9，15 对同标签 ≥0.9，最高 1.0；甚至跨类别出现 1.0（如 `黑色数据线束` vs `白色纸堆`、`红色包装盒` vs `红色包装盒`、`白色小物件` vs `灰色小物件`）。
- `duplicate_track_suspects(0.92)` 当前就能列出多对：键盘 15↔388 0.9885、键盘 244↔388 0.9342、耳机 276↔333 0.9881、充电器 291↔292 0.9635、笔 131↔136 0.9424 等。

**根因：**

1. DINOv2 在相似外观/小目标/纯色盒子上区分度不足；同一个 crop 产生近乎相同向量。
2. 候选池是全部 active tracks，跨类别只降权 8%，容易误配。
3. 阈值和 margin 是固定值，没有按类别/尺度/设备校准。
4. 没有“同帧排除”之外的时空约束（例如同一相机短时间内的位置连续性）。
5. 没有人工确认的负样本/难负样本训练或阈值校准。
6. 没有把“用户确认”作为身份锚点强约束（`user_confirmed` 只用于展示，不参与匹配权重）。

### 4.7 历史回溯失败的直接示例

当前最终用户命名的键盘 Object `track 388`（label=`白色静音键盘`）只有 1 条 observation。数据库中有一批未归属的键盘检测与它的 DINO 余弦相似度 ≈0.99：

```text
det 1293 (capture 24839)  sim 0.99156
det 1230 (capture 24783)  sim 0.99146
det 814  (capture 24432)  sim 0.99087
det 1168 (capture 24728)  sim 0.99087
...
```

按 `IdentityService._score_detection` 复算 det 1293：

```text
track 388 (白色静音键盘): score 0.9911, visual 0.9916
track 15  (橙色键盘):     score 0.9809, visual 0.9840
track 244 (键盘):          score 0.9510, visual 0.9644
```

`target_score - best_other = 0.0102 < history_match_margin 0.04`，因此 `backfill` 不会把 det 1293 归到 track 388，尽管视觉相似度 0.99。

这不是“模型没识别出来”，而是**身份候选竞争 + 重复档案 + margin 保护**导致历史闭环失败。

同一问题在 `track 387`（label=`ESP32开发板盒子`，class=`白色充电宝`）上同样存在：它只有 1 条 observation，候选历史 `充电器`/`白色插排` 的相似度 0.90~0.94，但无法判断是否同一物理物品（无 GT，**NOT VERIFIED**）。

---

## 5. Observation、Track、记忆系统

### 5.1 三个概念的实际职责

| 概念 | 实际承载 | 是否独立 | 说明 |
|---|---|---|---|
| Object | `tracks` 行 | 否，与 Track 合并 | 有 first/last、prototype、lifecycle、movement |
| Observation | `detections` 行 | 是（表存在） | 有 capture、bbox、class、embedding、time |
| Track | 无 | 否 | `track_views` 不是 tracking；`track_events` 是审计事件 |
| Frame/Capture | `captures` | 是 | 一次设备抓拍 |
| Model Observation | `vlm_observations` | 是 | 一次 VLM 调用，不是物品观察 |
| Observation Opportunity | `observation_opportunities` | 是 | 帧级“是否有效观察机会” |
| Position Sample | `position_samples` | 是 | 已确认身份的位置学习样本 |

**命名冲突：**“observation” 在数据库里至少有 4 种含义：`detections`（物品观察）、`vlm_observations`（模型调用）、`observation_opportunities`（帧机会）、`position_samples`（位置样本）。这是后续重构必须一次性消除的语义债。

### 5.2 关系检查

| 问题 | 当前事实 | 结论 |
|---|---|---|
| Track 是否被当作永久 Object ID | 是，`tracks.id` 同时是 Object ID 和 Track ID | **根因级问题** |
| 一个 Object 可否关联多个 Track | 不能，因为 Object 就是 Track | 不支持多段跟踪 |
| 一个 Object 可否关联多个 Observation | 可以，`detections.track_id` 一对多 | 支持 |
| Observation 是否有来源图像和时间 | 有 `capture_id`，可 JOIN `captures`；`detections.captured_at_utc` 可为 NULL | 支持，但时间可信性不总是写入 |
| 不同设备观察同一 Object 如何关联 | 没有设备级隔离；候选池全局，仅靠外观/文本/区域 | **可能跨设备合并；无设备策略** |
| 移动轨迹是否根据真实 Observation | 是，`memory_events` 只由 `record_confirmed_observation` 触发；但对象只有 1 条 Observation 时不会产生 | 部分支持 |
| 历史观察是否可重新关联 | 只能从未归属 `track_id IS NULL` 的 detections；不能重绑已归属 | **关键断点** |
| 撤销身份关系是否破坏历史 | `undo_claim` 删除对应 memory/position，detach detection；不删除原始 capture；但会删除 memory 事件，撤销后不可恢复 | 证据保留，但记忆事件被删 |
| 物品日志是否与 Observation 同源 | 用户日志独立表；系统事件来自 track_events/lifecycle_events | 分源，当前 0 条用户日志 |
| 最近位置是否从真实 Observation 计算 | `tracks.last_region_id` 由 observation 更新；`track_region_history` 从 detections JOIN captures | 是，但 `last_seen_utc` 和 `last_confirmed_seen_at` 语义不同 |

### 5.3 实际 ER 图

```mermaid
erDiagram
    cameras ||--o{ captures : has
    cameras ||--o{ regions : defines
    cameras ||--o{ observation_opportunities : observes
    captures ||--o{ detections : contains
    captures ||--o{ vlm_observations : inferred_by
    captures ||--o| observation_opportunities : opportunity
    object_classes ||--o{ detections : classifies
    object_classes ||--o{ tracks : classifies
    tracks ||--o{ detections : owns
    tracks ||--o{ track_views : has_views
    tracks ||--o{ track_events : logs
    tracks ||--o{ position_samples : samples
    tracks ||--o{ memory_events : moves
    tracks ||--o{ lifecycle_events : lifecycle
    tracks ||--o{ user_logs : logs
    tracks ||--o{ ai_habit_inferences : infers
    detections ||--o| pending_links : pending
    detections ||--o{ link_candidates : candidates
    detections ||--o{ track_views : view_of
```

**说明：**

- 图中没有 `objects` 实体；`tracks` 就是 Object。
- `tracks ||--o{ detections` 是“一个 Object 多条 Observation”；不是“一个 Track 多条 Observation”的原意。
- `vlm_observations` 不是 Object Observation，而是模型调用日志；它与 `detections` 之间没有外键/一对一关系，只有 `capture_id`。
- `pending_links` 是 `detections` 的 0/1 扩展，不是 Object 候选表。

### 5.4 建议的目标 ER（概念级）

```mermaid
erDiagram
    cameras ||--o{ captures : captures
    captures ||--o{ observations : produces
    objects ||--o{ observations : identified_as
    objects ||--o{ identity_candidates : has
    observations ||--o{ identity_candidates : proposes
    objects ||--o{ tracks : tracked_in
    tracks ||--o{ observation_tracks : contains
    observations ||--o{ observation_tracks : belongs_to
    objects ||--o{ claims : claimed_by
    objects ||--o{ moves : moves
    objects ||--o{ user_logs : logs
    objects ||--o{ lifecycle_events : lifecycle

    objects {
      text object_uid PK
      text display_name
      text confirmed_category
      text status
      text created_at
    }
    observations {
      text observation_uid PK
      text capture_id FK
      text object_uid FK
      text category_raw
      text description
      real confidence
      json bbox
      text status
    }
    tracks {
      text track_uid PK
      text object_uid FK
      text started_at
      text ended_at
      text device_id
    }
    identity_candidates {
      text candidate_uid PK
      text object_uid
      text observation_uid
      real score
      real margin
      text status
    }
    claims {
      text claim_uid PK
      text observation_uid
      text object_uid
      text user_name
      text status
    }
```

关键变化：

1. **Object 与 Observation 分离**：Object 是稳定身份；Observation 是“某时某图看到某物”的事实。
2. **Track 是 Object 的连续观察会话**，不是 Object 本身；一个 Object 可以有多个 Track。
3. **Identity Candidate 是一等实体**：未知物品、灰区匹配、用户确认都通过它流转。
4. **Claim 是一等实体**：可查询、可撤销、可审计。
5. **Capture 只负责图像/时间/来源**，不直接参与身份判定。

---

## 6. 数据库、历史数据与技术债

### 6.1 当前数据库快照

`D:\Findyy\data\findy.sqlite`，`user_version=7`，WAL 模式，约 66 MB。审计快照（只读）：

| 表 | 行数 | 说明 |
|---|---:|---|
| `captures` | 30,041 | 30,031 esp32 + 10 replay |
| `detections` | 1,855 | 真正的“物品观察” |
| `tracks` | 388 | 381 active / 5 archived / 2 merged |
| `pending_links` | 506 | 350 pending / 23 confirmed / 133 rejected |
| `link_candidates` | 1,492 | 灰区候选 |
| `track_views` | 1,004 | 357 个 track 有视图；31 个 track 无视图 |
| `track_events` | 330 | 系统事件 |
| `vlm_observations` | 4,036 | 3,950 ok / 86 error |
| `processing_jobs` | 3,200 | 129 done / 1,965 failed / 1,135 skipped |
| `observation_opportunities` | 24,211 | 大部分来自旧 2s 数据的回填 |
| `position_samples` | 1,439 | 1,310 条 `roi_path IS NULL` |
| `memory_events` | 1 | 仅 1 条移动事件 |
| `user_logs` | 0 | 用户尚未创建日志 |
| `object_classes` | 127 | 23 YAML + 104 动态开放类 |
| `history_batches` | 2 | 历史实验室 |
| `history_batch_items` | 6 | 历史实验室 |
| `acceptance_runs` | 0 | 当前无验收运行 |
| `cloud_outbox` | 0 | 云端元数据同步关闭 |

来源分布：`captures.source_kind` = esp32 30,031 / replay 10；没有 upload/android 进入正式库（当前）。

**注意：** 数据库是活动库，服务仍在写。上述数字是 2026-11-23 10:42 左右的快照；本报告不把数字当永久基线。

### 6.2 数据文件与 JSON 资产

| 位置 | 内容 | 当前作用 | 权威性 |
|---|---|---|---|
| `data/images/` | 9,176 个打码处理图，约 1.07 GB | 正式展示图 | 派生（从 originals 生成） |
| `data/originals/` | 5,934 个未打码原图，约 536 MB | 审计/回看；默认保留 | 原始证据，但隐私风险 |
| `data/crops/` | 1,872 个裁剪图，约 26.5 MB | 物品展示/特征 | 派生 |
| `data/memory_fifo/` | 129 个 ROI，约 1 MB | 位置学习 FIFO | 派生，可清理 |
| `data/long_observe/2s/` | 48,397 文件，约 2.04 GB | 旧 2 秒连续观察图片 + sidecar；24,081 已导入 captures | 历史数据资产 |
| `data/unknown_photos/` | 0 文件 | `unknowns.PHOTO_DIR` 旧目录 | 空 |
| `data/object_covers/` | 0 文件 | 用户建档封面 | 空 |
| `data/unknown_items.json` | 10 条旧待认命名/日志 | `unknowns.scan()` 才读；当前 API 不读 | **旧数据源** |
| `data/vlm_providers.json` | 当前 Provider（含明文 key） | 主应用实际读取 | 当前权威（但敏感） |
| `data/vision_runtime.json` | auto_vlm 等运行开关 | 主应用实际读取 | 当前权威 |
| `config/vlm.yaml` | Provider 示例（环境变量 key） | 只被 `findy.vlm.config`/benchmark 使用 | 半遗留 |
| `data/demo.sqlite` | 演示库 | 演示/历史 | 非正式 |
| `data/backups/*.sqlite` | 5 份历史备份 | 手动恢复 | 历史基线 |
| `cloud/data/cloud.sqlite`（若存在） | 云端元数据/对象档案 | `cloud/` 自建服务；默认未连接 | 独立系统 |

### 6.3 重复数据/遗留数据判定

| 对象 | 是否存在多份 | 证据 | 建议 |
|---|---|---|---|
| Object 身份 | 是，`tracks` + 未来 `cloud.object_profiles` 概念重叠 | `cloud/server/db.py:47-77` 有 `object_profiles`；本地 `tracks` 是另一套 | 不要把云端 profile 当本地 Object ID；定义同步边界 |
| 待确认物品 | 是，`pending_links` + `data/unknown_items.json` | `/api/unknown` 只读前者；后者是旧系统 | 旧 JSON 标记为 legacy，不清理 |
| VLM 配置 | 是，`data/vlm_providers.json` + `config/vlm.yaml` | 主应用只读前者；后者是环境变量/基准配置 | 统一为一套；迁移时不要丢 key |
| Provider 凭据 | 是，明文 JSON + 环境变量方式 | `vlm_ui` 写明文 key；`vlm.config` 用 env | 安全债，重构时改 secret store |
| 观察 | 是，`detections`（业务）+ `vlm_observations`（模型）+ `observation_opportunities`（帧） | 三表都叫 observation | 重命名/分层 |
| 首见证据 | `tracks.first_*` + 最早 detection | 有冗余但可控 | 保留；加约束 |
| 移动事件 | `memory_events` + `tracks.last_confirmed_move_*` 摘要 | 有冗余但设计合理 | 保留；以事件为权威，摘要为缓存 |
| 图片 | originals / images / enhanced / crops / memory_fifo / long_observe | 6 套文件 | 明确生命周期与权威图 |

### 6.4 孤立/异常记录检查

只读查询结果：

- `detections` 中 `track_id` 指向不存在 track：**0**。
- `detections.track_id IS NULL`：**350**。
- `pending_links` 指向不存在 detection：**0**。
- `pending_links.status='pending'` 但 detection 已有 `track_id`：**0**（当前快照）。
- `tracks` 无 detections：**7**（可能是用户创建/拆分/历史残留；需逐条确认，不能直接删除）。
- `tracks` 无 track_views：**31**（可能是新建/未采集到视图；不是必然错误）。
- `detections.embedding` 为空：**0**（当前 DINO 可用）。
- `track_views` 指向不存在 track：**0**。
- `foreign_key_check`：**0 行**（当前无违反）。
- `tracks.object_uid` NULL/空：**0**；distinct = 388。
- `vlm_observations` 与 detections 没有一对一约束；失败帧有 VLM 记录但无 detections：**1,965 个 capture**（当前快照）。

**结论：** 当前数据库没有明显的“悬空外键”，但有大量**业务上的孤立/半成品**：失败帧、未归属观测、单次 Object、无视图 Object、重复 Object。不能因为 FK 干净就认为数据一致。

### 6.5 约束与索引缺口

- `tracks.first_capture_id`、`first_detection_id`、`first_region_id`、`last_seen_evidence_id` 等是后加列，**没有外键**（`schema.sql` 中直接定义或 `_ensure_column` 添加）。
- `detections` 没有 `UNIQUE(capture_id, class_id, bbox_norm)`；同一帧同一目标可能重复写入。
- `vlm_observations` 没有 `UNIQUE(capture_id, provider, model_id, attempt/created_at)`；重试会产生多条记录。
- `pending_links.status`、`tracks.status`、`tracks.lifecycle_status` 没有 CHECK 约束，允许写入任意字符串。
- `user_logs.related_event_id` 有 FK；`position_samples.object_id` 有 FK；但 `track_events` 的 `from_track_id/to_track_id` 没有 FK。
- `captures.device_seq` 的 `UNIQUE(camera_id, device_seq)` 对 NULL 不生效；upload 无 device_seq 时没有幂等键。
- `tracks.object_uid` 的唯一索引由 `_backfill_v6()` 创建；从 schema 单独建库时要确保初始化路径执行，否则可能缺 unique（当前库存在）。
- `tracks.id` 是自增整数，删除/恢复不会重用；但 merge 后 source 归档，外部 UID 解析缺失（见 4.2）。

---

## 7. 前端数据链路

### 7.1 页面 → API → Service → Repository → 数据源

| 页面 | 主要组件/函数 | API | 后端路由/服务 | Repository/SQL | 真实数据源 |
|---|---|---|---|---|---|
| 首页 `/` | `loadStatus`, `loadTodaySummary`, `loadLongTermMemory` | `/api/status`, `/api/summary/today`, `/api/memory/events/long-term?limit=5` | `api.status`, `summary_today`, `MemoryEventTracker.long_term_events` | `db.stats`, `db.summary_received_between`, `memory_events` | `captures/detections/tracks/memory_events` |
| 最近观察 `/observe` | `loadLatestCapture`, `loadObserveItems` | `/api/captures?limit=1`, `/api/captures/{id}`, `/api/observe/items?limit=100&move_limit=3` | `captures`, `capture_detail`, `observe_items` → `LifecycleManager.grouped_objects` | `db` + lifecycle SQL | 最新 **capture** + 按 Object 聚合的 `tracks/detections/memory_events` |
| 我的物品 `/items` | `loadObjects`, `openItemDetail`, `runItemsSearch` | `/api/objects`, `/api/tracks/{id}`, `/api/query`, `PATCH /api/objects/{id}`, `/api/objects/{id}/logs` | `objects`, `track_detail`, `answer_query`, `update_object`, `UserLogStore` | `tracks`, `detections`, `query_log`, `user_logs` | 正式 `tracks` |
| 待认物品 `/unknown` | `load`, `save` | `/api/unknown`, `/api/identity/claim`, `/api/unknown/{id}/photo`, `/api/identity/claims/{id}/undo` | `IdentityService.pending_items/claim/undo` | `pending_links`, `detections`, `tracks`, `track_events` | **只读 `pending_links`**，不是未知 Object |
| 物品日志 `/logs` | 页面内联 JS | `/api/logs/stream?limit=200`, `/api/logs/{id}` DELETE | `logs_stream`, `user_logs` | `user_logs`, `track_events`, `lifecycle_events` | 用户日志 + 系统事件（分源） |
| 设置 `/settings` | `loadStorageSettings`, `loadObserveSettings`, `initSettings` | `/api/memory/storage`, `/api/service/status`, `/api/observe/pause`, `/api/backup`, `/api/vision/settings` | `position_memory`, `continuous`, `backups` | `memory_storage_config`, `capture_tasks`, `vision_runtime.json` | 混合：DB + 运行配置 + 文件 |
| 工作台 `/workbench` | `workbench.js` | `/api/status`, `/api/capture`, `/api/objects`, `/api/tracks/{id}`, `/api/query`, `/api/acceptance` | `AutoCaptureService`（旧链路）、`FindyPipeline`、acceptance | `captures/detections/tracks` + acceptance | **旧 OWLv2 链路** |
| 历史实验室 `/lab` | 内联 JS | `/api/history/stats`, `/api/history/batches`, `/api/history/items/{id}/image` | `HistoryLab` | `history_batches/items` | 隔离批次，不写主 captures/tracks |
| VLM 配置 `/vlm-config` | 内联 JS | `/api/vlm/providers`, `/api/vlm/providers/{name}` | `vlm_ui` | `data/vlm_providers.json` | JSON |
| 手机端 `/mobile` | 内联 JS | `POST /api/observe` | `FindyPipeline.observe` | `captures/detections/tracks` | 旧链路；upload 不经过 PrivacyProcessor |

### 7.2 页面一致性问题

1. **首页“已认识物品”** 用 `stats.active_tracks`，包含 377 个未确认的自动 Object；用户会以为都是“已认识”。
2. **最近观察顶部** 是最新 `capture`（可能是 `processing_status=skipped`、`detections_count=0`），下方“物品移动记录”却来自更早的 detections；页面已有说明，但视觉上容易被理解为“这一帧没有物品”。
3. **我的物品** 显示所有 active tracks（包括 `user_confirmed=0`），没有“未确认”过滤/标识；只有待认页显示 `pending_links`，两者不是同一身份体系。
4. **待认物品** 的 `item.name` 是“最佳候选 Track 的 label 或类别名”，不是用户命名；用户确认后可新建 Object，但已有相似 Object 的候选列表只来自 `link_candidates`，不包含“所有可能的历史 Object”检索。
5. **物品详情** 的“身份变更记录”来自 `track_events`；最终 track 387/388 没有 claim 事件，详情会显示“还没有身份变更记录”，与用户刚做过认领矛盾。
6. **移动记录** 使用 `memory_events`，不是 Observation 时间线；当前只有 1 条 move event，所以 388 个 Object 中绝大多数显示“从未移动”，即使它们在不同帧/位置出现。
7. **日志页** 用户日志 0 条是真实空数据，不是前端丢失；系统事件 330 条来自 `track_events` + `lifecycle_events`。
8. **工作台** 使用旧 `/api/capture`（OWLv2），与主界面 `/api/capture/vlm`（VLM）不是同一识别链路；同一张图在两边可能得到不同结果。
9. **设置页** “自动 VLM” 的开启确认只在浏览器 `confirm()`；后端无条件接受，没有同意记录/审计。
10. **首页/观察页 footer** 写“图像与查询不上传”，但自动 VLM 已开启，实际每帧变化图上传第三方；这是最严重的用户可见不一致。

### 7.3 前端“假状态”检查

未发现前端硬编码“成功/PASS”或伪造检测结果。工作台验收结论由后端 `evaluate_run` 计算；当前没有 acceptance run，所以显示 `NOT VERIFIED` 类状态。主要问题不是“假状态”，而是**状态语义混淆**：

- `service.running` 在 `state=ERROR` 时仍为 true（`TaskState.to_dict` 把 ERROR 计入 running），前端可能显示“运行中”而实际设备离线；
- `device_online` 只在 probe/连接时更新，设备后来离线不一定立即反映；
- `last_success_at_utc` 是最近一次采集成功，不等于识别成功。

这些应在下一阶段统一为明确的 `capture_state` / `vision_state` / `identity_state`，而不是一个 `running` 布尔。

---

## 8. 重复实现与技术债清单

### 8.1 实际模块依赖图

```mermaid
flowchart TD
    API[findy/api.py<br/>路由/编排] --> CONT[findy/continuous.py]
    API --> PIPE[findy/pipeline.py]
    API --> IDENT[findy/identity.py]
    API --> VCAP[findy/vlm_capture.py]
    API --> LAB[findy/history_lab.py]
    API --> LIFE[findy/lifecycle.py]
    API --> MEM[findy/memory_events.py]
    API --> POS[findy/position_memory.py]

    CONT --> PIPE
    CONT --> PRIV[findy/privacy.py]
    CONT --> SR[findy/superres.py]
    CONT --> VCAP
    CONT --> VIDENT[findy/vlm_identity.py]

    VIDENT --> PIPE
    VIDENT --> MATCH[findy/matcher.py]
    VIDENT --> DB[findy/db.py]
    IDENT --> PIPE
    IDENT --> MATCH
    IDENT --> DB
    PIPE --> DET[findy/detector.py]
    PIPE --> EMB[findy/embedder.py]
    PIPE --> MATCH
    PIPE --> MEM
    PIPE --> POS
    PIPE --> DB
    LAB --> PRIV
    LAB --> SR
    LAB --> VCAP
    VCAP --> VUI[findy/vlm_ui.py]
    VCAP --> VPROV[findy/vlm/providers.py]

    PIPE -. 旧链路 .-> DB
    CONT -. 新链路 .-> DB
```

**读法：**

- `api.py` 是巨型编排器，同时依赖新旧两条链路；
- `continuous.py` 依赖 `pipeline.py`（为了 `FindyPipeline` 的 DB/camera/regions/`_remember_view`），导致新链路无法独立于旧模型层；
- `vlm_identity.py` 依赖 `pipeline.py` 与 `matcher.py`，又把身份写回 `db`；
- `identity.py` 同样依赖 `pipeline.py`；
- 没有 Repository 边界，所有模块可直连 `db.py`。

### 8.2 重复实现清单

> 标注：**A** = 当前正式链路使用；**B** = 开发/测试；**C** = 历史遗留、可能已失效；**D** = 无法确认，需进一步验证。

| 编号 | 重复实现/债务 | 位置 | 调用证据 | 标注 | 处理建议 |
|---|---|---|---|---|---|
| D1 | 两套识别主链：VLM vs OWLv2 | `continuous.py` / `pipeline.py` | `/api/capture/vlm` vs `/api/capture`、`/api/observe` | A（两套都在用） | 只保留一条 Capture→Vision 入口；旧链路加显式开关 |
| D2 | 两套隐私处理 | `ObservationStore.capture` + `PrivacyProcessor`；`FindyPipeline.observe` 静态 mask | `/api/observe` 绕过 Privacy | A | 所有入口统一 Capture & Privacy Engine |
| D3 | 两套 Prompt | `CLOUD_CAPTURE_PROMPT` / `VLM_PROMPT` | `vlm_capture` / `vlm_ui.test_provider` | A/B | 单一 Prompt 注册表 + hash 存库 |
| D4 | 两套身份匹配 | `FindyPipeline` (class groups) / `VlmIdentityIngestor` (all tracks) / `IdentityService.backfill` | 三条路径 | A | 统一 Object Identity Engine |
| D5 | 多套 Observation 创建 | `pipeline.observe`, `vlm_identity.ingest_vlm`, `db.add_detection` 调用点分散 | `api.py`/`continuous.py` | A | 单一 `ObservationWriter` |
| D6 | 多套 DB 写入 | `db.py`, `identity.py`, `api.py`, `continuous.py`, `position_memory.py`, `memory_events.py`, `user_logs.py` 直接 SQL | 多处 | A | Repository/Unit of Work；至少统一事务边界 |
| D7 | 旧 JSON 待认 | `findy/unknowns.py` + `data/unknown_items.json` | 只有 `PHOTO_DIR` 被用；`scan/update` 无路由调用 | C | 不删除；标记 legacy，迁移后再移除 |
| D8 | 旧 JSON/环境变量 VLM 配置 | `config/vlm.yaml` + `findy/vlm/config.py` | benchmark/tools 可能用 | B | 与 `data/vlm_providers.json` 合并；密钥迁移到 secret store |
| D9 | 旧 API | `/api/capture`, `/api/observe`, `/api/record/*`, `/api/queries`, `/search`, `/timeline`, `/experiments` | 工作台/旧书签/脚本 | A/C | 保留兼容层但标记 deprecated；禁止新页面使用 |
| D10 | 旧前端函数 | `loadDuplicateCandidates`, `initObjectCreate`, `loadLongObserve`, `loadSearchBase` | 当前 HTML 无对应表单/页面；仅旧页面可能 | C | 先核实调用，再删；本轮不删 |
| D11 | 两套 VLM 测试/生产 Prompt | `vlm_ui.test_provider` vs `analyze_bytes` | `/api/vlm/providers/{name}/test` | A | 测试必须使用生产 Prompt + 生产 Schema |
| D12 | 两套 provider 配置/凭据 | `vlm_ui` JSON 明文 vs `vlm.config` env | 主应用 vs benchmark | A/B | 统一到 secret store；UI 不回显 key |
| D13 | 旧 `record` 帧分析 | `FrameRecorder` + `/api/record/analyze-latest` | 工作台/旧 UI | A/C | 与 Capture 入口合并或标记 legacy |
| D14 | 两套验收/工作台数据 | `acceptance.py` + `/api/acceptance` vs 主 UI | workbench | A | 保留；但验收必须验证新链路 |
| D15 | 旧 `data/demo.sqlite` / `findy-acceptance-run-*.json` | 根目录/data | 无当前调用 | C | 不清理；归档 |
| D16 | `config/findy.yaml` 与运行 `friday_live.yaml` 双份 | config/.tmp_store | 实际运行后者 | A/B | 运行时配置改为单一来源；示例文件不参与运行 |
| D17 | 旧 `data/long_observe/2s` 导入 | 24,081 captures `recorded` | 来自旧采集 | C | 标记为历史资产，不参与身份 |
| D18 | `cloud/` 自建对象档案 vs 本地 `tracks` | `cloud/server/db.py` | 默认关闭 | C/D | 明确云端 profile 与本地 Object 的同步/映射 |

**注意：** 上表 C 类不能仅凭文件名判定“可删除”。本轮没有删除任何模块，也没有验证所有外部脚本调用；删除必须等第二阶段调用图确认。

---

## 9. 问题清单（按严重程度）

### P0 — 影响核心数据正确性或身份关系

#### P0-01 Object / Track / Observation 概念混用

- **现象：** `tracks` 同时是 Object 和 Track；没有独立 objects/observations/tracks；所有业务表用 `object_id` 指向 `tracks.id`。
- **根因：** 早期 MVP 用“轨迹”模型承载身份，后续身份需求叠加但没有拆表。
- **文件/函数：** `findy/schema.sql:91-129`（tracks）、`:133-152`（detections）；`findy/identity.py:3-7`；`findy/db.py:1285-1322`。
- **影响：** 无法表达一个 Object 多段 Track；无法保留未归属 Observation；无法正确合并/拆分；所有下游（position/memory/logs）继承错误 ID 语义。
- **证据：** 381 active Object 只有 1,855 observations；233 个 Object 只有 1 条 observation；`tracks` 无 tracking 字段/会话语义。
- **建议：** 新建 `objects`、`observations`、`tracks`（会话）、`observation_tracks`；`tracks.id` 不再对外当 Object ID；保留迁移映射。

#### P0-02 未知物品被自动升级为正式 Object，待确认页不是未知物品池

- **现象：** `VlmIdentityIngestor` 对 `status=new` 立即 `create_track`；`/unknown` 只读 `pending_links`（匹配灰区）。
- **根因：** 把“新物品”与“匹配不确定”混为一谈；没有“未知候选”实体。
- **文件/函数：** `findy/vlm_identity.py:274-349`；`findy/identity.py:81-114`；`findy/api.py:895-908`。
- **影响：** 377/381 active Object 未经用户确认；真正未知物品不会进入待确认；“已认识物品”数量失真。
- **证据：** `user_confirmed=0` 377 个；`pending_links` 350 个全部是“与已有 Track 的灰区”，不是无候选 Object。
- **建议：** 将 `unresolved_observation` / `identity_candidate` 作为一等实体；未知项先进入待确认，不建 Object；只有用户确认或高置信度策略才建 Object。

#### P0-03 用户确认后无法回溯已归属其他 Track 的历史

- **现象：** `backfill` 只扫描 `track_id IS NULL`；已属于别的 Track 的历史 observation 不会被重新评估。
- **根因：** 没有“身份关系可重绑”的中间层；detections 直接挂 tracks。
- **文件/函数：** `findy/db.py:256-269`；`findy/identity.py:361-459`；`findy/identity.py:244-329`。
- **影响：** 用户确认 ESP32 盒子后，之前被识别为“普通盒子/米色盒子/电子设备外壳”的多条历史观察无法归到同一 Object；闭环不成立。
- **证据：** 当前 final track 387/388 各只有 1 条 observation；track 388 与未归属键盘 detections 相似度 0.99，但因 margin 未回填；代码只遍历未归属。
- **建议：** 新增 `identity_candidates` + `observation_object_links` 的可重绑关系；backfill 应评估**所有历史 observations**（含已归属），产生 candidate/merge/split 提案，不直接覆盖；保留审计与撤销。

#### P0-04 重复身份/过度建档，且视觉相似度不足以单独作为身份真相

- **现象：** 381 active Object / 1,855 detections；233 个单次建档；280 对原型相似度 ≥0.9；最高 1.0；跨类别也有 1.0。
- **根因：** 新物品直接建档；候选池 all active；固定阈值/margin；DINO 对小目标/纯色物体区分不足；没有人工锚点约束。
- **文件/函数：** `findy/vlm_identity.py:135-280`；`findy/matcher.py`；`findy/db.py:1639-1686`。
- **影响：** “同一个物品多个 Object”“不同物品被错误关联”同时存在；移动线/最近位置不可信。
- **证据：** 同标签 20 个“笔”、20 个“白色线缆束”、18 个“白色纸堆”；`duplicate_track_suspects` 当前列出多对 0.93+；`1.0` 相似度说明向量退化/裁剪高度相似。
- **建议：** 把“数据库关联”与“视觉重识别”分层：候选检索/打分只产生候选；Object 绑定必须经过用户确认或高置信度 + 多帧一致性；建立难负样本和按类别阈值校准；同帧/同位置/跨设备约束。

#### P0-05 多入口产生不同语义与不同隐私边界的结果

- **现象：** `/api/capture/vlm`（VLM+隐私）、`/api/capture`（OWLv2+静态 mask）、`/api/observe`（OWLv2，无 Privacy）、replay、`/api/captures/{id}/cloud-analyze`（VLM，不 ingest）并存。
- **根因：** 功能迭代按入口追加，没有统一 Capture/Vision 接口。
- **文件/函数：** `findy/api.py:707-891`、`:696-705`、`findy/pipeline.py:193-705`、`findy/__main__.py:64-111`。
- **影响：** 同一张图在不同页面产生不同 tracks/detections；upload/android 绕过隐私；旧链路结果污染身份库；审计不可复现。
- **证据：** `/api/observe` 直接 `pipeline.observe`；`PrivacyProcessor` 只在 `ObservationStore.capture`；`analyze_capture` 不 ingest。
- **建议：** 所有入口只调用一个 `capture_and_enqueue()`；识别只由 ProcessingWorker 执行；旧 API 保留兼容但改为写同一队列/同一 schema。

#### P0-06 云端上传事实与“图像不上传”声明冲突

- **现象：** 自动 VLM 已开启；VLM 请求把整张增强图 base64 发到 `https://api.deepseek.com`；首页/观察页 footer 和 README 仍写“图像与查询不上传/全部本地”。
- **根因：** 产品从全本地 MVP 切换到云端视觉，但隐私文案/README/设置页没有同步。
- **文件：** `web/index.html:113`、`web/observe.html:120`、`README.md:180`、`findy/vlm_capture.py:103-105`、`findy/vlm/providers.py:563-586`、`data/vision_runtime.json`。
- **影响：** 用户知情同意失真；这是产品/合规级问题，不只是文案。
- **证据：** `vlm_observations` 3,950 ok；`auto_vlm_enabled=true`；Provider endpoint 明示。
- **建议：** 立即（下一阶段，不在本次修改）统一文案；增加显式云端上传同意/审计；区分“本地处理”“元数据云同步”“图像云视觉”三种数据流；提供关闭/仅本地模式。

### P1 — 影响核心识别和物品记忆功能

#### P1-01 模型没有返回置信度，后端用 uncertainty 伪造 `conf`

- **文件：** `findy/vlm_capture.py:141`；`findy/vlm_identity.py:34,170-171`。
- **影响：** 所有 `detections.conf`/UI 百分比不是模型置信度；无法按置信度过滤/排序；“确定性”不可审计。
- **建议：** 在 Prompt/JSON Schema 增加 `confidence`（0–1）并校验；或明确区分 `model_confidence` 与 `pipeline_confidence` 两个字段，不要混用。

#### P1-02 类别被 `match_alias` 子串折叠，开放词表落库后仍是封闭类别

- **文件：** `findy/classes.py:46-60`；`findy/vlm_identity.py:123-133`。
- **影响：** “白色87键机械键盘”→键盘、“黑色鼠标垫”→鼠标、“米色头戴耳机”→耳机；具体名称丢失，跨类别候选池把不同物品放在一起。
- **证据：** 104 个动态开放类；类别列表含“手部局部”“手腕及手链”“黑色遮挡块”等非物品。
- **建议：** 将 `category_raw`、`normalized_category`、`user_category` 分开；归一只做候选提示，不覆盖模型原始类别。

#### P1-03 Prompt 没有 background 字段，桌面背景步骤不可验证

- **文件：** `findy/vlm_capture.py:25-41`。
- **影响：** 设计要求的“先识别桌面背景，再以背景为参照”无法从输出证明；无法做回放/审计；模型可能直接按 COCO 类别扫描。
- **建议：** 输出 `background: {color, material, description, bbox?}`；或单独的 background call + 背景差分；至少保存 background 证据。

#### P1-04 解析器静默丢弃非法 bbox/超限目标

- **文件：** `findy/vlm_capture.py:120-146`。
- **影响：** 模型返回 50 个目标时只保留 40；非法 bbox 直接 `continue`，没有错误统计；无法评估召回损失。
- **建议：** 记录 `raw_detections_count`、`dropped_count`、`drop_reasons`；将原始 payload 全量存 `vlm_observations`（或对象存储）。

#### P1-05 新链路 DINO 逐 crop 推理，处理耗时超过采集间隔

- **文件：** `findy/vlm_identity.py:73-84,185-215`；`findy/continuous.py:403-462`。
- **影响：** 100 个完成任务的 identity 中位 2.25 秒（15 个 crop 逐一 embed）；总耗时中位 8.6 秒 > 5 秒采集，队列堆积/`queue_full` 2,730。
- **建议：** batch embed 所有 crops；或先匹配文本/颜色，只有候选足够近才做 DINO；限制并发/队列背压。

#### P1-06 场景变化跳帧与 VLM 最小间隔导致大量“未识别”帧

- **文件：** `findy/continuous.py:371-402`。
- **影响：** 1,135 帧 `no_scene_change`；这些帧仍是“观察机会”，但没有 detections；物品记忆可能停在旧帧。
- **建议：** 区分“未调用模型”和“未观察到物品”；将 skipped 帧作为负证据/背景机会，不当作物品消失；在 UI 明确“未识别”语义。

#### P1-07 `record_opportunity` 只看 source_kind，不检查时间可信

- **文件：** `findy/continuous.py:445-453`。
- **影响：** 无 `captured_at_utc` 的帧可能被标为有效机会（如果 source_kind 合法），影响 lifecycle 失效判定。
- **建议：** 与旧 pipeline 一致：`valid = privacy.passed & time_synced & source in valid_sources & model_success`。

#### P1-08 `analyze_capture` / HistoryLab 超分后不复验隐私

- **文件：** `findy/vlm_capture.py:194-225`；`findy/history_lab.py:288-313`。
- **影响：** 超分可能引入/放大未遮区域；旧 cloud-analyze 和 lab 的上传链路不满足“增强图再次过隐私门”的规则（新链路满足）。
- **建议：** 所有送 VLM 的字节统一经过 `verify_enhanced`；失败关闭。

#### P1-09 位置学习样本在 VLM 路径没有 ROI / 特征

- **文件：** `findy/vlm_identity.py:408-419`（`roi_image=None, feature_bytes=0`）；`findy/position_memory.py:120-173`。
- **影响：** 1,310/1,439 条 position_samples `roi_path IS NULL`；位置学习/FIFO/习惯统计缺少真实 ROI 证据。
- **建议：** 传 `_crop_bytes(crop)`；feature_bytes 记录实际 embedding；或者明确 position sample 只存元数据并改表结构。

#### P1-10 历史回溯容量/范围有限

- **文件：** `findy/identity.py:361-459`：`limit=500`、`max_links=100`、`unassigned_detections` 只取未归属。
- **影响：** 24k 历史资产、多次出现物品无法全量回溯；分批/分页/断点无定义。
- **建议：** 以 `observation_id` 游标分页；支持全量/时间窗；先候选后确认；保存 backtrack job 状态。

#### P1-11 Merge/split 不迁移全部关系

- **文件：** `findy/db.py:434-515`（split）、`:1515-1637`（merge）。
- **影响：**
  - split 不迁移 `user_logs`、`pending_links`、`link_candidates`、`lifecycle_events`、`ai_habit_inferences`；
  - merge 不更新 `pending_links.best_track_id/resolved_track_id`；
  - 合并后 source 的 `object_uid` 无别名；
  - 拆分后旧 track 的 pending/logs 可能挂在错误对象。
- **建议：** 把身份关系迁移写成显式 map + 事务；所有引用表统一处理；保留 UID alias。

#### P1-12 认领不是一等实体，事件可缺失

- **文件：** `findy/identity.py:284-329`；`findy/api.py:936-976`。
- **影响：** 当前 track 387/388 有 `user_confirmed=1`、`link_method=claim_new`，但无 `identity_claim` 事件；无法可靠审计/撤销。撤销只依赖 `track_events.detail_json`。
- **建议：** `claims` 表（claim_uid, observation_uid, object_uid, user_name, created_at, status）；事件表只做 audit trail。

#### P1-13 VLM 重试造成重复模型调用和成本/记录膨胀

- **文件：** `findy/continuous.py:403-434`；`findy/processing` worker retry。
- **影响：** 同一 capture 通常 2 次 VLM 调用；`vlm_observations` 4,036 条中只有约 104 个新链路 capture 成功进入业务表，1,965 个失败 capture 的重试贡献了绝大多数调用；网络错误/DB 错误都会重试。
- **建议：** 以 capture_id 为幂等键；同一 capture 只允许一次成功 VLM 结果；区分可重试错误（网络/429/5xx）与不可重试（DB/ingest）错误。

#### P1-14 `sqlite3.OperationalError: unable to open database file` 未定位

- **文件/日志：** `.tmp_store/server_final2.err`；`findy/db.py:44-55`。
- **影响：** 1,920 个处理任务在 `VlmIdentityIngestor._candidate_tracks` → `db.list_tracks` 处失败；根因未验证（连接数、文件句柄、路径/权限、并发 WAL 都可能）。
- **证据：** 同一 capture 的 VLM 成功，随后 ingest 失败；错误栈明确指向 `Database.connect`。
- **建议：** 单连接/连接池 + busy_timeout + 文件句柄监控；在隔离库复现；不要用重试掩盖。

### P2 — 稳定性、可维护性、扩展性

#### P2-01 运行时配置与仓库配置双源

- `config/findy.yaml` vs `.tmp_store/friday_live.yaml`；实际运行用后者，且缺少 privacy/superres/vision 显式段，靠默认值。
- 影响：改仓库配置可能不生效；环境不可复现。
- 建议：单一 `findy.local.yaml`（gitignored）+ 显式 schema 校验；启动时打印 effective config 的 hash。

#### P2-02 两套 VLM 配置/凭据

- `data/vlm_providers.json` 明文 key + `config/vlm.yaml` env key。
- 影响：配置漂移、密钥泄露面、测试与生产不一致。
- 建议：统一 secret store；UI 只写引用；启动校验。

#### P2-03 没有模型/Prompt 版本审计

- `vlm_observations` 无 prompt hash、response model、request id。
- 影响：无法复现“为什么这次识别成这样”。
- 建议：增加 `prompt_version/prompt_sha/model_version/request_id`。

#### P2-04 `vlm_observations` 与 detections 无事务一致性

- VLM 成功写 `vlm_observations`，ingest 失败写 failed capture；两者可分离。
- 影响：有模型结果但无业务观察，或反之；重试产生重复。
- 建议：一个 Unit of Work；失败回滚/标记 `vlm_only`；不要把“模型调用成功”等同“识别入库成功”。

#### P2-05 `captures.status` 与 `processing_status` 语义重叠

- `status` 可为 `ok/low_quality/captured/recorded/detect_failed`；`processing_status` 又有 `captured/queued/processing/done/failed/skipped`。
- 影响：前端/验收统计口径混乱（`recorded` 24,081）。
- 建议：拆成 `capture_status` 与 `vision_status`，或只保留一个状态机。

#### P2-06 `service.running` 与 `state=ERROR` 矛盾

- `TaskState.to_dict` 把 ERROR 计入 running；前端/状态页显示“运行中”。
- 影响：用户误判系统健康。
- 建议：`running` 只表示线程存活；新增 `health_state`/`last_error` 明确。

#### P2-07 缺少设备/相机维度

- `tracks` 没有 `camera_id`；跨设备候选全局。
- 影响：多摄像头/多设备场景可能错误合并；无法实现“不同摄像头同一物品进入同一候选体系”的可控策略。
- 建议：Observation 带 camera_id；Object 有跨设备 identity policy；候选检索按设备/区域约束。

#### P2-08 没有对象档案的“证据完整性”保护

- `merge/split/undo` 直接改关系；没有不可变事件账本。
- 影响：历史关系可被覆盖，审计困难。
- 建议：append-only `identity_events` + 当前状态投影；所有变更可重放。

#### P2-09 前端页面读取不同数据源

- 首页 `stats.active_tracks`；待认 `pending_links`；最近观察 `capture + grouped_objects`；我的物品 `tracks`。
- 影响：同一物品在不同页面表现不一致。
- 建议：统一 BFF/read model，以 `object_uid` + `observation_uid` 输出同一口径。

#### P2-10 旧 API/旧页面仍可写正式库

- `/api/capture`、`/api/observe`、`/api/record/analyze-latest` 都会写正式 `captures/detections/tracks`。
- 影响：绕过新链路/隐私/身份契约。
- 建议：deprecation + feature flag；旧入口只写隔离库/明确标记 source=legacy。

#### P2-11 原始未打码图默认保留且无清理策略

- `privacy.store_original=true`；5,934 张 originals，约 536 MB；`data/backups` 不含原图（设置页说明）。
- 影响：隐私面扩大；磁盘增长。
- 建议：默认 false 或加密/短期保留；明确用户可控删除；不要把 originals 暴露给任何 API。

#### P2-12 上传的“物品照片”没有进入身份档案

- `/api/unknown/{id}/photo` 只把文件写到 `data/unknown_photos/p-*.jpg`；`identity.claim` 不使用该照片；`/api/objects` 建档照片是另一套。
- 影响：用户上传的照片被孤立；无法用于重识别。
- 建议：把 photo 作为 `object_cover`/`claim evidence` 入库并关联 claim。

#### P2-13 `GET /api/observe/items` 会触发 lifecycle 写操作

- `LifecycleManager.grouped_objects` 默认 `refresh_on_read=True`；GET 可能写 `tracks.lifecycle_status`/`lifecycle_events`。
- 影响：读接口有副作用；审计/缓存/只读客户端会改变状态。
- 建议：把 refresh 放到显式 job，GET 只读。

#### P2-14 数据库外键/唯一性覆盖不足

- 见 6.5；尤其 `vlm_observations` 无唯一键、`detections` 无同帧唯一约束、`tracks.first_*` 无 FK。
- 影响：重复/悬空数据无法从 schema 层面阻止。
- 建议：迁移时加约束；先清洗再添加，不要直接加失败。

### P3 — 一般技术债

- **P3-01** `findy/vlm/__init__.py` 文档说“物品局部图/不负责身份”，与主链路整图/身份 ingestion 不一致。
- **P3-02** `findy/vlm_capture.py` 顶部注释说“手动、非自动采集”，实际被自动 worker 调用。
- **P3-03** `findy/vlm_capture.py` 注释说“最多 20 个”，Prompt 说 50，parser 默认 40。
- **P3-04** `findy/vlm/providers.py` `VlmRequest` 注释说“ROI，不应整图”，实际整图。
- **P3-05** 旧 `unknowns.py` 整模块基本死代码，仅 `PHOTO_DIR` 被 API 使用。
- **P3-06** 旧前端函数 `loadDuplicateCandidates`/`initObjectCreate` 无对应 DOM；`loadLongObserve` 无页面调用；`/search` 已重定向到 `/items`。
- **P3-07** `README.md` 仍描述 92 测试、OWLv2/DINOv2 主链路、全本地；与当前 VLM/未提交代码不符。
- **P3-08** 根目录/`assets/`/`report.md` 等调研产物与代码混放；不影响运行但增加审计噪声。
- **P3-09** `data/demo.sqlite`、`findy-acceptance-run-*.json` 等历史资产无引用，保留即可，不建议本轮清理。
- **P3-10** `cloud/` 自建服务有独立 `object_profiles/observations`，但本地无 profile 同步；未来若接云会形成第二套身份。

---

## 10. 目标架构建议

> 目标不是“把现有代码重写一遍”，而是把四个边界定死，让所有入口/模型/页面围绕同一数据契约工作。

### A. Capture & Privacy Engine

**职责：**

- 从 ESP32 / Webcam / Replay / Upload 获取一帧；
- 统一 JPEG 校验、EXIF 方向、时间来源标记；
- 统一隐私策略：本地检测/遮黑，失败关闭；
- 统一质量评估、超分（可选）、增强图复验；
- 产出 `Capture` + `ProcessedImage`，入队识别；
- **不创建 Object、不做匹配、不写记忆**。

**输入：** 设备/文件/上传字节、CaptureMeta。
**输出：** `capture_uid`、原始图/处理图/增强图路径、privacy evidence、quality、enqueue job。
**DB 职责：** `captures`（帧）+ `capture_assets`（图路径/类型/hash）+ `processing_jobs`。

**硬规则：**

1. 所有识别入口必须经过同一个 `capture_and_enqueue()`；
2. 上传/Android 也必须走 PrivacyProcessor；
3. 送 VLM 的字节只来自 `processed/enhanced`，且增强后必须复验；
4. 原始图保留策略由用户显式配置，默认不保留或短期保留。

### B. Cloud Vision Engine

**职责：**

- 一张整图 + 背景参照 → 结构化 `VisionResult`；
- 开放类别、未知保留、bbox、视觉描述、置信度、背景字段；
- Prompt/Schema 版本化、Provider 适配、预算/重试/降级；
- **不写 Object 身份，不决定“这是不是同一件物品”**；
- 只写 `vision_observations`（原始模型观测），返回给 Identity Engine。

**输出 Schema（建议）：**

```json
{
  "background": {
    "description": "浅木色桌面",
    "color": "浅木色",
    "material": "木质",
    "confidence": 0.86
  },
  "detections": [
    {
      "local_id": "d1",
      "bbox": [0.1, 0.2, 0.3, 0.4],
      "category_raw": "白色87键机械键盘",
      "category_hint": "键盘",
      "name": "白色87键机械键盘",
      "description": "白色按键，右上角有指示灯",
      "attributes": {"颜色": "白色", "材质": "塑料", "位置": "桌面左侧", "状态": "平放"},
      "confidence": 0.78,
      "occluded": false,
      "truncated": false,
      "is_unknown": false
    }
  ],
  "uncertainty": "low|medium|high",
  "evidence_level": "direct_visual|weak_inference|unknown",
  "prompt_version": "desk_inventory_v2",
  "model_version": "..."
}
```

**硬规则：**

1. 不把 `category_hint` 当最终类别；保留 `category_raw`；
2. `confidence` 由模型给出，不允许后端伪造；
3. 背景字段必须可审计；
4. 原始响应全量保存（可压缩/对象存储），不只 2,000 字；
5. 失败/不合法时返回 `ok=false`，不生成默认检测。

### C. Object Identity Engine

**职责：**

- 把 `VisionResult.detections` 变成 `Observation`（未归属也算 Observation）；
- 维护 `objects`（稳定身份）与 `tracks`（观察会话）；
- 候选检索、评分、margin、同帧/跨设备约束；
- 用户 Claim / Merge / Split / Undo；
- 历史回溯（所有 Observation，不只 unassigned）；
- 写 `identity_candidates`、`claims`、`identity_events`；
- **不直接写 memory/lifecycle/logs**；通过事件驱动 Memory Engine。

**对象状态机：**

```text
UNRESOLVED_OBSERVATION
  -> CANDIDATE (object candidates)
  -> CLAIMED (user confirmed)
  -> LINKED (auto/high confidence)
  -> REJECTED (user says not same)
  -> SPLIT/MERGED (audited)
```

**硬规则：**

1. 新检测不自动变 Object；先建 Observation；
2. 无候选 => `UNRESOLVED`，进待确认；
3. 有候选但 margin 不足 => `CANDIDATE`，进待确认；
4. 只有 `CLAIMED`/`LINKED` 才写正式 Object 关系；
5. 历史回溯必须覆盖所有 Observation；已归属的可产生 `MOVE_LINK` / `SPLIT` 提案，不能静默覆盖；
6. 所有 merge/split/claim 可逆，保留事件；
7. 同帧排除、跨设备策略、同 Object 多 Track 都是一等规则。

### D. Memory & Observation Engine

**职责：**

- 读 `observations` + `objects` + `tracks` + `claims`；
- 计算 first/last seen、位置变化、移动事件、生命周期、习惯、用户日志关联；
- 写 `moves`、`lifecycle_events`、`user_logs`；
- 提供 read model 给前端；
- **不参与身份判定**；只消费已确认的 Object/Observation 关系。

**硬规则：**

1. 移动事件只从 Observation 事实计算；
2. 最近位置来自 Observation，不用 `received_at` 冒充；
3. 撤销身份关系不能删除原始 Observation/Capture；
4. 用户日志与系统事件分表/分源；
5. 所有“AI 推断”单独表，不写事实字段。

### 目标数据流

```mermaid
flowchart TD
    A[ESP32 / Webcam / Replay / Upload] --> B[Capture & Privacy Engine]
    B -->|capture_uid + processed/enhanced image| C[(capture store)]
    C --> D[Cloud Vision Engine]
    D -->|VisionResult: background + observations + confidence| E[Object Identity Engine]
    E -->|Observation create| F[(observations)]
    E -->|candidate / claim / link| G[(objects + identity_candidates + claims)]
    G --> H[Memory & Observation Engine]
    F --> H
    H -->|moves / lifecycle / logs / read models| I[Frontend: 首页/观察/物品/待认/日志]
    G --> I
    D -. 只写模型观测 .-> J[(vision_observations)]
```

与当前实现的关键差异：

- 新链路不再由 `api.py` 直接编排 VLM；
- Vision Engine 只返回 `VisionResult`，不接触 `tracks`；
- Identity Engine 先建 Observation，再决定 Object 关系；
- Memory Engine 只消费已确认关系；
- 前端只读 Read Model，不直接读 JSON。

### 模块边界（目标）

```mermaid
flowchart LR
    F[Firmware<br/>capture only] --> C[Capture & Privacy Engine]
    C -->|Capture + ProcessedImage| Q[(queue)]
    Q --> V[Cloud Vision Engine]
    V -->|VisionResult| I[Object Identity Engine]
    I -->|Observation + ObjectLink| O[(observations/objects)]
    I -->|Claim/Candidate| UI[待确认/物品详情]
    O --> M[Memory & Observation Engine]
    M --> R[Read Models]
    R --> WEB[首页/观察/物品/日志]
```

禁止的依赖：

- Vision Engine 不得 import `identity`、`db.tracks` 写接口；
- Capture Engine 不得 import `vlm_capture`；
- Memory Engine 不得修改 `tracks` 的 prototype/身份关系；
- 前端不得直接读 JSON 作为业务数据源。

---

## 11. 重构路线图（按依赖排序）

> 用户建议的 8 阶段需要小幅调整：先“契约/数据模型”，再“入口统一”；否则统一入口只是把两套混乱合并成一套更大的混乱。

### 第 0 阶段：冻结与基线（1–2 天）

- 冻结当前写库；创建只读快照/备份（已有 5 份备份）；
- 导出 381 Object / 350 pending / 1,855 detections 的审计清单；
- 建立 `ground truth` 小样本集：至少 3 个物品 × 3 次出现 × 2 个相似干扰物；
- 不删任何历史数据。

**退出标准：** 可重复的只读快照 + GT 数据 + 当前指标基线。

### 第 1 阶段：统一图像识别入口（先不改身份）

- 所有 Capture（ESP32/Webcam/Replay/Upload/Workbench）调用 `CaptureService.capture()`；
- 统一 Privacy/SR 链；
- 旧 `/api/observe`、`/api/capture` 改为写同一 `captures/processing_jobs`，不再直接 `pipeline.observe`；
- 保留旧响应字段做兼容。

**退出标准：** 同一张图从任一路径进入，得到的 Capture 记录、privacy/quality/superres 字段和 job 一致。

### 第 2 阶段：统一 Vision Result Schema

- 实现 `VisionResult` Pydantic model / JSON Schema；
- Prompt 输出 background/confidence/unknown；
- 保存 prompt_version/model_version/raw response；
- 解析器记录 drop 原因；
- Provider test 使用生产 Prompt。

**退出标准：** 所有 VLM 结果可反序列化为同一 schema；无 `confidence=None`；Prompt hash 可追溯。

### 第 3 阶段：统一 Observation 数据入口

- 新建 `observations`（或先给 detections 加 `observation_uid`/`status`/`raw_category`）；
- 所有 ingest 只走 `ObservationWriter.create_many()`；
- `detections` 改为 view/compat，或迁移；
- 每个 observation 必须有 capture/camera/time/bbox/confidence/status；
- VLM 成功与 observation 写入同一事务。

**退出标准：** 任意识别结果只有一个 Observation 入口；失败不会留下“有模型结果无 observation”的半状态；重复调用幂等。

### 第 4 阶段：重建 Object Identity Engine

- 新建 `objects`、`identity_candidates`、`claims`、`observation_object_links`；
- 迁移现有 `tracks`：按用户确认/单次观察/重复候选三组处理，不自动合并；
- 待确认 = 未解析 Observation + 候选，不再等于 pending_links；
- 建立候选检索、margin、同帧/设备约束；
- 保留旧 `tracks` 作为只读 legacy 映射，双写一段时间。

**退出标准：** 新 Observation 不再直接建 Object；待确认页能看到“无候选未知物”；所有 Object 有稳定 UID 和 claim/candidate 路径。

### 第 5 阶段：确认后历史回溯

- `ObjectIdentity.backfill(object_uid)` 覆盖所有 observations（含已归属）；
- 先产生 `identity_candidates`，用户确认后才 link；
- 支持多候选、margin、co-occurrence、跨设备；
- 分页/断点/审计；
- 对当前 387/388 场景做回放验证。

**退出标准：** 测试一/二/三通过（见第 13 节）；历史回溯可重复、可撤销、可解释。

### 第 6 阶段：形成稳定物品移动观察线

- Memory Engine 从 Observation 事实计算 first/last/move；
- 一个 Object 多 Track；
- 同位置去抖、移动确认、生命周期；
- 前端移动线用真实 Observation + move events，不再用“单次 Object”伪装。

**退出标准：** 同一物品三次出现 -> 一条 Object 时间线；两个相似盒子 -> 两条独立时间线；移动事件有 evidence_observation_uid。

### 第 7 阶段：统一前端数据源

- 统一 BFF/read model：`ObjectSummary`、`ObservationTimeline`、`PendingCandidate`；
- 首页/观察/物品/待认/日志/设置全部读同一 Object UID；
- 删除旧 JSON/旧 API 依赖；
- 明确“未识别/已跳过/未上传”状态；
- 修复隐私文案与同意。

**退出标准：** 同一 Object 在首页、观察、物品详情、移动线显示同一 UID/同一最后观察；待认页与正式档案同一身份体系。

### 第 8 阶段：端到端验收

- 按第 13 节 7 个测试建立自动化/半自动验收；
- 使用真实 ESP32 + 至少两个相似物 + 至少两次位置变化；
- 记录真实运行证据（不是 mock）；
- 保留旧数据只读对照；
- 通过后再决定是否删除旧模块。

**退出标准：** 7 个测试全部 PASS，且可重复；未通过项明确 NOT VERIFIED，不伪造。

---

## 12. 风险分析

### 12.1 历史身份数据迁移风险

- 381 active Object / 350 pending / 1,855 observations 是**不可自动判定**的混合状态；直接按相似度合并会把同款不同物品合并。
- 建议：**影子迁移（shadow migration）**：新表双写/离线构建，不覆盖旧表；用户确认/回放后再切换；保留旧 `tracks` 只读。
- 对 233 个单次 Object：不要默认“都是错误”；其中可能有真实只出现一次的物品。需要 GT/用户确认。
- 对 280 对 ≥0.9 的 Object：只生成候选，不自动合并；优先处理用户已确认的锚点。

### 12.2 重复档案迁移风险

- 当前重复非常严重（同标签 20 个“笔”等）。如果迁移时按 label 合并，会误合并同款不同物品。
- 建议：按 `object_uid` 保留所有旧对象；新增 `legacy_object_id` 映射；只对用户确认/高置信度多帧的组生成 merge 提案。

### 12.3 模型输出不稳定

- Prompt 无 background/confidence；类别会漂移；bbox 精度未验证；模型可能把“手部”当物品。
- 建议：用 GT 集评估每类召回/误检/bbox IoU；锁定 Prompt/模型版本；对未知/低置信度强制走待确认，不建 Object。

### 12.4 视觉重识别误合并

- DINO 相似度 1.0 的跨类对象说明“高相似度≠同一物”；固定阈值/margin 不可靠。
- 建议：多证据（外观 + 文本 + 颜色 + 空间 + 时间 + 设备）；同帧排除；同款负样本；用户可撤销；默认不自动合并。

### 12.5 多入口数据不一致

- 旧 `/api/observe` 无隐私、旧 `/api/capture` OWLv2、工作台旧链路。
- 建议：入口收敛 + 旧 API 兼容层只写同一队列；工作台也走新链路；前端只读新 read model。

### 12.6 旧系统删除风险

- `findy/unknowns.py`、旧 Prompt、旧 API、JSON 仍可能被脚本/验收工具引用；不能仅凭“页面没调用”删除。
- 建议：先加 deprecation/观测日志；保留只读；第 8 阶段后再删除。

### 12.7 隐私/合规风险

- 当前实际上传整图到第三方；页面仍称不上传；upload/android 绕过隐私；原始未打码图保留。
- 建议：把“云端视觉上传”作为显式同意项；更新所有文案；对上传图也过隐私门；提供“仅本地”模式。

### 12.8 数据库稳定性

- 1,920 次 `unable to open database file`；WAL；大量连接；处理重试。
- 建议：单写连接/连接池、busy_timeout、健康检查、文件句柄监控；在隔离库复现；不要让重试放大模型费用。

### 12.9 成本风险

- 3,950 次 VLM 调用；重试导致重复调用；价格配置为空，`cost_cny` 为 null；无预算限制。
- 建议：按 capture 幂等、预算/配额、成本字段、告警；先小规模再全量。

---

## 13. 验收标准（下一阶段如何证明重构成功）

> 本轮为只读审计，未执行以下写入型测试。以下“当前预判”基于代码/数据库证据，不是实测 PASS/FAIL。所有测试必须在隔离库/隔离设备环境执行，保留 evidence。

### 测试一：同一个 ESP32 盒子三次出现，用户确认后历史观察正确关联

**步骤：**

1. 用同一物理盒子，制造三次不同表述的观察（普通盒子 / 米色盒子 / 电子设备外壳），中间可有位置变化；
2. 第一次出现产生未解析 Observation，进入待确认（不自动建 Object）；
3. 用户命名“ESP32 盒子”；
4. 系统回溯全部历史 Observation（包括已被其他 Track 占用的），生成候选；
5. 用户/规则确认同一物；
6. 三条 Observation 关联同一 `object_uid`。

**验收：** 3/3 关联；Object 只有 1 个；每次 observation 保留原始 capture/bbox/time；可撤销；撤销后 Observation 仍在，不删除证据。

**当前预判：** **FAIL**。当前 `backfill` 只处理 `track_id IS NULL`；且未知项直接建 Object，不进待确认。

### 测试二：两个外观相似但实际不同的盒子不会自动错误合并

**步骤：**

1. 两个同款/同色盒子同时或交替出现；
2. 系统建立两个候选/两个 Object；
3. 不得因名称/外观相似自动合并；
4. 用户可明确“这是两个”或“这是同一个”。

**验收：** 两个 `object_uid` 保持独立；不出现自动 merge；候选页面可区分；误合并可拆分且保留证据。

**当前预判：** **FAIL/高风险**。同一候选池 + DINO 相似度 1.0 + 固定 margin；当前已有大量同标签重复 Object，无法证明能正确区分同款。

### 测试三：同一个物品被不同摄像头观察，进入同一身份候选检索体系

**步骤：**

1. 设备 A 看到物品 X；
2. 设备 B 看到同一物品 X（不同角度/光照）；
3. 系统候选检索包含同一 Object，但不得无证据自动合并；
4. 用户确认后，两个设备的 Observation 关联同一 `object_uid`；
5. 记录设备来源。

**验收：** 跨设备候选可见；不错误合并；确认后同一 Object 多 Track/多设备 Observation；来源可追溯。

**当前预判：** **NOT VERIFIED**。当前 `tracks` 没有 `camera_id`，候选全局；没有跨设备策略；只有 1 个 camera 实际数据（camera_id=1）。

### 测试四：无法识别的物品不会被丢弃，而是进入待确认列表

**步骤：**

1. VLM 返回 `category="未知物品-..."` 或低置信度；
2. 系统创建未解析 Observation；
3. `/unknown` 显示该 Observation（有 crop/整图/描述）；
4. 不创建正式 Object；不丢图。

**验收：** 100% 未识别项进入待确认；`/unknown` 可见；无 Object 创建；原图/处理图可追溯。

**当前预判：** **FAIL**。`new` 直接 `create_track`；待确认只来自 `pending_links`。

### 测试五：用户确认后，后续观察持续关联原有 Object ID

**步骤：**

1. 用户确认 Object X；
2. 后续 5 次出现（不同位置/轻微外观变化）；
3. 系统匹配到 X，或进入 X 的候选（不能新建 Object）；
4. 记录 `identity_candidates`/`link` 事件；
5. 不重复建档。

**验收：** 5/5 关联或进入候选；0 个重复 Object；每次有证据；可撤销。

**当前预判：** **FAIL/高风险**。当前实时匹配 may create new track when score < 0.72；重复 Object 竞争 margin；没有“已确认 Object 优先”的强约束。

### 测试六：最近观察、我的物品、物品详情、移动观察线读取一致数据

**步骤：**

1. 选择一个 Object，记录 `object_uid`；
2. 打开 `/observe`、`/items`、`/items/{detail}`、移动线；
3. 比较 Object UID、最后 Observation、位置、时间、sighting 数；
4. 所有页面必须一致；差异必须有明确口径说明。

**验收：** 同一 UID；同一最后 observation；同一位置；同一时间；无“最新 capture 0 检测”被误读为“物品消失”。

**当前预判：** **PARTIAL/FAIL**。首页用 `stats.active_tracks`，观察页顶部用最新 capture，下部用 grouped objects，物品页用 `/api/objects`，详情用 `/api/tracks`；口径不同。

### 测试七：撤销错误身份关系后，原始观察证据仍然保留

**步骤：**

1. 用户确认/自动关联一个 Object；
2. 撤销 claim/merge/link；
3. 检查原始 Observation、capture、图、bbox、时间仍在；
4. 被撤销的 Observation 回到未解析/候选；
5. 可重新确认。

**验收：** 证据 100% 保留；无级联删除；可重放；撤销事件可审计。

**当前预判：** **PARTIAL**。`undo_claim` 不删除 captures/detections，但会删除 `memory_events`/`position_samples`，并依赖 `track_events.detail_json`；merge/split 撤销没有 API。

### 验收证据格式建议

每次测试输出 JSON：

```json
{
  "test": "identity_backfill_three_appearances",
  "mode": "real_device|replay|isolated",
  "object_uid": "obj-...",
  "observations": [
    {"observation_uid": "...", "capture_uid": "...", "bbox": [..], "time": "...", "evidence_image": "..."}
  ],
  "candidates": [...],
  "merged": false,
  "errors": [],
  "not_verified": []
}
```

禁止只写“PASS”而没有 evidence。

---

## 14. 需要用户确认的架构决策

1. **Object 的主键：** 是否接受 `objects.object_uid` 作为唯一对外 ID，`tracks.id` 仅内部使用？（推荐是）
2. **未知物品默认状态：** 未知/低置信度是否一律进待确认，而不是自动建 Object？（推荐是）
3. **自动建档策略：** 是否允许“高置信度 + 多帧一致”自动建 Object，还是所有 Object 都必须用户确认？（影响体验/数据量）
4. **跨设备身份：** 默认允许跨摄像头候选，还是按 camera/device 分区，用户显式合并？（推荐默认分区 + 候选）
5. **DINOv2 的角色：** 继续作为身份主特征，还是只作为候选检索/辅助证据？（当前误合并风险高）
6. **旧数据迁移：** 是否接受“影子迁移 + 保留旧 tracks 只读 + 用户确认后再合并”，而不是一次性自动清洗？（推荐是）
7. **云端视觉同意：** 是否把“整图上传第三方 VLM”作为显式用户同意项，并提供纯本地模式？（推荐是）
8. **原始图保留：** `originals` 默认保留还是默认不保留/短期保留？（当前保留 5,934 张未打码图）
9. **旧 API/页面：** `/api/capture`、`/api/observe`、工作台旧链路是保留兼容还是直接下线？（建议先兼容、标记 legacy）
10. **验收 GT：** 是否提供/允许建立 3 个物品 × 3 次出现 + 2 个相似干扰物的真机 GT 集？（测试一/二/三必需）

---

## 15. Git 状态确认与停止

### 15.1 审计前后 Git 状态

审计开始时（baseline）：

- 分支：`feature/product-identity-autonomy`
- HEAD：`161125f`
- 已有 30 个 tracked 文件修改（`config/findy.yaml`、`findy/api.py`、`findy/db.py`、`findy/pipeline.py`、`web/*`、`datasets/*` 等）
- 已有 74 个未跟踪项（`findy/continuous.py`、`findy/identity.py`、`findy/privacy.py`、`findy/vlm_identity.py`、`findy/history_lab.py`、`tests/*`、`docs/*`、`yolo26s.pt` 等）

审计期间：

- 没有修改任何源代码；
- 没有创建分支；
- 没有 commit/push/merge；
- 没有执行数据库迁移；
- 没有写数据库（所有 SQLite 查询使用 `mode=ro`）；
- 没有启动写正式库的测试；
- 没有删除/清理任何历史数据；
- 没有调用模型或抓拍设备。

本次唯一新增交付物：

```text
docs/reports/findy_local_architecture_audit.md
```

> 说明：`data/findy.sqlite` 是活动库，运行中的服务可能在审计期间继续写入（例如处理队列/任务状态）；这不是本次审计写入。本报告已用时间戳和只读查询口径标注。

### 15.2 最终结论

Findy 当前的核心问题不是“模型不够强”，而是：

1. **Object / Track / Observation 没有分层**；
2. **未知物品没有待确认状态**；
3. **用户确认后的历史回溯只覆盖未归属观测**；
4. **重复档案 + 固定阈值导致视觉相似度不能可靠代表身份**；
5. **多入口并行导致隐私、数据结构、身份逻辑不一致**；
6. **云端上传与“全本地”文案冲突**。

建议按第 11 节顺序重构：先统一 Capture/Privacy 与 Vision Schema，再统一 Observation 入口，最后重建 Object Identity 与历史回溯；不要先删除旧模块，不要用自动合并清理现有 381 个 Object。

**本次工作到此停止，等待审阅报告与第 14 节架构决策。**
