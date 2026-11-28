# Findy v8 独立验收审计报告

- 审计日期：2026-11-23（Asia/Shanghai）
- 审计性质：**只读独立验收**，不开发、不修改数据库/配置/代码、不调用外部 VLM、不触发抓拍
- 审计对象：`D:\Findyy` 当前工作区、运行中的 `http://127.0.0.1:8765`、`data/findy.sqlite`
- 审计方式：Git/配置/源码阅读；SQLite `mode=ro` 查询；只读 `curl` GET；测试文件静态分析；`pytest --collect-only`（不执行测试）
- 审计结论：**未通过最终验收**。v8 核心分层和单帧真机链路已成立，但存在多项 P0/P1 数据一致性和隔离问题，当前不应标记为“完全可信、可最终验收”。

---

## 0. 验收结论总表

| 验收域 | 结论 | 依据 |
|---|---|---|
| v8 Object/Observation 分层 | **PASS** | 新表存在；Observation 可空 `object_uid`；VLM 不直接建 Object |
| object_uid 唯一性/稳定性 | **PASS（当前数据）** | 389 个 Object，389 个唯一、非空 object_uid |
| Observation 单 Object 约束 | **PASS（结构）** | `observations.object_uid` 单列；没有多 Object 关联列 |
| 外键/唯一约束完整性 | **FAIL** | 关键引用有 FK；`objects.first/last`、`identity_events`、`legacy_id_map` 无 FK；Observation 无 capture+目标唯一键 |
| Merge/Split/Reassign/Undo 一致性 | **FAIL** | Split 不迁移/清理 `observation_tracks`；Reassign 可能留下旧 Track；Undo 不回滚 backfill 关联 |
| 历史回溯包含已归属 Observation | **PASS（代码路径）** | `backfill` 使用 `all_observations`；已归属项生成 reassign 候选 |
| 历史回溯召回/排序 | **FAIL** | 20 条上限按时间顺序截断，不是按分数排序；白色鼠标 32 条合格只存 20；Object 387 有 987 条合格只存 20 |
| 候选证据质量 | **FAIL** | 文本/区域/相机可单独进入候选；Object 387 出现手机/键盘/笔记本 bbox=0 的候选 |
| 未知 Observation 进入待确认 | **PASS** | `pending_observations`；VLM new 不建 Object |
| 旧未确认候选可执行 | **FAIL** | 350 条 pending 候选目标为 `UNCONFIRMED_LEGACY`；`accept_candidate` 要求 ACTIVE，用户接受会 409 |
| Claim 真实写库 | **PASS** | 真机 Claim 创建 `obj-47d9...`；claims/identity_events 有记录 |
| 真实 VLM 隔离 | **PASS（单帧）** | `vision_results=1`，DeepSeek 真实返回 14 个 Observation；v8 无 mock fallback |
| Mock/Hash 隔离 | **FAIL（旧路径）** | `legacy_api_enabled=false` 时旧 pipeline 仍用 MockDetector/HashEmbedder；多条旧写接口未受 410 保护 |
| 隐私上传授权 | **FAIL（旧路径）** | v8 入口授权检查 PASS；`/api/captures/{id}/cloud-analyze`、`/api/captures/{id}/process` 等未被 middleware 覆盖 |
| 原图默认保留 | **PASS（v8）** | 真机 capture 30043 `original_path=NULL`；旧数据 5,934 张仍保留 |
| 数据迁移完整性 | **PASS（数量）** | 388 old tracks / 1,855 old detections 保留；映射 2,631 条 |
| 迁移失败审计 | **FAIL** | 失败时 `migration_runs` 更新与 `_migrate` 同事务回滚，失败状态不会持久化 |
| 前端主数据源 | **FAIL** | items/unknown/observe/mobile 已 v2；home memory/settings/workbench 仍旧接口/旧语义 |
| 测试 336 项 | **NOT VERIFIED（独立执行）** | 336 tests collected；交付报告称 336 passed；本次只读未执行写测试 |
| 39,883 warnings | **NOT VERIFIED** | 总量有交付记录；未持久化 warning 分类日志；主来源可静态确认 |
| OWLv2/DINOv2 正式启动不加载 | **PASS（v8 正式路径）** | `/api/status` 为 mock/hash；v8 包无旧模型 import |
| OWLv2/DINOv2 仓库/权重移除 | **FAIL/未完成** | 旧代码、配置、权重、测试引用仍在；旧未守卫生效路径可回到旧 pipeline |
| 单帧真机 + 真实 VLM + Claim | **PASS** | capture 30043，7,227.5 ms，14 Observations，0 自动 Object |
| 多帧/多摄像头/长稳/准确率 | **NOT VERIFIED** | 本次只读且没有新抓拍/模型调用 |

**最终判定：**

- v8 的“分层方向”和“单帧闭环”成立；
- 但“可信的身份”“完整的历史回溯”“安全隔离”“最终验收”仍不成立；
- 建议状态：**FAIL（不允许直接发布）**，先修复 P0。

---

## 1. Git 与工作区状态

| 项目 | 实际值 |
|---|---|
| 分支 | `feature/product-identity-autonomy` |
| HEAD | `161125f feat: unify item identity, observations, movement and lifecycle` |
| tracked 修改 | **34 个文件**，`34 files changed, 3777 insertions(+), 725 deletions(-)` |
| untracked | **48 个条目**（含 `findy/refactor/`、`tests/test_v8_*`、`findy_refactor_completion_report.md`、旧证据/品牌/数据集文件） |
| 本次审计新增 | 仅本报告 `docs/reports/findy_v8_independent_acceptance_audit.md` |
| 未执行 | `reset`、`clean`、`checkout`、`commit`、`push`、`merge`、数据库迁移/清理 |

**结论：** Git 工作区保持原样；本报告是唯一新增文件。原 34 个 tracked 修改没有被覆盖或清理。

---

## 2. 实际运行服务、配置、数据库

### 2.1 服务

| 项目 | 实际值 |
|---|---|
| 监听 | `127.0.0.1:8765` |
| 进程 | PID 125780（父）/ 150744（实际监听） |
| 启动命令 | `python -m findy --config .tmp_store\friday_live_v8.yaml serve ...` |
| 架构 | `v8` |
| worker | `RUNNING` |
| capture | `STOPPED`（`auto_observe=false`） |
| 只读 GET | `/api/v2/health` 200；`/api/v2/status` 200（通过 `curl --noproxy`） |

