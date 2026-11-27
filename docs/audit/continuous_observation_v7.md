# Findy 全链路持续观察与视觉架构升级报告（v7）

- 日期：2026-11-22（Asia/Shanghai）
- 分支：`dev/esp32-mainline`
- 基线提交：`161125f`
- 远程：未 push、未合并 main
- 本次代码状态：**未提交**（按“不擅自提交未经用户审阅的代码”要求，仅保留在工作区）
- 数据库备份：`data/backups/findy_pre_continuous_20261122_220850.sqlite`
- 数据库版本：`user_version = 7`

### 现场恢复记录（2026-11-22 23:25–00:04）

用户点击“立即抓拍”和“开始自动采集”均失败。实际错误不是前端按钮，而是设备网络：

- PC 当前 WLAN：`mobile-hotspot` / `10.156.185.130`
- 应用旧配置：`http://172.29.12.63`（旧网段）
- `ping`、`/api/device/probe` 均超时；ESP32 在 COM10 上，但重启后不能拿到旧网段 IP。
- 固件工程实际位于 `D:\Findy\Findy-Firmware`（不是旧文档的 `D:\Findy-Firmware`），SSID 已配置为 mobile-hotspot，密码与 Windows 保存的 mobile-hotspot 凭据一致（只比较哈希，未输出密钥）。
- 经用户授权，重烧现有 `build/findy-m1-camera.bin`；设备随后获得 `10.156.185.63`，RSSI −57。
- 更新本地 `.tmp_store/friday_live.yaml` 与 `real_esp32.yaml` 到新 IP，并将活动配置采集间隔改为 5 秒。
- 真实 ESP32 手动快速抓拍：`/api/capture/vlm` 成功，capture #24114，16 个物品，VLM 4748 ms。
- 真实 ESP32 自动采集：task `task-2026-11-22T16:01:33Z-b3bd3e`，3 帧成功、0 失败，周期 5 秒；VLM 对变化的帧识别 1 次，另 3 帧按 `no_scene_change` 跳过，队列最终清空。
- 浏览器重新验收：手动按钮成功；自动采集 RUNNING → 刷新仍 RUNNING、task_id 不变 → 停止 STOPPED；console error 0。


## A. 架构变化

### A.1 实际数据流

```text
ESP32 / Webcam / Replay
        │
        ▼
Capture worker（每 5 秒，独立线程）
        │  原图写入 data/originals/（仅本地）
        ▼
本地隐私门 PrivacyProcessor
  - YOLO ONNX：person / cell phone / laptop / tv
  - 回退：OpenCV Haar 人脸 + HOG 行人 + 屏幕矩形启发式
  - 所有命中区域纯黑遮挡；失败关闭
        │
        ▼
质量评估（亮度/清晰度/过曝/遮挡）
        │
        ▼
保存处理图 data/images/，写 captures + processing_jobs
        │
        ▼  采集与处理已解耦
Processing worker（SQLite 持久队列）
        │
        ├─ 质量需要时执行真实 FSRCNN x2
        ├─ 增强图再次过隐私门（失败关闭）
        ├─ 场景变化 / 最小云调用间隔判断
        ├─ VLM 整图识别（可关闭；HTTP Provider）
        ├─ 结构化 detections 落 vlm_observations
        └─ 本地身份引擎：文本/颜色/区域/时间/IoU → Object
                │
                ▼
       detections / tracks / first observation
       memory_events / lifecycle_events / position_samples
                │
                ▼
最近观察 / 我的物品 / 待认领 / 移动记录 / 物品日志 / 历史实验室
```

### A.2 模型职责

