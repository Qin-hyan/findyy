# Findy 产品级整改报告

- 日期：2026-11-23（Asia/Shanghai）
- 分支：`feature/product-identity-autonomy`
- 基线：`dev/esp32-mainline` @ `161125f`
- 工作方式：保留工作区既有未提交修改，在新分支上增量整改；未 commit、未 push、未合并 main
- 运行地址：`http://127.0.0.1:8765`
- 真实设备：ESP32-S3-EYE，`http://10.156.185.63`，当前在线

---

## 0. 结论摘要

三项整改均已完成代码与本地链路实现，真实设备在线验证通过；仍有三项只能标记为 NOT VERIFIED：

1. 物品身份认领已从“只改 JSON 显示名”改为真实写入 `tracks` / `detections` / `pending_links` / `track_views`，并支持历史观察回溯、撤销和拆分。
2. VLM 主链路已真正写入 DINOv2 外观特征，身份候选不再被同名类别锁死；真实连续观察中出现 14 个检测、10 个 matched、4 个 pending、0 个误新建。
3. 超分链路已统一到 VLM 识别与展示；原图保留。真实 A/B/C 对照实验显示超分对 OWLv2 没有有效召回提升，因此没有把超分强塞进 OWLv2 主检测；VLM 质量收益仍未验证。
4. 自动观察已实现：服务启动、摄像头在线后自动进入观察；暂停后不再采集，恢复后继续；回放源不冒充真实自动观察。

最终全量测试：**362 passed**。

---

## 1. 现状问题与真实根因

### 1.1 待确认物品确认后，其他记录不跟随

**真实根因**：`/api/unknown` 用的是旧的独立 JSON 候选系统，不是数据库身份系统。

- 扫描来源：`data/long_observe/cloud/**/*.json`
- 候选 ID：`sha1(category + 粗粒度 bbox)`，见 `findy/unknowns.py`
- 修改动作：`PATCH /api/unknown/{candidate_id}` 只写 `data/unknown_items.json` 的 `name/log`
- 不写 `tracks.label`，不改 `detections.track_id`，不改 `pending_links`
- 因此“确认”只改变一个 JSON 覆盖值，其他拍摄记录仍是原类别，也不会进入 Object ID 历史。

这是本次优先级最高的问题，旧页面和数据库身份链路完全分离。

### 1.2 同一物品被重复建档

**真实根因**：VLM 身份路径没有外观 embedding。

- `findy/vlm_identity.py` 旧逻辑将 `embedding` 写成 `b""`，新建 `tracks.prototype` 写零向量
- 身份匹配只使用 VLM 文本、颜色、区域、时间、IoU
- 候选池只取同名类别/少量手工 class group
- VLM 的 category 会随角度、遮挡、描述变化；“盒子”/“米色纸盒”/“白色小包装盒”被当成不同类别，反复新建
- 数据库现场核对：旧库中大量 pending 的 detection embedding 长度为 0，无法做 DINO 重识别

### 1.3 超分“看起来有、实际没进识别”

审计结论分两段：

- 自动处理 worker 中确实调用了 `enhance_if_needed()`，并把增强图送 VLM；这部分有效。
- 手动 `/api/capture/vlm` 直接读取 `file_path` 原图送 VLM，没有经过超分；待确认详情也显示原图/原图裁剪，导致“图片模糊”。
- 超分输出没有进入 OWLv2 本地检测；旧链路是 VLM 主识别，OWLv2 可选且独立。
- 原图通过 `original_path` 保留，这点没有丢失。

### 1.4 自动观察没有真正自动

- `_startup()` 只恢复任务展示和 processing worker，不启动采集
- 普通页面要求点击“开始自动采集”
- 没有持久化“用户暂停”状态
- 设备离线、线程异常、Replay 与真机状态没有统一到家首页
- `capture_tasks` 旧状态在硬重启后会显示 ERROR，但首页并不使用这套状态

---

## 2. 架构修改