> 备注：本机 `httpx` 在该环境对本地 status 路由出现 502/代理异常；`curl --noproxy '*'` 直接访问返回 200。该现象属于客户端/代理路径，不是 Findy 进程崩溃证据。

### 2.2 实际配置

| 配置 | 值 |
|---|---|
| 运行配置 | `.tmp_store/friday_live_v8.yaml` |
| capture.source | `esp32` |
| capture.auto_observe | `false`（验收期间显式关闭） |
| legacy_api_enabled | `false` |
| vision.primary | 未显式配置 → `Config` 默认 `vlm` |
| v2_cloud_upload_authorized | 未显式配置 → 默认 `false` |
| v2_candidate_threshold | 未显式配置 → 默认 `0.62` |
| privacy.retain_original | 未显式配置 → 默认 `false` |
| `data/vlm_providers.json` | DeepSeek enabled, `deepseek-flash`, base `api.deepseek.com`；key 存在（不输出） |
| `data/vision_runtime.json` | `auto_vlm_enabled=true`（旧运行时开关；不是 v8 上传授权） |

**关键风险：** `data/vision_runtime.json` 的 `auto_vlm_enabled=true` 与实际 v8 `vlm_upload_authorized=false` 语义不同。读者容易误以为自动上传已授权；实际旧自动链路与新 v8 链路使用不同开关。

### 2.3 数据库

| 项目 | 值 |
|---|---|
| 路径 | `D:\Findyy\data\findy.sqlite` |
| 大小 | 69,189,632 bytes |
| `PRAGMA user_version` | `8` |
| 迁移备份 | `data/backups/findy_pre_v8_20261123T051629Z.sqlite` |
| 备份大小 | 66,609,152 bytes |

### 2.4 服务实际状态（curl，只读）

```text
architecture=v8
worker=RUNNING
capture.state=STOPPED
objects=5
pending=362
observations=1869
upload_authorized=false
vision_results=1
vision_jobs=0
```

### 2.5 交付报告与当前实际数据差异

| 项目 | completion report | 当前实际 | 结论 |
|---|---:|---:|---|
| ACTIVE Objects | 5 | 5 | 一致 |
| pending observations | 363 | 362 | **不一致** |
| observations | 1,869 | 1,869 | 一致 |
| identity_candidates | 549 | **569** | **不一致** |
| claims | 5 | **6** | **不一致** |
| identity_events | 5 | **7** | **不一致** |
| object_tracks | 389 | **390** | **不一致** |
| observation_tracks | 1,506 | **1,507** | **不一致** |

**解释：** 当前库在交付报告之后又发生了用户 Claim：
- `claim-e82feb8f856143e1b88f`（2026-11-23T07:43:22Z）把 Observation `obs-325b...` 关联到 `obj-legacy-000387`；
- `object_edited`（07:45:00Z）修改 `obj-47d9...` 名称。
因此差异不是代码必然，而是交付报告未反映后续真实写入。验收报告仍应标记为 **stale**。

---

## 3. 新架构实际调用关系

### 3.1 正常 v8 链路（PASS/部分）

```mermaid
flowchart LR
    A[ESP32/Webcam/Replay/Upload] --> B[V8CaptureEngine]
    B --> C[PrivacyProcessor]
    C --> D[quality + FSRCNN]
    D --> E[(captures)]
    E --> F[V8VisionPipeline]
    F --> G[analyze_vision → DeepSeek]
    G --> H[(vision_results)]
    G --> I[V8ObservationEngine]
    I --> J[(observations)]
    J --> K[ObjectIdentityEngine]
    K --> L[(identity_candidates/claims/events)]
    K --> M[(objects)]
    M --> N[V8MemoryEngine]
    N --> O[(object_moves)]
    O --> P[/api/v2 read models/前端]
```

### 3.2 实际仍存在的旁路（FAIL）

`findy/api.py` 的 middleware 仅拦截以下前缀：

```text
/api/capture
/api/observe
/api/identity/
/api/record/analyze-latest
/api/service/start
/api/observe/pause
```

未覆盖但仍注册的写接口包括：

| 接口 | 行为 | 风险 |
|---|---|---|
| `POST /api/captures/{id}/process` | 旧 continuous 处理队列 | 可绕过 v8 授权/新 pipeline |
| `POST /api/captures/{id}/cloud-analyze` | `vlm_capture.analyze_capture` 直接上传旧 VLM | **绕过 v8 授权、无 vision_results、无 v8 隐私复验** |
| `POST /api/objects` | 旧 `tracks` 建档 | 绕过 v8 Object |
| `PATCH/DELETE /api/objects/{id}` | 旧档案修改/归档 | 旧身份关系 |
| `POST /api/tracks/{id}/label` | 旧改名 | 旧 tracks |
| `POST /api/tracks/merge` | 旧合并 | 旧 tracks |
| `POST /api/links/{id}/confirm|reject` | 旧 pending 确认 | 旧 detections/tracks |
| `PATCH /api/unknown/{id}` | 旧 JSON 命名 | 旧 `unknown_items.json` |
| `POST /api/record/start|stop` | 旧录制 | 写 images/状态 |
| `POST /api/device/connect` | 改运行源 | 改服务状态 |
| `PUT /api/vision/settings` | 写 `vision_runtime.json` | 旧 auto VLM 开关 |
| `POST /api/vlm/providers/{name}` | 写 Provider 文件 | 本地配置写入 |
| `POST /api/history/batches` | HistoryLab 可走旧 VLM | 旧 prompt/上传 |
| `PUT /api/memory/storage` | 写存储额度 | 旧位置记忆 |

**结论：FAIL。** `legacy_api_enabled=false` 只关闭了部分旧入口；`/api/captures/*`、`/api/objects`、`/api/tracks`、`/api/links`、`/api/unknown` 等仍能写旧表/发旧 VLM 请求。

---

## 4. 数据库完整性与数量统计

### 4.1 当前计数

| 表 | 数量 |
|---|---:|
| objects | 389 |
| observations | 1,869 |
| identity_candidates | 569 |
| claims | 6 |
| identity_events | 7 |
| object_tracks | 390 |
| observation_tracks | 1,507 |
| object_moves | 1 |
| vision_results | 1 |
| vision_jobs | 0 |
| migration_runs | 1 |
| legacy_id_map | 2,631 |
| tracks（旧） | 388 |
| detections（旧） | 1,855 |
| captures | 30,043 |