| 模块 | 最终角色 | 证据 |
|---|---|---|
| VLM | **ACTIVE 主视觉理解**；自动调用默认关闭，需 UI 显式开启 | `findy/vlm_capture.py`, `findy/continuous.py`, `/api/vision/settings` |
| OWLv2 | **OPTIONAL**；连续链路完全不调用；手动本地对照仍可按需懒加载 | `findy/pipeline.py` warmup 跳过 optional；状态接口返回 OPTIONAL |
| DINOv2 | **OPTIONAL**；连续 VLM 身份链路不依赖；手动本地对照仍可懒加载 | `tests/test_continuous_vlm.py` 断言 `track_views == []` 仍能匹配 |
| Privacy YOLO | **ACTIVE（本地可选模型）**；模型缺失时回退 HOG/Haar/启发式 | `findy/privacy.py` |
| FSRCNN | **ACTIVE**；质量触发、真实 x2 | `findy/superres.py` |
| 屏幕矩形启发式 | **FALLBACK**；YOLO 不可用时 | `findy/privacy.py` |

## B. 功能完成情况

### B.1 持续自动采集

- 新增 `ContinuousObservationService`（`findy/continuous.py`）。
- 采集线程与处理线程完全分离。
- 默认 5 秒；任务状态落 `capture_tasks`，处理队列落 `processing_jobs`。
- 状态机：`STOPPED / STARTING / RUNNING / STOPPING / ERROR / DEGRADED`。
- 任务包含 task_id、启动/停止时间、间隔、采集数、成功/失败、最近成功、最近错误、队列深度。
- 服务重启时 `recover_capture_tasks()` 把未结束任务标为 ERROR；页面恢复显示最近任务但不会自动重启。
- 重复点击不会创建第二个线程/任务。
- 页面每 6 秒从 `/api/status` 读取真实后端状态，刷新后状态与计数不丢。
- 手动“立即抓拍”改为 `/api/capture/vlm` 快速路径：抓拍 → 隐私 → 质量 → 必要时超分 → VLM，不加载 OWLv2；本次真实设备 16 个物品、VLM 4748 ms，浏览器按钮 PASS。

实际 Replay 验收（明确标注 Replay）：

- 12 帧独立任务，实际 wall-clock 间隔：`[5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0]` 秒。
- 成功 12，失败 1（Replay 用尽，属于预期的设备断开路径）。
- 任务最终 `DEGRADED`，停止后 `STOPPED`，12 条 capture 全部有 task_id。
- 证据：`data/screenshots/continuous_e2e.json`。

浏览器验收（隔离 Replay 服务）：

- 点击开始 → `RUNNING`，生成 task_id。
- 10 秒后 cycles=3。
- 刷新页面 → 同一 task_id、仍 `RUNNING`、cycles 不清零。
- 点击停止 → `STOPPED`。
- console error 0。

真实 ESP32 短时连续采集：3 帧 + 5 帧两段均成功（5 秒周期），但**连续 12 帧/长稳仍 NOT VERIFIED**。

### B.2 本地隐私处理

- `findy/privacy.py`：
  - YOLO ONNX 检测 person / cell phone / laptop / tv。
  - 失败/模型缺失时回退 Haar 人脸、HOG 行人、明亮低饱和矩形屏幕启发式。
  - 所有区域填充纯黑 `(0,0,0)`。
  - `fail_closed=True`：检测异常返回 `passed=False`，调用方拒绝 VLM。
  - 原图保存 `data/originals/`，VLM 只读取 `file_path`（处理图）。
- 真实历史 ESP32 帧：YOLO 命中 `yolo_cell_phone`，隐私图对应区域像素实测 `(0,0,0)`。
- 公开人物样例（Ultralytics bus.jpg，仅测试用）：YOLO 与 HOG 均命中 person，中心像素纯黑。
- fail-closed 单元测试：检测器抛错 → `passed=False`。
- 旧 capture 没有新隐私元数据时，`/api/captures/{id}/cloud-analyze` 在上传前现场重新过隐私门，失败拒绝。

限制：屏幕矩形启发式在 YOLO 不可用时会偏保守；真实摄像头下的人脸/手机全场景召回率尚未做大规模真机统计。

### B.3 超分辨率

- `findy/superres.py`：
  - 真实 FSRCNN x2（OpenCV dnn_superres，模型 `models/FSRCNN_x2.pb`）。
  - 只有分辨率不足、模糊或低质量标记时触发。
  - 失败返回原图并记录原因，不用 Lanczos 冒充 AI 超分。
  - 记录输入/输出尺寸、倍率、耗时、输入输出字节、处理前后进程内存。