### 2.1 三个概念的落点（复用现有模型，没有新建重复身份体系）

| 概念 | 现有落点 | 说明 |
|---|---|---|
| Category | `object_classes.id` / `detections.class_id` | 类别，不等于唯一物品 |
| Object ID | `tracks.id` + `tracks.object_uid` | 稳定身份；名称改 `label`，ID 不变 |
| Observation | `detections` | `track_id=NULL` 表示未归属；含 capture、bbox、置信度、region、embedding、link 状态 |
| 待确认 | `pending_links` + `link_candidates` | 不改造成第二套 Object 表 |
| 历史身份证据 | `track_views` | 多视角 DINOv2 向量 |
| 审计 | `track_events` | claim / backfill / undo / split / merge 全部留痕 |

未新增身份表；`schema.sql` 的 v7 结构已包含所需字段，本次主要是修复调用链和补齐缺失数据。

### 2.2 认领流程

新增 `findy/identity.py`：

`POST /api/identity/claim`

1. 读取 `pending_link_id` 或 `detection_id`；
2. 如果用户选择已有 Object ID，则把当前 observation 挂到该 `tracks.id`，可选改名；
3. 否则创建新的 `tracks` 行，生成永久 `object_uid`，写入用户名称；
4. 将当前 `detections.track_id` 写入 Object ID；
5. 将 `pending_links` 置为 confirmed；
6. 写入 `track_views`、更新原型和首次证据；
7. 执行历史回溯；
8. 更新位置记忆；
9. 写 `identity_claim` 审计事件；
10. 后续 VLM 识别优先走已有 `tracks` 候选池。

### 2.3 历史观察回溯

`IdentityService.backfill()`：

- 候选：所有 `track_id IS NULL AND length(embedding)>0` 的 observation；
- 排除与目标 Object ID 在同一 capture 中共现的观测（同一帧的两个框不可能是同一物品）；
- 计算外观相似度：主原型 + 多视角 `track_views` 的最大余弦；
- 加权：`0.82 * 外观 + 0.13 * 颜色 + 0.05 * 区域`
- 自动关联条件：
  - 综合分 `>= history_auto_score`（0.86）
  - 外观 `>= history_auto_embedding`（0.84）
  - 与第二候选的 margin `>= 0.04`
- 中置信度只返回候选，不自动关联；
- 高置信度才写 `track_id`，并把原 pending 置 confirmed；
- 每次回溯写 `identity_backfill` 审计事件。

真实数据校准（截至整改时）：

- 现场 50 条有 embedding 的 pending，外观最高相似度中位数 0.735，P90 0.889；
- 同类真实重复样本（笔记本电脑 54/37/61）外观相似度 0.968–0.969；
- 两个相似但不同的物品会因 margin 不足保留为 pending，不自动合并。

### 2.4 撤销与拆分

- `POST /api/identity/claims/{claim_id}/undo`
  - 读取 claim 事件里的 `links`
  - 将 observation 重新置空 `track_id`
  - 恢复对应 pending 为 pending
  - 删除该 observation 的位置样本与移动事件
  - 若新建 Object ID 已无观测，则 archive
  - 写 `identity_claim_undone`
- `POST /api/identity/objects/{object_id}/split`
  - 把选中的 observation 移到新的 Object ID
  - 同步 `track_views`、`position_samples`、`memory_events`
  - 重算源/目标原型；源为空则 archive
  - 写 `split` 审计事件

### 2.5 VLM 身份链路修复

`findy/vlm_identity.py`：

- 对每个检测 crop 真正调用 `pipeline.embedder.embed()`，写入 detections 和 tracks；
- 候选池从“同名类别”扩为全部 active Object ID；
- 跨类别不硬切，仅乘 `matching.cross_class_factor`（0.92）降权；
- 打分改为 DINO 外观主导：`0.30 文本 + 0.40 外观 + 0.10 颜色 + 0.08 区域 + 0.07 时间 + 0.05 IoU`；
- 多视角视图参与最大相似度；
- 匹配后更新原型、最近视觉描述、多视角样本。