### 4.2 Object 状态

| 状态 | 数量 |
|---|---:|
| ACTIVE | 5 |
| UNCONFIRMED_LEGACY | 377 |
| ARCHIVED | 5 |
| MERGED | 2 |

### 4.3 Observation 状态

| identity_status | 数量 |
|---|---:|
| confirmed | 6 |
| candidate | 12 |
| unresolved | 350 |
| legacy_unverified | 1,501 |

### 4.4 一致性检查结果

| 检查 | 结果 | 数据 |
|---|---|---|
| `objects.object_uid` 空值 | **PASS** | 0 |
| `object_uid` 重复 | **PASS** | 0；389 distinct |
| Observation 指向不存在 Object | **PASS** | 0 |
| Object first/last 指向不存在 Observation | **PASS** | 0 |
| first/last 不是最早/最晚 | **PASS** | 0 |
| Object 无 Observation | **PASS（解释）** | 7；全部为 ARCHIVED/MERGED，不是悬空 |
| Claim 指向不存在 Object/Observation | **PASS** | 0 |
| Claim 与 Observation 的 Object 不一致 | **PASS** | 0 |
| Candidate 指向不存在 Object/Observation | **PASS** | 0 |
| Candidate 同 pending 组合重复 | **PASS** | 0 |
| Observation 同时关联多个 Track | **PASS（当前数据）** | 0 条 observation_tracks 一对多重复；但代码有 stale 风险 |
| Track 与 Observation 的 Object 不一致 | **PASS（当前数据）** | 0；但 split/reassign 代码路径可产生 |
| 同一 capture/category/bbox 重复 Observation | **FAIL（历史）** | 27 组重复，全部是 legacy capture；v8 capture 0 组 |
| 旧 detections 无 track | **PASS** | 0 |
| 旧 tracks 无 detections | **PASS（历史）** | 7；历史归档/验收残留 |

### 4.5 约束/索引评估

| 表 | 关键约束 | 评估 |
|---|---|---|
| objects | object_uid UNIQUE, legacy_track_id UNIQUE | **PASS** |
| objects | first/last_observation_uid 无 FK | **FAIL（约束缺失）** |
| observations | capture_id FK, object_uid FK SET NULL, camera_id FK | **PASS** |
| observations | 无 `(capture_id, local_candidate_id)` 唯一键 | **FAIL（重试可重复）** |
| identity_candidates | observation/object FK；pending 部分唯一索引 | **PASS** |
| claims | observation/object FK；无“同一 observation 只允许一个 active claim”约束 | **FAIL** |
| identity_events | 无 FK | **FAIL（审计引用可悬空）** |
| object_tracks | object/camera FK；legacy_track_id UNIQUE | **PASS** |
| observation_tracks | 复合 PK/FK | **PASS（结构）** |
| object_moves | FK；无唯一去重键 | **FAIL** |
| vision_results | capture FK；无唯一键 | **FAIL（重复调用可重复结果）** |
| vision_jobs | capture_id UNIQUE | **PASS** |
| legacy_id_map | 主键（table,id,version）；无 FK | **FAIL（历史映射可丢失目标）** |

**结论：** 当前数据没有发现悬空引用，但 schema 层仍不能阻止重复 Observation、重复 vision result、悬空 audit 引用和后加 first/last 指针。

---

## 5. Object Identity Engine 风险审计

### 5.1 Claim 是否真创建 Object

**PASS。** 真机 Claim 创建：

```text
claim-011afd4a38174cc5a107
object_uid=obj-47d9b318176d45c1ad24
observation_uid=obs-0e02226ca8444fbaa6ae
claim status=active
event=object_created
```

当前 `claims=6`、`identity_events=7`，存在真实写入。

### 5.2 历史回溯是否包含已归属 Observation

**PASS（代码路径）。** `backfill` 使用 `store.all_observations()`，不是只查 `track_id IS NULL`；已归属项以 `candidate_type='reassign'` 写入，不自动改写。白色鼠标有 17 条 reassign 候选；Object 387 有 20 条 reassign 候选，证明已归属 Observation 确实进入候选。

### 5.3 Reassign 是否只生成候选

**PASS（当前数据）。** 已归属项没有自动改 `observations.object_uid`。当前 `accepted + reassign` 且 Observation 仍属其他 Object 的数量为 0（没有未经确认的静默改写）。

### 5.4 用户接受/拒绝候选是否真实写库

**PASS（代码/部分）。** `accept_candidate` 在一个事务中改 Observation、候选状态、审计事件；`reject_candidate` 写 rejected。当前 `accepted=23`、`rejected=133`、`superseded=4`。

### 5.5 拒绝候选是否会重复推荐

**FAIL（代码路径）。** `V8Store.add_candidate` 只检查 `status='pending'`；`backfill` 没有排除 `identity_status='rejected'`。如果用户拒绝后再次触发 `/api/v2/objects/{uid}/backfill`，同 observation/object/type 的 rejected 候选可以被重新插入为 pending。

当前 DB 查询 `rejected repeated as pending = 0`，因此这是代码路径缺陷，不是当前已发生的数据重复。

### 5.6 Merge / Split / Undo 一致性

**Merge：FAIL**

- `merge_objects` 会把 observations/claims/object_moves/identity_candidates/object_tracks 迁移到 target；
- 但 source `object_uid` 没有 alias 表；source UID 合并后不可解析到 target；
- source 的 first/last 指针仍存在，状态为 MERGED；
- 未把 source 的 `identity_candidates` 中 accepted/rejected 历史重写成 target；
- 事件只在 target 记录 `objects_merged`，源 Object 的详情不再可导航到 target（除非 API 显式查 source）。

**Split：FAIL（关系不一致）**

`findy/refactor/identity.py:664-708` 只更新 `observations.object_uid` 和 source/new summary/event，没有：

- 迁移/删除被拆 Observation 的 `observation_tracks`；
- 把被拆 Observation 的 Track 建到新 Object；
- 更新 `object_moves` 的 object_uid；
- 迁移 `claims`；
- 更新 source/new `object_tracks` 的归属。

因此拆分后，被拆 Observation 仍通过 `observation_tracks` 挂在 source Object 的 Track 上，而 `observations.object_uid` 已属于新 Object。当前 DB 没执行过 split，但代码路径是真实缺陷。

**Undo：FAIL（backfill 不可逆）**

