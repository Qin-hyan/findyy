# R3 事件层：实现说明与实机端到端结果

> 建立时间：2026-11-28 14:35
> 代码：`findy/edge/events.py`、`findy/edge/pair_vision.py`、`findy/edge/runner.py`
> 测试：`tests/test_edge_events.py`(14)、`tests/test_edge_pair_vision.py`(6)、`tests/test_edge_runner.py`(6)
> 状态：**代码完成、单测通过、Pi 实机端到端跑通且静态场景 0 误事件；准确率未验证（GT 仍 BLOCKED）**

---

## 1. 目标与边界

R3 的目标是把「变化事件」变成可落库、可审计、可上传的对象，**不碰 v8 业务链**：

```
CameraSource → ChangePipeline → EdgeRunner → EdgeEventManager
                                              ├─ KeyframeSelector（before/after + 隐私）
                                              ├─ EventStore（change_events）
                                              └─ UploadScheduler（授权/限速/预算）
                                                        ↓
                                            （下一步）pair_vision + worker
```

明确不做：识别建 Object、改 Observation/Identity/Memory、真实上传（本轮 upload_authorized=False）。

## 2. 新增模块

| 模块 | 职责 | 关键点 |
|---|---|---|
| `findy/edge/events.py` | `EventStore` / `KeyframeSelector` / `UploadScheduler` / `EdgeEventManager` | dedupe 幂等、状态机、重试退避；关键帧**先隐私后落盘**；授权+间隔+小时上限+日预算 |
| `findy/edge/pair_vision.py` | 双图 before/after 识别通路 | 复用 `VlmRequest.image_bytes_b` + `VLM_PAIR_PROMPT` + `validate_vlm_payload`；失败不填默认值 |
| `findy/edge/runner.py` | 采集→检测→事件→关键帧→落库 的单线程编排 | before 帧取"最近一张无变化且亮度正常的原始帧"；异常不杀死循环 |

### 2.1 事件状态机（落到 DB）

```
suspected → confirming → confirmed → queued → uploading → uploaded
                               └→ skipped / failed（可重试）/ expired / archived
```

### 2.2 关键帧规则（fail-closed）

| 帧 | 定义 | 处理 |
|---|---|---|
| before | 变化前最近一张**稳定**帧（无变化 + 亮度在 [8,245]） | 隐私处理 → 通过才落盘 |
| after | 变化确认时的当前帧 | 隐私处理 → 通过才落盘 |
| 任一失败 | 整个事件作废 | 不落盘、不写 `change_events`、不上传 |

实测落盘位置：`data/events/<event_uid>/{before.jpg,after.jpg}`，1920×1080，DB 记录相对路径 + sha256。

### 2.3 上传闸门

| 条件 | 默认 | 说明 |
|---|---|---|
| `upload_authorized` | False | 与 v8 `v2_cloud_upload_authorized` 一致，默认不花钱 |
| `privacy_status` | passed | 必须已通过隐私 |
| 最小间隔 | 20 s | 防爆 |
| 每小时上限 | 30 | 可配 |
| 每日预算 | None（不限） | 接入 provider 成本后可设上限 |
| 重试 | 指数退避、最多 3 次 | 失败进 `queued` + `next_retry_at_utc` |

## 3. 单元测试（26 例，全部临时库/假 provider/合成帧）

| 覆盖 | 断言 |
|---|---|
| 事件写库 | 首次 `created=True`；同 `dedupe_key` 第二次 `created=False`，总数仍 1 |
| 状态机 | `queued → 重试 → failed`；非法状态抛错 |
| due_for_upload | 只返回"已授权 + 隐私通过 + 非终态" |
| 关键帧 | 正常落盘；**隐私失败时不落盘、不写事件行** |
| 上传闸门 | 未授权/隐私失败/终态/最小间隔/小时上限/日预算 全部按规则拦截 |
| 双图识别 | 请求确实带两张不同图 + 双图 prompt；provider 关闭；schema 失败/网络失败分别报对应 stage |
| 编排 | 无变化 0 事件；有变化落事件 + 关键帧；采集异常不抛；隐私失败计数且不落库 |

## 4. Pi 实机端到端（2026-11-28 14:19–14:33）

### 4.1 环境

- Pi 5 8GB / Trixie / Python 3.13.5 / venv（opencv-contrib 4.14 + onnxruntime 1.32）
- USB 1080P Camera，MJPG 1920×1080
- 真实拍摄（白天，桌面有物品），`upload_authorized=False`（不产生云费用）

### 4.2 第一次运行：暴露 2 个真实 bug