- 真实 800×600 历史帧：
  - 输出 1600×1200。
  - FSRCNN_x2，耗时约 316–423 ms。
  - 内存从约 264.7 MB 到 695.5 MB（单次推理峰值增量约 430 MB）。
- 历史预览批次 3/3 全部生成 FSRCNN_x2 增强图。

### B.4 VLM 云端整图识别

- 复用现有统一 Provider 适配层（DeepSeek/Qwen/Doubao/GLM/ERNIE）。
- 新增 `analyze_bytes()`：只接收已通过隐私门的增强图。
- 结构化结果包含：category、bbox_norm、attributes、description、uncertainty、provider、model_id、latency、cost、candidate_matches、event_hypothesis。
- 每次调用写 `vlm_observations`；失败不伪造检测。
- 自动 VLM 默认关闭；`PUT /api/vision/settings` 显式开启，UI 有确认提示。本次现场实例已按用户点击流程开启（runtime 文件 false/true 仅本地）。
- 场景变化 + 最小调用间隔：相似帧跳过时记录 `no_scene_change`；关闭时记录 `vlm_disabled`；未配置记录 `vlm_unconfigured`。
- 真实调用（合成图，无隐私内容）：
  - provider=deepseek，model=deepseek-flash。
  - schema_valid=true，3 个 detections，延迟 2321.4 / 2465.6 ms。
  - 结果为真实模型输出，但合成图形被语义误判，不能当准确率证据。
  - 证据：`data/screenshots/vlm_test_result.json`。

真实自动采集 → VLM：短时真机 1 个变化帧成功（20 个 items），其余相同场景帧按 `no_scene_change` 跳过；24h 连续云闭环仍 **NOT VERIFIED**。

### B.5 OWLv2 架构调整

审查结论：

- `tools/long_observe.py` 明确只采集、不跑 OWLv2。
- `tools/cloud_observer.py` 直接读取历史 JPEG → SR → VLM，不经过 OWLv2。
- `findy/vlm_capture.py` 旧手动入口也不要求 OWLv2。
- “历史图片必须经过 OWLv2 才能上云”是旧手动抓拍 UI/本地流水线的**流程限制**，不是 VLM 或数据模型的硬要求。

完成：

- 连续链路每次 capture 不调用 `pipeline.detector.detect()`。
- OWLv2 启动不 warmup（`detector_mode=optional`）。
- 真实状态接口：`detector.loaded=false`，model_errors=0。
- OWLv2 代码和权重保留，可手动本地对照；不删除。

### B.6 DINOv2 架构调整

- 连续链路不使用 DINOv2；VLM detections 以文本/颜色/区域/时间/IoU 做身份匹配。
- 自动测试：VLM 两帧同物品匹配成功，`track_views == []`，证明 DINOv2 非强制依赖。
- DINOv2 保留为手动/可选视觉特征 Provider。
- 旧身份数据和匹配逻辑未删除；模型切换不会清空 tracks/detections。

### B.7 物品身份关联

- 新增 `VlmIdentityIngestor`：
  - 类别归一到本地词表；未知类别动态建开放类。
  - 候选池：同类 + 可混淆类别组。
  - 分数：文本 0.42、颜色 0.18、区域 0.20、时间 0.10、IoU 0.10。
  - top-2 margin 保护。
  - MATCHED / AMBIGUOUS / NEW。
  - AMBIGUOUS 只写 pending_links，不写移动历史。
- 实测：两帧同一 VLM 物品 → 第一帧 new，第二帧 matched，不重复建档。

### B.8 移动事件

- 沿用 v6 的语义位置 + 去抖状态机。
- 只有确认身份观测可写移动事件。
- 5 秒连续同位置观察不产生移动事件。
- 真实当前库移动事件为 0，页面正确显示“从未移动”。

### B.9 物品日志