`undo_claim` 只 unassign `claim.observation_uid`，不会撤销该 Claim 触发的 `history_backfill_linked` 自动关联。若 Claim 时 backfill 自动链接了其他 Observation，撤销后这些 Observation 仍留在 Object 上，`remaining>0` 也不会 archive Object。当前 white mouse backfill linked=0，未触发；但这是实际代码能力缺陷。

### 5.7 Claim existing 可重绑已归属 Observation

`claim_existing` 没有拒绝 `observation.object_uid` 非空；`assign_observation` 会把它从原 Object 改到目标 Object。当前没有错误数据，但用户可通过 Claim API 静默重绑已有 Observation，且不生成 reassign 候选，审计语义与 Reassign 重叠。

### 5.8 同类不同物品误合并风险

**FAIL（风险已实现为候选）**。评分权重：

```text
0.35 text + 0.25 color + 0.15 region + 0.10 same_camera + 0.10 bbox + 0.05 time
```

- 旧 Observation 没有 color hist 时 `color=0.5`（中性分）；
- 区域+同相机可提供 0.25；
- 文本使用字符/2-gram，泛化中文描述容易产生 0.7+；
- bbox 可因固定机位重叠而虚高。

因此“只有类别/位置/同相机”也能达到候选门槛。Object 387 的候选是直接证据：手机/键盘/笔记本，`bbox_iou=0`，`text≈0.76`，`color=0.5`，仍被推荐。

### 5.9 20 条候选上限的召回影响

**FAIL。** `backfill` 按 `all_observations()` 的时间顺序遍历，达到 20 就 `break`，不是按分数排序：

- 白色无线鼠标：只读复算 32 条达到当前门槛，实际只写 20 条，**12 条合格 Observation 未进入候选**；
- Object 387：复算 987 条达到门槛，实际只写 20 条，**967 条未进入候选**；
- 由于不是先排序，真正高分候选可能被时间较早的低分候选挤出。Object 387 的 20 条中有 bbox=0 的手机/键盘；而只读复算的高分候选包括充电器、白色充电宝（0.78–0.80），不保证被保留。

**结论：** 20 条上限可接受为“UI 展示上限”，但不能作为 backfill 的候选生成上限；正确做法是先全量评分、排序、再截断/分页。

---

## 6. 白色无线鼠标 Claim 候选证据分析

### 6.1 当前事实

- Object：`obj-47d9b318176d45c1ad24`
- Claim：`claim-011afd4a38174cc5a107`
- Candidate 总数：**20**
  - `existing_object`：**3**
  - `reassign`：**17**
- 所有候选目标都是白色鼠标 Object；3 条 existing 的 Observation 当前 `object_uid=NULL`；17 条 reassign 已属于其他旧 Object。

### 6.2 3 条 existing 候选

| Observation | 类别 | score | 文本 | bbox IoU | 颜色 | 当前归属 |
|---|---|---:|---:|---:|---:|---|
| obs-legacy-000701 | 鼠标 | 0.6531 | 0.5373 | 0.5000 | 0.5（无旧 hist） | 无 |
| obs-legacy-000736 | 鼠标 | 0.6452 | 0.5075 | 0.5258 | 0.5 | 无 |
| obs-legacy-001042 | 鼠标 | 0.6347 | 0.4776 | 0.5258 | 0.5 | 无 |

**证据质量：**

- 都只有“鼠标 + 同区域 + 同相机 + bbox 重叠”；
- 颜色是默认中性 0.5，不是实际颜色相似；
- 没有个体级视觉特征（v8 没有 DINO/其他 embedding）；
- 不能证明是同一只鼠标，仍属于候选级证据，不能自动合并。当前未自动合并，这一点是 PASS。

### 6.3 17 条 reassign 候选

代表样本：

| Observation | score | 文本 | bbox IoU | 当前 Object |
|---|---:|---:|---:|---|
| obs-legacy-000409 | 0.6977 | 0.5538 | 0.8889 | obj-legacy-000176 |
| obs-legacy-000450 | 0.6961 | 0.5625 | 0.8421 | obj-legacy-000040 |
| obs-legacy-000464 | 0.6897 | 0.5625 | 0.7778 | obj-legacy-000040 |

- 全部是“鼠标”，但来自不同旧 Object；
- 没有实际个体外观特征；
- 仅因固定机位/同区域/bbox 重叠与类别相同被推荐；
- 未自动改关系，符合“reassign 只候选”的设计，但证据质量仍不足以让系统自动判断。

### 6.4 召回与截断

只读复算（同一评分/门槛/证据 gate，不写库）：

```text
white mouse eligible candidates = 32
stored candidates = 20
missed = 12
```

其中包含分数可能高于已存候选的记录。由于 `backfill` 按时间顺序而非分数顺序，**截断会同时造成漏检和低分优先**。

### 6.5 另一个更严重的 Claim：Object 387

当前数据库在交付报告之后新增：

```text
claim-e82feb8f856143e1b88f
observation=obs-325b58fdf151431ba486 (未知物品-红色包装, confidence=0.7)
object=obj-legacy-000387
user_name=ESP32开发板盒子
created_at=2026-11-23T07:43:22Z
```

该 Object 原有 Observation 是“白色充电宝”，现在同时包含“未知物品-红色包装”。这不是 VLM 自动合并，而是用户 Claim 到已有 Object；但 Candidate 生成随之产生大量无关推荐：

- 20 条 reassign 候选，另有 7 条 `existing_object` pending 候选、2 条 superseded；
- 类别包括 `手机`、`键盘`、`笔记本电脑`；
- `bbox_iou=0`；
- `text≈0.76`，`color=0.5`，`region=1.0`，`same_camera=1.0`；
- 例如 `obs-legacy-000006`（手机）score=0.65797，bbox=0，仍被推荐。

**结论：** 当前评分把“文本+区域+同相机”当成了足够的个体证据；这会让用户在 Claim 后看到大量错误候选。不是“候选越多越好”，而是证据质量不足。

---

## 7. Mock / 真实 VLM 隔离检查

### 7.1 正式环境

- `data/vlm_providers.json`：DeepSeek enabled，`deepseek-flash`，api_key 存在；
- `vision_results`：1 条真实结果，provider=`deepseek`，model_id=`deepseek-flash`，prompt=`findy_desk_vision_v2.0`，status=ok，latency=7,227.5 ms；
- `vision_results.model_version`：**NULL**；
- `vision_jobs`：**0 条**；真机手动 capture 走同步路径，没有 job 行。