真实效果（capture `#24219`，14 个 VLM 检测）：

- `matched=10`
- `pending=4`
- `new=0`

这是本次“同一物品不再反复新建”的关键实测证据。

### 2.6 阈值校准

旧阈值是纯文本时代的 0.55/0.72，与 DINO 分数分布不匹配。根据真实分数：

- matched 分数 0.738–0.925
- 低分 pending 0.603–0.639，明显低于 accept
- 中等冲突 0.713–0.774，通常 margin 很小

最终采用：

```yaml
vision:
  vlm_accept_threshold: 0.72
  vlm_uncertain_threshold: 0.72
  vlm_match_margin: 0.04
```

语义：

- `>=0.72` 且 margin 足够：matched
- `>=0.72` 但 top-2 太接近：pending
- `<0.72`：新物品，不再制造低分 pending 洪泛

历史数据中低于 0.72 的挂起记录已经过一次显式迁移（`/api/identity/reconcile-pending`），迁移后短期保留 66 条真正“分数够高但候选接近”的待确认记录；随后自动观察继续产生约 81 条（快照）。

**注意：没有启用自动跨档案合并。** 曾验证过 DINO 0.92–0.95 的自动合并，会把“橙色手机/黑色移动电源”这种不同物品错误合并，因此该入口已删除。宁可保留 pending，也不做错误合并。

### 2.7 超分链路

`findy/continuous.py` 新增统一入口 `ObservationProcessor.prepare_for_recognition()`：

采集 → 隐私处理 → 质量评估 → FSRCNN 2x（质量触发）→ 增强图二次隐私门 → VLM → DINO 身份 → 记忆

- 自动 worker 和 `/api/capture/vlm` 都使用同一入口；
- 增强图写入 `enhanced_path`；
- 原图 `file_path` / `original_path` 保留；
- 增强图隐私校验失败则 fail-closed；
- `superres_json` 记录方法、倍率、输入/输出尺寸、耗时、内存、错误；
- `processing_jobs` 记录 privacy/SR/VLM/identity/total 毫秒。

展示：

- `/api/captures/{id}/image?enhanced=1`
- `/api/detections/{id}/crop?enhanced=1`
- 待确认详情改为增强裁剪图，不再放大整帧私人画面；
- 小 ROI 再执行最多两次 2x（仅展示），避免浏览器把 160px 图强行拉到 700px。

### 2.8 自动观察

- `capture.auto_observe` 默认 true，`auto_observe_retry_seconds: 15`
- 启动后 supervisor：
  - Replay / 非真实源：不自动启动，状态 STOPPED + 明确原因
  - 用户 paused：状态 PAUSED
  - ESP32：先 `probe()`，成功才 `continuous.start()`；失败进入 `WAITING_DEVICE` 并重试
- `observe.paused` 写入 `meta` 表，重启后保持
- 设置页可暂停/恢复；暂停后 capture 停止
- 设备连接成功后可自动开始观察
- `/api/status` 区分 `device_online`、`service.state`、`paused`、`auto_start_error`
- 线程意外退出时 `status()` 会把 RUNNING 纠正为 ERROR

---

## 3. 数据库修改

### 3.1 表结构

本次没有新增身份表，也没有破坏性迁移。继续使用 v7：

- `tracks`：Object ID / object_uid / label / prototype / color_hist / first_* / user_confirmed
- `detections`：Observation / track_id / embedding / color_hist / link_*
- `pending_links`：身份待确认
- `track_views`：多视角外观
- `track_events`：认领、回溯、撤销、拆分、合并审计
- `position_samples` / `memory_events` / `user_logs` / `lifecycle_events`：身份关联后的业务数据

`meta` 新增运行键（非表结构迁移）：

- `observe.paused`
- `identity.visual_rebuild_at`
- `identity.reconcile_at`