- `/api/logs` 保留纯用户日志（兼容旧测试和旧客户端）。
- 新增 `/api/logs/stream`：`user_logs` 与 `system_events` 分开返回。
- 物品日志页新增“系统观察事件”区，显示 170 条真实系统事件（含编辑、确认挂起、建号等）。
- 系统事件不冒充用户日志。

### B.10 历史图片实验室

- 新增 `/lab` 页面和 `HistoryLab`。
- 真实盘点：24,081 张，1.9 GB，24,081 个 sidecar，中位间隔 2.0 秒，时间范围 2026-11-20T17:39:24Z → 2026-11-21T07:07:24Z，抽样 120 张全部 800×600，损坏 0。
- 实际运行两组 3 张真实历史预览批次，均 3/3 成功：
  - 隐私门通过。
  - YOLO 命中 cell phone 两次（conf 0.398 / 0.363）。
  - FSRCNN_x2 生成 1600×1200 增强图。
  - 不写入实时 `captures/tracks`。
- 默认 preview 不上云；`cloud_vlm` 必须 `authorize_cloud=true` 且存在启用 Provider。
- 支持数量、并发、暂停、继续、进度、失败原因、断点/幂等。
- 页面显示每个完成项的隐私处理缩略图，并可打开原图/隐私图/增强图。

### B.11 导航栏修复

- 物品日志页现在加载 `/static/app.js`，`initNav()` 设置 `is-active`。
- 同时静态写入 `class="is-active" aria-current="page"`。
- 浏览器计算样式：`rgb(17, 17, 17)`，与其他页面一致。
- 直接访问 `/logs` 与刷新均正常。

## C. 文件修改清单

### 新增

| 文件 | 作用 |
|---|---|
| `findy/continuous.py` | 持续采集任务、ObservationStore、处理 worker、VLM 调度 |
| `findy/privacy.py` | YOLO/Haar/HOG/屏幕检测与纯黑遮挡、fail-closed |
| `findy/vlm_identity.py` | VLM detections → 本地 Object 身份 |
| `findy/history_lab.py` | 24k 历史盘点、隔离批次、隐私/SR/预览 |
| `web/lab.html` | 历史图片实验室页面 |
| `tests/test_privacy_superres.py` | 隐私/超分测试 |
| `tests/test_continuous_vlm.py` | 持续采集/VLM 入身份库测试 |
| `tests/test_history_lab.py` | 历史实验室测试 |
| `tests/test_system_upgrade_api.py` | 状态/设置/日志/实验室 API 测试 |
| `tests/fixtures/privacy_bus.jpg` | 公开人物检测样例（Ultralytics bus.jpg） |

### 修改

| 文件 | 作用 |
|---|---|
| `findy/schema.sql` | v7 表/列：任务、队列、VLM 结果、历史批次、隐私/超分字段 |
| `findy/db.py` | v7 迁移、capture 新字段、task/job/vlm/history 方法 |
| `findy/config.py` | privacy/superres/vision/processing 配置 |
| `config/findy.yaml` | 5 秒默认、隐私、超分、VLM、处理队列配置 |
| `findy/pipeline.py` | 可选模型跳过 warmup；保留旧本地链路 |
| `findy/vlm_capture.py` | 上传前隐私/超分门；共用 `analyze_bytes` |
| `findy/superres.py` | 质量触发真实 FSRCNN、耗时/内存指标 |
| `findy/api.py` | `/api/service/status`、`/api/tasks/*`、vision settings、history lab、日志流、诊断 |
| `web/observe.html` | 自动状态面板、隐私/超分 badge、历史实验室入口 |
| `web/static/app.js` | 后端状态轮询、任务面板、自动 VLM 开关、隐私/超分 badge |
| `web/static/movement.css` | 自动状态面板样式 |
| `web/logs.html` | 导航选中、系统事件区、日志流 |
| `web/static/warm.css` | 系统事件样式 |
| `requirements.txt` | onnxruntime 可选依赖 |

## D. 环境与部署