### 7.2 v8 是否有 mock fallback

**PASS（v8 本身）。** `V8VisionPipeline.vision_callable` 默认 `analyze_vision`；fake provider 只能由测试/依赖注入传入，不在配置中自动回退。Provider 缺失时返回 config error，不返回 mock 检测。

### 7.3 旧路径的 mock/hash 泄漏

**FAIL。** `create_app` 在 `legacy_api_enabled=false` 时仍构造：

```text
MockDetector(catalog, [])
HashEmbedder()
```

见 `findy/api.py:197-201`。这些对象保留给旧 pipeline。由于旧写接口未完整 410（见第 3 节），调用旧 API 仍可能得到 mock/hash 结果，形成“正式配置下的模拟结果”。

### 7.4 前端能否区分真实/模拟/Replay

- Capture 有 `source_kind`，Replay 能显示；
- `vision_results` 没有 `is_simulated`、`mode`、`source_kind` 字段；
- 前端只看到 capture source，不看到 vision result 的 mock 标记；
- 旧 API 返回的 mock 结果没有统一标记。

**结论：FAIL。** Replay 来源可区分；模拟 VLM/真实 VLM 在结果级不可区分。

### 7.5 未授权是否可能上传

- v8 `process_capture` 检查 `captures.vlm_upload_authorized`，未授权返回 skipped；真机 capture 30042 为 `vlm_upload_authorized=0`、`processing_status=v2_captured`，未产生 Observation；
- 但旧 `/api/captures/{id}/cloud-analyze` 不检查该字段；`/api/captures/{id}/process` 走旧路径；`HistoryLab` 也不检查 v8 授权；
- v8 检查只在开始时，配置撤销后正在跑的 capture 不会重新检查。

**结论：v8 路径 PASS；全系统 FAIL。**

---

## 8. Capture 与隐私链路

### 8.1 入口枚举

| 入口 | 隐私门 | 授权 | 观察 |
|---|---|---|---|
| `/api/v2/captures`（ESP32/manual） | `V8CaptureEngine` → `PrivacyProcessor` | capture 行 `vlm_upload_authorized` | PASS |
| `/api/v2/captures/upload`（upload/android） | 同 v8 Capture | 表单 `authorize_cloud` | PASS |
| 自动 V8 采集 | 同 v8 Capture | 默认 false → skip | PASS（但 auto_observe=false） |
| 旧 `/api/capture`、`/api/observe` | 410 当 legacy=false | n/a | PASS（受保护） |
| 旧 `/api/captures/{id}/cloud-analyze` | 只在 privacy_status != passed 时现场补门；passed 直接使用 | **无 v8 授权检查** | **FAIL** |
| 旧 `/api/captures/{id}/process` | 旧 continuous 路径 | **无 v8 授权检查** | **FAIL** |
| HistoryLab `/api/history/batches` | 隐私 + 超分；无增强后复验 | 旧 route，无 v8 授权 | **FAIL/部分** |
| `/api/record/analyze-latest` | 410 当 legacy=false | n/a | PASS |

### 8.2 真实证据

capture 30043：

```text
source_kind=esp32
privacy_status=passed
original_path=NULL
privacy_json: yolo_laptop_screen + static_masks, passed=true
vlm_upload_authorized=1
```

**PASS：v8 新链路确实没有长期保留未打码原图，且真实抓拍通过了隐私门。**

### 8.3 旧原图

`data/originals` 仍有 **5,934 张**历史未打码图（旧链路 `store_original=true`），本次没有清理。它们不属于 v8 新 capture，但仍是隐私面。

### 8.4 失败重试与授权失效

`V8VisionPipeline` 在开始检查一次 `vlm_upload_authorized`；worker 重试不会重新读取授权状态。若用户在 processing 期间撤销授权，已在队列中的 capture 仍可能上传。**FAIL（代码路径）。**

---

## 9. 数据迁移安全性

### 9.1 实际迁移结果

| 项目 | 值 |
|---|---|
| migration | `v8.0`, status=done |
| legacy tracks | 388 |
| objects active（迁移时） | 4 |
| objects unconfirmed legacy | 377 |
| legacy detections | 1,855 |
| observations（迁移） | 1,855 |
| object_tracks | 388 |
| observation_tracks | 1,505 |
| legacy pending | 506 |
| claims created | 4 |
| legacy memory events | 1 |
| legacy_id_map 总数 | 2,631（388 tracks + 388 track_as_tracks + 1,855 detections） |

### 9.2 完整性

- 旧 `tracks` 388 / `detections` 1,855 **仍然存在**；
- 旧 ID → 新 UID 映射存在；
- 旧未确认 Track → `UNCONFIRMED_LEGACY`，**没有**被标为 ACTIVE；
- 旧 archived/merged → ARCHIVED/MERGED；
- 旧 `pending_links` → 506 candidates；
- 旧 `memory_events` → 1 object_move；
- 迁移重复执行返回 skipped（idempotent）；
- 迁移后新真机 capture + Claim 正常追加。

**迁移数量、旧数据保留、幂等性：PASS。**

**迁移失败审计/部分边界：FAIL（见 9.3）。**

### 9.3 失败恢复缺陷

`findy/refactor/migrate.py:59-77`：

- `migration_runs` 插入 running；
- `_migrate` 抛异常时，`UPDATE migration_runs SET status='failed'` 仍在同一个 `db.connect()` 事务中；
- 异常向上抛出，context manager 回滚整个事务，**失败记录不会持久化**；
- 进程崩溃/kill 同样可能没有 failed 记录。

因此“迁移失败恢复能力/审计”是 **FAIL**。成功迁移不受影响。

### 9.4 旧重复 Observation

27 组 `same capture + category + bbox` 重复全部来自 legacy capture；v8 capture 为 0。说明旧数据重复被原样保留，没有 dedup。若业务要求“一个目标一条 Observation”，历史迁移需要标记/去重策略；当前没有。

---

## 10. 测试质量与 39,883 warnings

### 10.1 当前可证明的测试事实

- `pytest --collect-only`：**336 tests collected**；
- 交付报告称 **336 passed**；本次只读审计未执行测试（避免创建测试临时数据/改变运行状态）；
- 新增 v8 测试覆盖：
  - Capture/Privacy、Vision Schema、Observation、Claim/backfill、merge/split/undo、迁移幂等、无 OWL/DINO import；
  - HTTP fake VLM 场景 A/B/D；