### 3.2 数据修复

- 为 82 条缺失外观特征的旧 VLM observation 补 DINOv2 特征；
- 重算 39 个零原型 Object ID；
- 验收快照：`detections` 827 条，全部有 embedding；`track_views` 628 条。

### 3.3 完整性检查（真实库）

| 检查 | 结果 |
|---|---:|
| `detections` 指向不存在 track | 0 |
| `pending_links` 指向不存在 detection | 0 |
| confirmed pending 无 resolved_track | 0 |
| active track 无 object_uid | 0 |
| 重复 object_uid | 0 |
| detection 无 embedding | 0 |
| track_view 指向不存在 track | 0 |
| user_version | 7 |

数据库迁移前备份：

- `data/backups/pre_identity_20261123.sqlite`
- `data/backups/pre_dedup_20261123_0120.sqlite`
- `data/backups/post_dedup_bad_20261123_0126.sqlite`（错误自动合并实验留档，已恢复 pre_dedup）

---

## 4. 前端修改

### 4.1 首页

从“技术操作面板”改为状态面板：

- 摄像头在线/未连接/回放非真机
- 智能观察运行中/暂停/等待设备/异常
- 识别服务正常/初始化中/VLM 未开启/模型异常
- 最近成功观察时间
- 已认识物品数量
- 身份待确认数量
- 物品记忆摘要

所有数字来自 `/api/status` 与本地数据库，不使用虚构值。

### 4.2 最近观察

- 删除“立即抓拍”“开始自动采集”
- 删除“自动采集未运行”状态框
- 显示“智能观察自动运行中 · 每 5 秒”
- 只保留“观察与识别设置”“手机采集端”
- 大图干净展示，无识别标签浮层
- 右侧物品列表可滚动，完整保留

### 4.3 待确认物品

- 数据源改为 `pending_links`，不再读取旧 JSON 候选；
- 每张卡展示增强裁剪图、类别、来源；
- 详情展示增强目标裁剪图；
- 名称输入 + “关联到已有 Object ID”下拉框；
- “确认并回溯历史”会真实认领；
- 认领后页面顶部出现“撤销这次认领”；
- 认领成功后显示 Object UID、关联观察数量。

### 4.4 设置

新增“智能观察”：

- 当前状态
- 暂停观察 / 恢复观察
- 自动 VLM 开关
- 开发者工作台入口

### 4.5 开发者能力保留

`/workbench` 继续保留手动抓拍、开始/停止采集、设备探测、Replay、验收导出，普通用户页面不再暴露。

---

## 5. 测试报告

### 5.1 回归测试

命令：

```bash
.\.venv314\Scripts\python.exe -m pytest -q
```

结果：**362 passed**。

新增或更新的测试文件：

- `tests/test_identity_claim.py`：认领、历史回溯、近似物品不自动合并、撤销、拆分
- `tests/test_superres_chain.py`：增强图确实进入 VLM 输入，原图保留
- `tests/test_autonomy.py`：Replay 不自动启动、暂停/恢复
- `tests/test_continuous_vlm.py`：VLM 现在写外观特征和多视角
- `tests/test_api.py`：普通页面无手动采集、首页状态区、待确认认领入口

### 5.2 身份场景

| 场景 | 状态 | 证据 |
|---|---|---|
| A 同一物品首次 pending，确认后新建 Object ID | PASS | `tests/test_identity_claim.py::test_claim_new_object_backfills_same_identity` |
| A 后续/历史高置信 observation 回溯到同一 ID | PASS | 同上，2 条 observation 同一 track |
| A 我的物品 / 最近观察 / 待确认 使用同一身份 | PASS | 捕获详情 `class_zh` 使用 `track_label`，`/api/objects` 同一 `track_id` |
| B 两个外观近似物品不自动合并 | PASS（合成） | `test_near_identical_pending_requires_user_not_silent_merge` |
| C 角度/光照变化重识别 | PASS（合成） | v4 多视角测试 + DINO 当前链路 |
| D 错误关联撤销 | PASS（合成 + 真实） | `test_undo...`；真实 claim `79` 撤销后 pending 恢复 |
| 真实历史回溯 | PASS（小样本） | 真实 claim pending 54：关联 2 条，撤销 2 条；其余中置信候选保留 |
| 真实同物品不再误新建 | PASS（小样本） | capture 24219：10 matched / 4 pending / 0 new |