- Python：3.14.3（`.venv314`）
- CPU：Intel64 Family 6 Model 183（i7-14650HX 级）
- GPU/CUDA：无，`torch.cuda.is_available() == False`
- PyTorch：2.10.0+cpu
- OpenCV：4.10.0（contrib，dnn_superres 可用）
- onnxruntime：1.24.2
- 隐私模型：`models/privacy_yolo26s.onnx`（本地，36.5 MB，来自项目已有 `yolo26s.pt`；模型目录被 .gitignore 忽略）
- 超分模型：`models/FSRCNN_x2.pb`
- 启动：

```powershell
.venv314\Scripts\python.exe -m findy --config .tmp_store\friday_live.yaml serve --host 127.0.0.1 --port 8765
```

- 自动 VLM 默认关闭。UI 的“自动 VLM：已关闭”按钮或：

```http
PUT /api/vision/settings
{"auto_vlm_enabled": true}
```

- 云端 Provider：沿用 `data/vlm_providers.json`；本次没有输出任何 Key。

## E. 测试报告

### E.1 全量自动化

```text
354 passed, 21765 warnings in 89.30s
```

覆盖新增：

- 隐私人物/屏幕、fail-closed、静态遮罩
- FSRCNN 真实放大、尺寸、耗时、内存
- VLM 结构化检测 → 本地身份，不依赖 DINOv2
- 12 帧 5 秒连续采集、重复启动、停止、任务持久化、恢复展示
- 历史盘点、预览批次、隔离性、云授权
- 系统事件/用户日志分离
- 导航选中
- 现有 331 项旧测试全部保留

### E.2 验收矩阵

| 项目 | 结果 | 证据 |
|---|---|---|
| 持续采集 12 帧、5 秒间隔 | PASS（Replay） | `continuous_e2e.json` wall-clock 11 个 5.0s |
| 刷新后状态恢复 | PASS（浏览器） | 同 task_id、RUNNING、cycles 不归零 |
| 重复启动不建第二任务 | PASS | 单元测试 + API |
| 停止 | PASS | 浏览器/API STOPPED |
| 设备断连/Replay 用尽 | PASS | 第 13 次失败 → DEGRADED |
| 原图本地保存、处理图分离 | PASS | `original_path` / `file_path` |
| 人物纯黑遮挡 | PASS | 公开样例，YOLO + HOG；像素 (0,0,0) |
| 手机屏幕纯黑遮挡 | PASS | 真实历史帧 YOLO cell phone，像素 (0,0,0) |
| 隐私失败拒绝 | PASS | fail-closed 单元测试 |
| FSRCNN 真实超分 | PASS | 800×600 → 1600×1200，316–423ms |
| 超分失败记录 | PASS | 代码路径 + 单元测试 disabled/失败 |
| VLM Provider 初始化 | PASS（真实 DeepSeek） | schema_valid=true，3 detections |
| VLM 结构化入数据库 | PASS（Mock VLM） | `vlm_observations` + detections + tracks |
| VLM 自动连续调用 | PASS（短时真机） / 24h NOT VERIFIED | 1 个变化帧 DeepSeek 成功，3 个相同场景帧跳过 |
| OWLv2 不阻塞连续链路 | PASS | 自动链路无 detect 调用；loaded=false |
| DINOv2 非强制 | PASS | `track_views == []` 仍 matched |
| 物品身份关联 | PASS（Mock/合成） | 两帧 matched，无重复建档 |
| 移动事件 | PASS（旧 v6 测试） | 同位置 0 事件、稳定变化建事件 |
| 历史 24,081 盘点 | PASS | API 1.14s |
| 历史 3 张真实预览 | PASS | 3/3 done，YOLO + FSRCNN |
| 历史批次隔离 | PASS | 主库 captures/tracks 不新增 |
| 历史云批次 | NOT VERIFIED | 未授权、未运行 |
| 五个页面数据 | PASS（浏览器） | observe/logs/lab/items/unknown |
| 日志导航黑底 | PASS | `rgb(17,17,17)` |
| 系统事件与用户日志分离 | PASS | 170 系统 / 0 用户 |
| 真实 ESP32 短时连续 | PASS（3 + 5 帧） | 5 秒周期，0 失败；12 帧/长稳 NOT VERIFIED |