- 真实 VLM 只做过 1 次手工单帧调用，**不在 pytest 内**；
- 真实生产迁移做的是手工执行，pytest 中的迁移测试是合成旧库。

### 10.2 测试质量判断

| 项目 | 结论 | 说明 |
|---|---|---|
| 单元测试 vs 真实 E2E | **FAIL** | fake provider 测试证明管线结构，不证明真实模型输出 |
| Fake Provider 是否能证明真实 VLM | **FAIL** | 真实模型只在单帧手工验证；多帧/异常/格式漂移未测 |
| Mock DB 是否能证明真实迁移 | **FAIL** | 合成迁移测试 PASS；生产迁移手工验证 PASS，但没有自动化 |
| Merge/Split/Undo 失败/异常 | **FAIL** | 没有事务中断、split track、undo backfill 的测试 |
| 候选上限/截断 | **FAIL** | 没有测试 20 条上限；实际已暴露 32→20、987→20 |
| 旧 API 410 完整性 | **FAIL** | 没有覆盖未守卫生效路径的测试 |
| 重复/仅状态码弱测试 | **FAIL** | 部分测试只查 status_code/长度；真实证据不足 |
| 真实设备验收 | **PASS（单帧）/ NOT VERIFIED（多帧）** | capture 30043 单帧；没有长稳/多场景 |

### 10.3 39,883 warnings 分析

**总量：** 交付测试运行记录为 **39,883 warnings**。

**精确按代码分类：NOT VERIFIED。** 当前没有持久化 warning 分类日志；独立审计禁止重跑会创建测试数据的测试，因此不能在本次审计中给出精确的分组数字。

代码/运行日志中可确认的主要来源：

| 来源 | 典型位置 | 严重性 | 说明 |
|---|---|---|---|
| `asyncio.iscoroutinefunction` Deprecation | `starlette/_utils.py:39`、`fastapi/routing.py:233` | 低 | 随 TestClient/async 路由大量重复；是总数主体 |
| FastAPI `on_event` Deprecation | `findy/api.py` startup/shutdown | 低 | 每个 TestClient/app 生命周期出现 |
| Pillow `mode` Deprecation | `tests/test_quality.py:37` | 低 | 实测单条 |
| 其他 | 未持久化 | 未知 | 不能伪造具体数量 |

**处理建议：** 升级 Starlette/FastAPI 到移除弃用 API 的版本，迁移 `on_event` 到 lifespan，更新 Pillow 测试；不建议用 `filterwarnings` 静默全部警告。它们目前不是数据正确性证据，但会掩盖真正的新警告。

---

## 11. 前端 API 契约检查

| 页面/能力 | 实际数据源 | 结论 |
|---|---|---|
| 首页 `/` | `/api/v2/summary/today`；长期记忆仍 `/api/memory/events/long-term`；状态 `/api/status` | **FAIL**：首页统计 v2；长期记忆仍旧 |
| 最近观察 `/observe` | `/api/v2/captures`、`/api/v2/observe-items`；`/api/observe/items` 作为 fallback | **FAIL**：v2 失败会静默读旧数据，界面不提示“降级到旧数据” |
| 我的物品 `/items` | `/api/v2/objects`；详情 `/api/v2/objects/{uid}`；rename/archive v2 | **PASS** |
| 待确认 `/unknown` | `/api/v2/pending`；Claim `/api/v2/observations/{uid}/claim`；Undo `/api/v2/claims/{uid}/undo` | **PASS**（但候选目标可能是不可接受的 UNCONFIRMED_LEGACY） |
| 物品详情 | v2 object detail/timeline；旧 user_log form 隐藏 | **FAIL（展示可用，但 v8 日志缺失）** |
| 时间线 | `/api/v2/objects/{uid}/timeline` | **PASS** |
| 设置 | `/api/v2/service/status|pause|resume`；但存储额度仍 `/api/memory/storage`，旧 position memory | **FAIL** |
| 手机上传 `/mobile` | `/api/v2/captures/upload` | **PASS** |
| 物品日志 `/logs` | `/api/logs/stream`（旧读接口，后端已补 v8 identity_events） | **FAIL** |
| 工作台 `/workbench` | `/api/capture`、`/api/captures`、`/api/objects`、`/api/query`、`/api/acceptance` | **FAIL**：v8 配置下 `/api/capture` 410，工作台无法采集 |

### 11.1 具体前端问题

1. **首页 latest_items 重复 Object：** `/api/v2/summary/today` 的 SQL 直接取 Observations，未按 Object 去重。当前 `obj-legacy-000387` 因有两个 Observation，在 `latest_items` 中出现两次：一次显示 `label=ESP32开发板盒子 / class_zh=未知物品-红色包装`，一次显示 `label=ESP32开发板盒子 / class_zh=白色充电宝`；同一 Object 的展示类别不一致。
2. **`/observe` fallback：** `loadObserveItems` 在 v2 失败时调用 `/api/observe/items`，不显示降级状态；用户在 v8 页面可能看到旧数据。
3. **Home long-term memory** 仍读 `memory_events`，不读 `object_moves`；v8 新对象移动不出现。
4. **Settings storage** 仍读 `position_samples`，v8 不写位置样本；显示的是历史旧统计。
5. **Workbench** 全旧 API；v8 下 capture 410。 
6. **无 Merge/Split/Reassign UI**：API 有，但“我的物品”没有合并/拆分/重新归属入口；用户无法从 UI 完成这些身份纠错。
7. **Claim 后缓存**：未知页 Claim 后重新加载；Items 页要等 6 秒轮询或刷新；跨页面没有事件失效机制。
8. **错误状态**：多数 fetch 有 catch/toast；但 fallback 会掩盖 v2 错误。 
9. **Observation 显示为 Object**：Items 只列 ACTIVE Object，Pending 列 Observation；这一点 PASS。
10. **Replay 标识**：capture source badge 显示 Replay；PASS。

---

## 12. OWLv2 / DINOv2 残留引用清单

### 12.1 v8 正式路径

**PASS。** `findy/refactor/*` 无 `findy.detector`/`findy.embedder`/`findy.pipeline` import；正常 v8 启动：

- `/api/status` detector=`mock`, loaded=true；
- embedder=`hash`, dim=64；
- 没有 OWLv2/DINOv2 权重加载。