### 5.3 超分 A/B/C 对照实验

数据：`datasets/real_esp32_m1` 中 3 张已标注、本地可读真实 ESP32 图片，28 个实例。
标注 `verified=false`（AI 辅助初标），样本很小，只作为工程 pilot，不是总体精度结论。

命令：

```bash
$env:PYTHONPATH='D:\Findyy'
.\.venv314\Scripts\python.exe tools\superres_ablation_20261123.py
```

| 组 | 召回 | 精确率 | 小目标召回 | 平均单帧耗时 |
|---|---:|---:|---:|---:|
| A 原图 | 6/28 = 0.2143 | 0.6667 | 0/7 = 0 | 约 10.1 s 检测 |
| B 整图 2x FSRCNN | 7/28 = 0.2500 | 0.6364 | 0/7 = 0 | SR 中位 0.46 s + 检测约 10.0 s |
| C ROI 2x FSRCNN | 4/28 = 0.1429 | 0.2857 | 未单独计算 | 单图 71.7–87.4 s |

DINOv2 留一图像身份 pilot：

- A 原图：19/28 = 0.6786
- B 整图 2x：18/28 = 0.6429
- C ROI 2x：18/28 = 0.6429

结论：

- 整图 2x 对 OWLv2 只有 +1 个命中（6→7/28），精确率还下降；不构成有效改善；
- ROI 2x 明显更差且慢一个数量级；
- 因此**没有**把超分强塞进 OWLv2 主检测流程；
- 超分保留在 VLM 识别/展示链，作为质量触发的可读性增强；
- VLM 因超分带来的实际识别质量收益：**NOT VERIFIED**（没有可负担的标注 VLM 对照集）。

### 5.4 超分链路验收

| 项 | 状态 | 证据 |
|---|---|---|
| 模型存在且可加载 | PASS | `models/FSRCNN_x2.pb`，真实 FSRCNN_x2 输出 640×480（测试） |
| 真实超分进入 VLM 输入 | PASS | `test_superres_chain` 捕获 fake VLM 收到 640×480 |
| 原图保留 | PASS | 原图 320×240，增强图 640×480，路径分离 |
| 自动 worker 记录 superres_json | PASS | 真实库 50/50 最近帧 `used=true`，中位 456.5 ms |
| 手动入口与自动入口一致 | PASS | 共用 `prepare_for_recognition()` |
| 失败可观测 | PASS | `superres_json.error/reason` + 结构化日志 |
| 超分提升 OWLv2 | FAIL / 无有效改善 | 3 图 pilot 仅 +1 命中，精确率下降 |
| 超分提升 VLM | NOT VERIFIED | 缺少真实 VLM 标注对照 |

### 5.5 自动观察

| 项 | 状态 | 证据 |
|---|---|---|
| 服务启动后摄像头在线自动开始 | PASS | 重启后 `/api/status`：RUNNING、task 已创建、interval 5.0 |
| APP 重开不要求再次启动 | PASS | 刷新/重新进入首页仍 RUNNING |
| 设备真实在线 | PASS | ESP32 probe 成功，60+ 帧成功、0 失败 |
| 暂停后停止抓拍 | PASS | 暂停 8 秒，最新 capture id 不变 |
| 恢复后继续 | PASS | 恢复 8 秒，出现新 capture |
| Replay 不冒充真机 | PASS | 自动源为 replay 时 state STOPPED + 原因“回放” |
| 设备离线状态 | NOT VERIFIED | 整改期间未主动断开正在使用的 ESP32 |
| 识别服务异常状态 | NOT VERIFIED（真实设备） | 已有模型异常/状态字段，未在真机故意制造故障 |
| 崩溃恢复 | PASS（代码）/ NOT VERIFIED（真机） | 线程死亡会被 status 纠正为 ERROR；硬杀进程后的旧任务显示 ERROR，新任务正常 |