| 现象 | 根因 | 修复 |
|---|---|---|
| 2 个假事件，`before.jpg` **mean=250.6（接近全白）** | 相机刚打开首帧自动曝光未收敛，被当成"稳定参考帧" | ① `V4L2Source` 打开后丢弃 `warmup_frames=5` 帧；② `EdgeRunner` 只把 mean∈[8,245] 的帧记为稳定参考帧 |
| （单测中发现）平坦/低光画面每帧被判 `camera_moved`，检测器失明 | `cv2.phaseCorrelate` 在无纹理画面上返回随机大位移 | 按相关峰 `response ≥ 0.05` 才相信位移，否则忽略补偿 |

### 4.3 修复后复测

| 指标 | 结果 |
|---|---|
| 帧数 | 60（1 fps，约 60 s） |
| 取帧失败 | **0** |
| 变化帧 | **0** |
| 事件 | **0**（静态场景无误报） |
| 关键帧失败 | 0 |
| `change_events` 表 | 存在（`user_version=9`，46 表，含 `change_events`/`reference_frames`） |

> 说明：修复前产生的 2 条历史事件行仍在 Pi 的数据库里（旧代码遗留），**未删除**；重新跑时未新增。

## 4.4 上传 worker（2026-12-01 补）

`findy/edge/upload_worker.py`：取 `due_for_upload()` → `pair_vision.analyze_pair()`
→ 结果写 `<event_dir>/vision_result.json`，并用 `UploadScheduler`（授权/间隔/小时上限/
预算）与 `EventStore.record_attempt`（重试/终态）驱动状态机。

| 关注点 | 实现 |
|---|---|
| 幂等 | 只处理 `state ∈ {confirmed,queued}` 且到 `next_retry_at_utc` 的事件 |
| 失败隔离 | 单条失败不影响批次；关键帧缺失直接记失败并进重试 |
| 预算 | `note_success(cost_cny=...)` 累计当日花费 |
| 结果去向 | 默认 `JsonFileSink` 写旁车 JSON（不建 Object、不改 Observation/Identity） |

**未做**：pair 结果 → v8 `observations` 的映射（需先定契约：after 帧 detections 如何
落成 observation、before 差异如何表达），留到 R3.2。**未验证**：真实云端调用（只跑假 provider）。

## 5. 已知局限

| 局限 | 说明 |
|---|---|
| 未接上传 worker | 事件只到 `confirmed/queued`，尚未真正调用双图 VLM |
| 双图通路未在真实云上验证 | 只有假 provider 单测（省费用）；真实调用需用户授权与预算 |
| 准确率未验证 | 静态场景 0 误报 ≠ 有变化时能检出；需 GT 视频 |
| 关键帧用"最近稳定帧"作为 before | 若变化前长时间没有稳定帧（持续运动），before 可能偏旧 |
| Pi 数据库已有测试数据 | `data/findy.sqlite` 中含 1 条真实采集 + 2 条历史假事件，属测试遗留 |

## 6. 下一步

1. **上传 worker**：`due_for_upload()` → `pair_vision.analyze_pair()` → 写 `vision_results`/`observations`（复用 v8 store），失败走 `record_attempt`；
2. **把 pair 结果接到 Identity**：`same_object/position_changed` 只作弱证据/候选提示；
3. **真实 GT 验证**：等用户白天素材；
4. **清理 Pi 测试数据**：待用户确认后重置 `data/`（或保留作冒烟记录）。
## 4.5 事件落库接线（2026-12-05）

`findy/edge/event_ingest.py`：把「已确认事件 + 双图识别结果」落成 v8 的 `captures` + `observations`，
让既有的身份关联、位置历史、查询回答能用上它。

| 步骤 | 说明 |
|---|---|
| 1 | after 关键帧 → `captures` 一行（`source_kind='edge'`, `source_ref='edge-event:<uid>:after'`） |
| 2 | before 关键帧 → 另一行 capture（只登记，不生成 observation） |
| 3 | `V8ObservationEngine.create_many()` 用 pair 的 detections 生成 observations（裁切/颜色特征/区域归属全复用） |
| 4 | 回写 `change_events`：`after_capture_id` / `before_capture_id` / `vision_result_uid`，state→`uploaded`，processing_status→`done` |

**幂等**：`captures.device_seq` 由 `event_uid + kind` 哈希派生，重复 ingest 不会重复建 capture（单测覆盖）。

**不做什么**：不创建 Object、不写 Identity/Memory——归属仍由既有 identity 流程决定。

**接法**：`UploadWorker(..., ingestor=EventIngestor(...))`；不传 ingestor 时保持旧行为（只写旁车 JSON）。

测试：`tests/test_edge_event_ingest.py`（6 例）+ worker 集成 1 例。