### E.3 真实 / Replay / Mock 标记

- 真实：真实历史 ESP32 帧、真实 DeepSeek VLM 合成图调用、真实 FSRCNN、真实 YOLO。
- Replay：12 帧 5 秒连续采集、浏览器状态刷新。
- Mock：VLM 身份入库、历史预览 VLM 模式、历史批次隔离。
- 未执行：真实 ESP32 连续 12 帧长稳、24h 自动 VLM 闭环、24k 全量云识别。

## F. 性能报告

| 项目 | 实测 |
|---|---|
| 采集 wall-clock 间隔 | 5.0 s（Replay 11 个间隔全部 5.0） |
| YOLO 隐私首次加载 | 约 1.44–1.56 s |
| YOLO 隐私稳态 | 约 241–254 ms/800×600 帧 |
| HOG 人物回退 | 约 100 ms/1080×810（公开样例，单次） |
| FSRCNN x2 | 316–423 ms/800×600 → 1600×1200 |
| FSRCNN 内存 | 264.7 MB → 695.5 MB |
| VLM DeepSeek | 2321.4 / 2465.6 ms，schema 合法 |
| 历史盘点 | 1.14 s / 24,081 文件 |
| 处理队列 | 12 帧全部入队；VLM 关闭时 12 条 skipped，不影响采集 |
| GPU | 无 CUDA，不使用 GPU |
| CPU | 未做持续满载曲线；采集线程与处理线程独立 |

未测量项：真实连续 24h 的 CPU 曲线、真实云 VLM 队列等待分布。不得把本次短测外推为 24h 稳定性证明。

## G. 历史数据资产报告

- 目录：`data/long_observe/2s`
- 图片：24,081 张；sidecar：24,081 个
- 容量：2,024,383,715 字节（约 1.9 GB）
- 时间：2026-11-20T17:39:24Z → 2026-11-21T07:07:24Z（约 13h28m）
- 中位间隔：2.0s；最小 1s；最大 66s（停电/中断）
- 抽样 120 张：全部 800×600；损坏 0
- 缺失时间戳：0
- 文件同字节大小分组：2,761 组 / 22,337 文件；**这只是大小分组，不是逐文件 hash 去重**
- 为什么超过 2 万：这批是 **2 秒**节奏，13.5 小时约 24,300 张；不是 5 秒/24 小时理论 17,280 张
- 5 秒目录：没有有效帧（此前已中止）
- 历史实验室已处理 6 张（两组 3 张），全部通过隐私和 FSRCNN；未做 24k 全量云端识别

## H. 模型迁移报告

| 模型 | 当前角色 | 是否阻塞采集 | 是否影响已有身份 |
|---|---|---|---|
| VLM | 主识别（默认关闭自动调用） | 否（独立处理队列） | 新检测写入本地身份；不删除旧身份 |
| OWLv2 | OPTIONAL，不参与连续链路 | 否 | 不迁移/不删除 |
| DINOv2 | OPTIONAL，不参与连续 VLM 链路 | 否 | 旧 track prototype 保留 |
| Privacy YOLO | ACTIVE 本地隐私 | 采集线程内约 0.25s | 不涉及身份 |
| FSRCNN | ACTIVE 质量触发 | 处理队列内 | 不涉及身份 |

“历史图片必须经过 OWLv2 才能上云”结论：**是旧手动流程限制，不是模型设计要求**。`tools/long_observe.py` 本身不跑 OWLv2，`tools/cloud_observer.py` 直接 SR + VLM。

模型切换不会清空 `tracks/detections/memory_events`；已通过现有身份测试与真实库迁移验证。

## I. 遗留问题与风险