真实自动任务（整改验收时）：

- `task-2026-11-22T17:12:45Z-c5e23d`
- cycles 58，successes 58，failures 0，interval 5.0（验收快照）
- 队列 2（VLM 5–7 秒/帧，队列会短时排队，但不丢帧）

### 5.6 性能观测

最近 30 个完成处理任务：

| 阶段 | 中位耗时 | 范围 |
|---|---:|---:|
| 隐私 | 94 ms | 60–449 ms |
| 超分 | 406.5 ms | 333–569 ms |
| VLM | 5673.5 ms | 1925–7631 ms |
| 身份 | 3164.5 ms | 214–29284 ms |
| 总处理 | 12691.5 ms | 3911–38326 ms |

身份耗时的高值出现在 DINOv2 首次加载/批量回溯，之后回落到数百毫秒到数秒。

### 5.7 未验证 / 已知限制

- 真实设备离线/恢复、识别服务故障注入：NOT VERIFIED。
- 两个外观相同的 ESP32 盒子真实长时序：NOT VERIFIED（仅合成测试）。
- 自动 VLM 质量收益：NOT VERIFIED。
- 历史 24k 抓拍中只有 796 个 detection，绝大多数历史帧没有检测结果；无法声称全量历史都已身份化。
- 数据库中仍有约 302 个 active Object ID、81 条待确认（数字随自动观察变化）。历史重复档案没有做自动合并，因为实测自动合并在 0.92–0.95 会误合并不同物品；这部分需要用户确认或后续用更强模型重做。
- 隐私门对“人”的 YOLO bbox 不能保证覆盖所有手/手臂区域；待确认详情已改为目标裁剪图，减少整帧私人画面，但全帧隐私召回仍需增强。
- 小目标 ROI 超分只能提高可读性，无法恢复不存在的细节。

---

## 6. Git 信息

- 当前分支：`feature/product-identity-autonomy`
- 基线：`dev/esp32-mainline` @ `161125f`
- 未 commit、未 push、未合并 main
- 工作区存在大量整改前已有的未提交修改和未跟踪素材；本次没有覆盖或删除用户数据集
- 本次新增/修改的核心文件：
  - `findy/identity.py`（新）
  - `findy/vlm_identity.py`
  - `findy/continuous.py`
  - `findy/db.py`
  - `findy/api.py`
  - `findy/config.py`
  - `findy/embedder.py`
  - `findy/query.py`
  - `config/findy.yaml`
  - `web/index.html`
  - `web/observe.html`
  - `web/unknown.html`
  - `web/settings.html`
  - `web/static/app.js`
  - `web/static/unknown.js`
  - `web/static/unknown.css`
  - `web/static/warm.css`
  - `tests/test_identity_claim.py`（新）
  - `tests/test_superres_chain.py`（新）
  - `tests/test_autonomy.py`（新）
  - `tools/superres_ablation_20261123.py`（新）
  - `docs/evidence/superres_ablation_20261123.json`（新）
  - `docs/reports/findy_product_redesign_20261123.md`（本报告）

工作区还有整改前就存在的 `datasets/real_esp32_m1` 标注/报告修改、`brand-site*`、`research/*` 等未提交内容；本次没有把它们纳入修改范围。

---

## 7. 用户后续操作

### 7.1 已验证、可直接看

1. 打开 `http://127.0.0.1:8765/`：
   - 摄像头应为“在线”
   - 智能观察应为“自动运行中”
   - 识别服务应为“正常”
   - 最近成功观察时间持续更新