### 12.2 残留代码

| 位置 | 残留 |
|---|---|
| `findy/api.py` | import `Owlv2Detector`；legacy 分支可实例化 |
| `findy/detector.py` | 完整 OWLv2 实现 |
| `findy/embedder.py` | 完整 DINOv2 实现 |
| `findy/pipeline.py` | 旧 pipeline |
| `findy/continuous.py` | 旧持续观察/处理 |
| `findy/vlm_identity.py` | 旧 VLM + DINO 身份 |
| `findy/identity.py` | 旧身份服务 |
| `findy/config.py` | OWLv2/DINOv2 默认字段 |
| `findy/config/findy.yaml` | `models/owlv2-base`、`models/dinov2-small` |
| `models/owlv2-base` | 620MB 权重仍在 |
| `models/dinov2-small` | 88MB 权重仍在 |
| `models/hf` | HF 缓存仍在 |
| `tests/test_continuous_vlm.py` | DINO/Hash 视图断言 |
| `findy/vlm_identity.py:9` | “DINOv2 不参与”的注释与旧实现并存 |

### 12.3 关键残留风险

- `legacy_api_enabled` 默认在 `Config` 为 **True**（`findy/config.py:146`），虽然实际运行配置为 false；
- 旧未守卫接口可进入旧 pipeline，进而 lazy load OWL/DINO（只要权重存在、依赖安装）；
- requirements 已移除 torch/transformers；如果 legacy 仍被打开，旧模型路径会因缺依赖失败，形成“看似兼容、实际不可用”的状态；
- 旧权重未删除，与“彻底退役”验收不一致。

**结论：v8 新链路退役 PASS；仓库级彻底退役 FAIL/未完成。**

---

## 13. 尚未验证的真实场景

以下均 **NOT VERIFIED**（本次只读，没有执行抓拍/外部模型/写测试）：

1. 多帧真实 VLM 稳定性、bundle 格式漂移、confidence 校准。
2. 同一物品三次出现、用户确认后历史关联的真实设备场景。
3. 两个外观相似但实际不同物品的真实区分。
4. 双摄像头/跨设备身份隔离。
5. Claim 后自动 backfill 的真实结果（只有单帧 white mouse，backfill linked=0）。
6. Merge/Split/Reassign/Undo 的真实用户流程（当前 DB 没有 split/reassign）。
7. 24h 连续观察/队列/重试/崩溃恢复。
8. 旧模型权重物理删除后旧路径行为。
9. 浏览器交互（点击 Claim/合并/拆分/Undo）；只做了静态/代码检查。
10. 39,883 warnings 的精确按代码分组；无持久化 warning 日志，且不允许重跑测试。
11. 生产迁移失败注入/崩溃恢复；没有实际执行。
12. 旧 API 410 完整性；本次没有触发写请求。

---

## 14. 按严重性排序的问题清单

### P0 — 影响核心数据正确性/安全边界

#### P0-1 旧写 API 未完整隔离，存在隐私/VLM 旁路

- **现象：** `legacy_api_enabled=false` 时 middleware 只拦 6 个前缀；`/api/captures/{id}/cloud-analyze`、`/api/captures/{id}/process`、`/api/objects`、`/api/tracks`、`/api/links`、`/api/unknown`、`/api/record`、`/api/history/batches` 等仍可写/调用旧 VLM。
- **根因：** 以“路径前缀列表”实现兼容关闭，路由集合变化后未维护完整清单。
- **证据：** `findy/api.py:258-279`；路由 764、784、1263、1336、1384、1533、1540、2001、2045、1071、1174、2362、2558、602、542、1676。
- **影响：** 无 v8 授权上传、无 `vision_results`、旧 prompt/旧身份写入、Mock/Hash 泄漏。
- **建议：** 在应用层用 allowlist 关闭旧写路由，或让旧路由全部返回 410；不能依赖前缀黑名单。

#### P0-2 v8 处理非幂等，重试可重复 Observation/vision result

- **现象：** `/api/v2/captures/{id}/process` 无“已处理”检查；`V8VisionPipeline.process_capture` 每次重新写 `vision_results`；`V8ObservationEngine.create_many` 每条 Observation 单独事务，`observations` 无 `(capture_id, candidate_local_id)` 唯一键。
- **根因：** 没有 frame-level Unit of Work/幂等键。
- **证据：** `findy/refactor/pipeline.py:45-153`；`observations.py:38-122`；schema `observations` 只有 `observation_uid` 唯一。
- **影响：** 重试/重复点击/worker 重启可重复 Observation、重复 vision result；部分写入留下半帧。
- **建议：** 增加 capture-level 处理状态/幂等键；观察批量事务；重复处理直接返回已有结果。

#### P0-3 350 条 pending 候选目标不可执行

- **现象：** `identity_candidates` pending 409 条；其中 **350 条**目标 Object 状态是 `UNCONFIRMED_LEGACY`；`accept_candidate` 要求目标 `status=ACTIVE`，会返回 409；`claim_existing` 同样要求 ACTIVE。
- **根因：** 迁移创建了 legacy Object，但候选生成/接受 API 未区分“历史未确认目标”。
- **证据：** `identity.py:392`、`:604`；当前 SQL `candidate object status = UNCONFIRMED_LEGACY 350`。
- **影响：** 待确认页展示 350 个不可用候选；用户无法通过候选确认历史身份。
- **建议：** 在候选生成时排除不可接受的 Object，或允许“确认 legacy Object”作为显式提升流程；UI 明确禁止/解释。

#### P0-4 20 条上限按时间截断，证据 gate 不足

- **现象：** `backfill` 按时间顺序遍历，20 条后 `break`，不是按 score 排序；白色鼠标 32 条合格只存 20；Object 387 987 条合格只存 20；Object 387 的 20 条含 bbox=0 的手机/键盘/笔记本。
- **根因：** `max_candidates=20` 直接限制生成；`_score` 允许文本+区域+同相机单独通过。
- **证据：** `identity.py:480-544`；只读复算结果；Object 387 候选样本。
- **影响：** 漏检真实历史、优先保留低分候选、用户看到错误候选。
- **建议：** 全量评分后排序；UI 截断而非生成截断；证据 gate 要求至少一个个体级证据（actual color/hist、bbox、多帧外观），不能只看类别/区域/同相机。

#### P0-5 Split/Reassign/Undo 破坏 Track/身份一致性