1. **真实 ESP32 12 帧/长稳验收 NOT VERIFIED**：本次完成 3 帧 + 5 帧真实短测；12 帧连续和长稳仍需后续验证。
2. **24h 自动 VLM 连续闭环 NOT VERIFIED**：短时真机已验证 1 个变化帧；长期费用/稳定性仍需观察。
3. **VLM bbox 精度 NOT VERIFIED**：真实合成图返回 3 个框但语义误判，说明整图 VLM 的定位/语义仍需真实标注集校准。
4. **隐私 YOLO 模型许可证风险**：`models/privacy_yolo26s.onnx` 来自项目已有 `yolo26s.pt`，模型文件不入库；发布前需确认许可证，不允许时可设 `privacy.use_yolo=false` 回退 HOG/Haar/矩形。
5. **屏幕遮挡保守性**：YOLO 缺失时启发式会偏保守，可能把明亮矩形物误判为屏幕。
6. **24k 全量云识别未执行**：没有用户明确授权，未产生费用；只做了本地预览与 6 张真实样本。
7. **历史统计的重复数**：为同字节大小分组，不是逐文件 hash；报告已注明。
8. **真实摄像头人脸召回**：本次人物检测使用公开样例，不是用户现场画面。
9. **日志页用户日志为 0**：真实原因是用户尚未创建日志；系统事件 170 条已显示，不是前端丢失。
10. **当前工作区未提交**：按用户要求等待审阅，不擅自 commit/push。
11. **历史实验室未做同图并排模型对比 UI**：目前通过不同批次结果 JSON 保留各模式输出，可 API 对比，但没有并排视图。

## J. 最终使用说明

### 启动持续观察

1. 打开 `http://127.0.0.1:8765/observe`。
2. 确认顶部自动采集面板显示 `STOPPED`。
3. 点击“开始自动采集”。
4. 面板显示 `RUNNING`、task_id、cycles、success/failure、队列深度。
5. 刷新页面仍显示同一任务。
6. 点击“停止自动采集”回到 `STOPPED`。

### 开启自动 VLM

- 面板点击“自动 VLM：已关闭”。
- 确认费用提示。
- 需要 `data/vlm_providers.json` 中存在启用 Provider。
- 开启后每 60 秒或场景变化达到阈值才调用；采集仍每 5 秒。

### 查看识别结果

- 最近观察：最新帧、识别数、隐私/超分 badge。
- 我的物品：Object 档案。
- 待认物品：pending/未知候选。
- 物品移动记录：真实 move 事件。
- 物品日志：用户日志 + 系统观察事件。

### 历史图片实验室

1. 打开 `/lab` 或最近观察页底部“历史图片实验室”。
2. 查看 24,081 张盘点。
3. 选择 `preview`，数量 20，创建批次。
4. 可暂停/继续，进度与失败原因可见。
5. 默认不上云；`cloud_vlm` 必须显式授权。

## K. Git 状态

- 分支：`dev/esp32-mainline`
- 远程：未 push
- 本次代码：未提交（等待审阅）
- 旧任务 `161125f` 已提交；本次工作区还有新增和修改，不能声称已形成提交。
- 未解决冲突：无
- 用户已有未提交 datasets 文件保持原样，未被覆盖。

## 最终 PASS / FAIL / NOT VERIFIED

| 类别 | 结论 |
|---|---|
| 持续采集任务/状态持久化/刷新恢复 | PASS（Replay + 浏览器） |
| 采集与处理解耦、队列上限 | PASS |
| 隐私人物/手机纯黑遮挡 | PASS（公开样例 + 真实历史帧） |
| fail-closed | PASS |
| FSRCNN 真实超分 | PASS |
| VLM Provider 真实调用/结构解析 | PASS（单张合成图） |
| VLM 结构化写入本地身份 | PASS（Mock） |
| OWLv2 不阻塞连续链路 | PASS |
| DINOv2 非强制 | PASS |
| 历史 24,081 盘点 | PASS |
| 历史真实样本预览 6 张 | PASS |
| 五个页面 + 日志导航 | PASS |
| 数据一致性诊断 | PASS（真实库 33/24/170/0/24081） |
| 真实 ESP32 短时连续采集 | PASS（3 + 5 帧） |
| 真实自动 VLM 连续闭环（24h） | NOT VERIFIED |
| 24k 全量云识别 | NOT VERIFIED |
| VLM bbox 语义准确率 | NOT VERIFIED |
| 真实现场人脸召回率 | NOT VERIFIED |