2. 打开“最近观察”：
   - 不应再看到“立即抓拍/开始自动采集”
   - 应看到“智能观察自动运行中 · 每 5 秒”
   - 右侧物品名称应来自 Object ID 名称

3. 打开“待确认物品”：
   - 卡片是真实数据库待确认记录
   - 点开详情是增强裁剪图
   - 可输入名称，选择“新建 Object ID”或“关联到已有物品”
   - 点“确认并回溯历史”后查看“关联 N 条观察”
   - 顶部可“撤销这次认领”

4. 打开“设置”：
   - 点“暂停观察”，等 10 秒，最近观察不应新增帧
   - 点“恢复观察”，等 10 秒，应恢复抓拍

### 7.2 需要你人工验收

1. **真实历史回溯**：在待确认页选择一条“盒子/笔记本/纸盒”重复记录，认领为真实名称；检查：
   - 我的物品只出现一个对应 Object ID
   - 最近观察显示新名称
   - 物品详情历史观察包含旧记录
   - 如错误，点“撤销这次认领”

2. **两个相同物品**：摆两个外观相同的盒子，分别让系统看到；确认不会自动合并，并分别建立两个 Object ID。

3. **摄像头离线**：拔掉 ESP32 电源 30 秒再上电；首页应从“在线”变为“等待设备/离线”，恢复后重新自动观察。

4. **APP 重开**：关闭页面/APP 再打开，不应要求手动开始采集。

5. **Replay 隔离**：在开发者工作台切回 Replay，首页不应显示“真实摄像头自动观察”。

### 7.3 需要连接 ESP32 才能做的

- 设备断线重连状态
- 真实长时间自动观察（建议 30 分钟）
- 真实连续帧的身份稳定性和队列积压
- 真实超分对 VLM 的质量收益（需要标注对照）

### 7.4 复现超分实验

```powershell
$env:PYTHONPATH='D:\Findyy'
.\.venv314\Scripts\python.exe tools\superres_ablation_20261123.py
```

结果：`docs/evidence/superres_ablation_20261123.json`

---

## 8. 验收状态总表

| 验收项 | 状态 |
|---|---|
| 待确认确认写入真实 Object ID | PASS |
| 历史 observation 回溯 | PASS（小样本） |
| 错误关联撤销 | PASS |
| 观测拆分 | PASS（合成） |
| 名称变更不改变 Object ID | PASS |
| 同物品跨类别匹配 | PASS（真实 capture 24219） |
| 相似物品不自动合并 | PASS（合成） |
| 我的物品 / 最近观察 / 详情身份一致 | PASS |
| 位置记忆 / 日志 / 轨迹随合并迁移 | PASS（代码 + 单测；真实长时序 NOT VERIFIED） |
| 自动观察启动 | PASS（真实 ESP32） |
| 暂停停止采集 | PASS（真实） |
| 恢复继续 | PASS（真实） |
| Replay 不冒充真机 | PASS |
| 设备离线状态 | NOT VERIFIED |
| 识别服务故障状态 | NOT VERIFIED |
| FSRCNN 真实运行 | PASS |
| 增强图进入 VLM | PASS |
| 原图保留 | PASS |
| 超分失败可观测 | PASS |
| 超分提升 OWLv2 | FAIL（无有效改善） |
| 超分提升 VLM | NOT VERIFIED |
| 全量回归 | PASS（362 passed） |
| 未 commit / 未 push | PASS |

---

## 9. 关键证据位置

- 首页状态：`docs/evidence/product_redesign_20261123/home_status_final.png`
- 最近观察自动状态：`docs/evidence/product_redesign_20261123/observe_auto_final.png`
- 待确认认领界面：`docs/evidence/product_redesign_20261123/unknown_claim_final.png`
- 超分对照 JSON：`docs/evidence/superres_ablation_20261123.json`
- 历史问题审计：`docs/audit/continuous_observation_v7.md`