- **现象：**
  - Split 只改 `observations.object_uid`，不改 `observation_tracks`；
  - Reassign `assign_observation` 只插入新 `observation_tracks`，不删除旧；
  - Undo 只 unassign Claim 的当前 Observation，不回滚 backfill 自动链接。
- **根因：** 身份关系写在 observations，但 Track 关联/回溯事件没有统一的迁移函数。
- **证据：** `store.py:275-307`、`identity.py:664-708`、`:567-596`、`:597-628`。
- **影响：** 拆分后 Observation 仍挂在源 Object 的 Track；重新归属后一条 Observation 可能有两个 Track；撤销 Claim 后 Object 仍保留自动链接的历史。
- **建议：** 所有身份变更通过单一 `move_observation()`，同步 obs.object_uid、observation_tracks、claims、moves、events；Undo 记录 claim 的 backfill links 并反向处理。

#### P0-6 迁移失败状态不会持久化

- **现象：** `_migrate` 异常时 failed 更新与迁移在同一个事务，异常回滚也回滚 failed 记录。
- **根因：** 失败审计写入使用同一连接/事务。
- **证据：** `migrate.py:59-77`。
- **影响：** 迁移失败/崩溃后 `migration_runs` 可能没有 failed 证据，恢复审计不完整。
- **建议：** 失败记录用独立连接/自动提交写入；迁移主体单独事务；记录 phase/最后成功步骤。

### P1

#### P1-1 Claim existing 可静默重绑已归属 Observation
`claim_existing` 不拒绝 `object_uid` 非空；应改走 reassign 候选/显式 split。证据 `identity.py:597-628`。

#### P1-2 Reject 后可再次推荐
`add_candidate` 只查 pending；backfill 不排除 rejected。当前无重复，但代码路径存在。`store.py:358-...`、`identity.py:470-544`。

#### P1-3 真实报告数量已过期
交付报告 5 claims/549 candidates/363 pending；实际 6/569/362。Post-report Claim/编辑导致。应把报告状态改为时间快照或重新生成。

#### P1-4 `vision_results.model_version` NULL；`vision_jobs` 0
真实 VLM 证据仍不完整；sync 路径没有 job row。`pipeline.py:82-95`。

#### P1-5 27 组旧 Observation 重复
legacy capture 同 capture/category/bbox 重复；v8 当前 0。迁移保留，canonical 表无唯一约束。

#### P1-6 前端 workbench / home memory / settings 仍旧
Workbench `/api/capture` 410；home long-term 旧 `memory_events`；settings 旧 position memory；`/observe` 有旧 fallback。
证据 `web/static/workbench.js`、`web/static/app.js:3163,3911,3421`。

#### P1-7 首页 latest_items 重复 Object
`/api/v2/summary/today` 未按 object 去重；`obj-legacy-000387` 出现两次。证据 live summary 输出。

#### P1-8 真实 VLM 只有单帧，颜色/bbox 证据质量差
真实 white mouse 的 crop 颜色统计与类别不符；候选 color=0.5 默认。多帧/bbox 校准未验证。

### P2

- `objects` first/last、identity_events、legacy_id_map 缺 FK；数据库约束不足。
- `observations` 无 `(capture_id, local id)` 唯一；vision_results 无唯一。
- `object_moves` 无去重键。
- `objects_no_obs` 7 是 archived/merged，非 orphan；建议显式 UI/审计区分。
- `object_tracks` 7 无 Observation，全部历史 archived/merged；非当前故障。
- 没有 v8 ObjectLog；旧 user_logs 与新 Object 不统一。
- 前端无 Merge/Split/Reassign UI。
- `unknown.js` 撤销只在内存 `lastClaimId`，刷新丢失。
- `Config` 默认 `legacy_api_enabled=True`，容易误开旧路径。
- `vision_runtime.auto_vlm_enabled=true` 与 v8 auth=false 语义混淆。
- 39,883 warnings 未治理；低严重性，但掩盖新警告。
- 旧模型权重/代码未删除；与“彻底退役”不一致。

### P3

- 旧 `unknown_items.json`、旧 `/api/unknown`、旧 records 仍存在。
- `app.js` 含 dead old functions (`loadSearchBase`, `loadLongObserve`, `loadDuplicateCandidates`)。
- `README`/completion report 与当前实现/数据存在漂移。
- `findy/vlm_identity.py` 注释“DINO 不参与”与旧实现共存。

---

## 15. 最终验收建议

**不建议直接把 v8 标记为最终验收通过。** 建议状态：

```text
FINAL ACCEPTANCE: FAIL
- 单帧真机 capture 30043 + 真实 VLM 14 obs + Claim：PASS
- v8 Object/Observation 分层：PASS
- 迁移数量/旧数据保留/幂等：PASS
- 旧 API 隔离、候选可执行、回溯召回、Track 一致性、处理幂等、迁移失败审计：FAIL
- 多帧/多摄像头/长稳/真实 VLM 准确率：NOT VERIFIED
```

修复优先级：

1. 关闭所有未守卫旧写/VLM 路由（P0-1）。
2. 修复 v8 处理幂等与 frame transaction（P0-2）。
3. 处理 350 个 legacy 不可执行候选（P0-3）。
4. 重构 backfill：全量评分、排序、证据 gate、分页；不要用 20 条生成截断（P0-4）。
5. 统一身份变更函数，修复 split/reassign/undo 的 Track/backfill 关系（P0-5）。
6. 修复迁移失败审计（P0-6）。
7. 再补多帧真机、双摄像头、合并/拆分/撤销、失败恢复、旧 API 410 的端到端测试。

**完成上述修复并重新验收前，不应认为 Findy v8 已具备“可信观察、稳定身份、可追溯历史、安全隐私、可靠前端”的最终状态。**

---

## 16. 审计证据边界

- 本次没有修改任何源代码、配置、数据库、依赖；没有提交/推送/合并；没有删除旧模型/权重/缓存。
- 本次没有执行新的真实设备抓拍、没有调用外部 VLM、没有写测试。
- 本次读取的数据库均为 `mode=ro`；只读 HTTP GET 使用 `curl --noproxy '*'`。
- 本报告新增 `docs/reports/findy_v8_independent_acceptance_audit.md` 是唯一新增文件。
- 报告中的当前数字是 2026-11-23 审计时快照；服务在 `auto_observe=false` 下运行，但外部用户/其他进程仍可能写入，复核时需重新查询。
