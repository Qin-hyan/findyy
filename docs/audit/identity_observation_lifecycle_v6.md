# Findy 物品身份记忆、观察记录与生命周期一体化改造报告

- 日期：2026-11-22（Asia/Shanghai）
- 分支：`dev/esp32-mainline`
- 基线提交：`4bf4458`
- 远端：未 push、未合并 main、未 force-push
- 云端：本次未发起任何云端模型调用，未产生云端费用
- 数据库备份：`data/backups/findy_pre_lifecycle_20261122_200615.sqlite`

## 1. 结论

本次改造已完成本地可运行的身份记忆、原始观察、首见证据、移动事件、生命周期、最近观察页面和习惯统计基础。

最终验收结论：

- 代码、迁移、自动化测试、浏览器验收：**PASS**
- 真实设备 7 天失效与真实移动事件的长期现场验证：**NOT VERIFIED**
- 真实标注集上的身份准确率 / 错误合并率：**NOT VERIFIED**（当前本地数据集没有人工验证 ground truth，报告不编造数字）
- 回放/模拟验证：已执行，报告中明确标注，不冒充真机结果

## 2. 现有实现审查与根因

审查入口：`findy/pipeline.py`、`findy/matcher.py`、`findy/db.py`、`findy/memory_events.py`、`findy/api.py`、`web/observe.html`、`web/static/app.js`、`findy/schema.sql`。

审查结果：

1. OWLv2 检测链路存在，单帧结果经逐类阈值/NMS 后进入 pipeline；不是本次重写对象。
2. DINOv2 ROI embedding 存在，但每件物品只保留一个 EMA 原型（`tracks.prototype`）。角度变化只能修改主原型，无法保留多个视角。
3. Matcher 实际使用了外观、颜色、区域、时间、bbox IoU 和 top-2 margin，不是只按最高相似度。
4. MATCHED / AMBIGUOUS / NEW 三态已存在；AMBIGUOUS 会写 `pending_links` 且 `detections.track_id=NULL`，不会自动并入旧物品。
5. 候选检索使用同类及配置的混淆类别组；原先 `active_tracks_for_classes` 只按 `tracks.status='active'`，没有生命周期字段。
6. Track 与 Object 的概念混用：数据库 `tracks.id` 实际承担长期 Object ID；没有独立的短时帧间 track。本次保留 `tracks.id` 作为数据库主键，新增对外稳定 `object_uid`，并明确 pending 观测不写 Object ID。
7. 移动事件原先“区域一变就立即创建”，没有 MOVING 候选、连续命中或最小间隔，单帧误检可能制造移动。
8. 首次观察证据没有独立字段；`first_seen_utc` 存在，但首次截图、首次检测框、首次位置没有永久保存。
9. 没有生命周期状态机，也没有有效观察机会统计。`tracks.status` 只表示档案 active/merged/archived，不能直接当生命周期。
10. 观察时间线按摄像头帧排列，无法按物品展示首见、移动次数和最后出现；导航与“最近观察”割裂。
11. 习惯统计主要基于 FIFO 样本计数，没有把连续帧合并为观察会话，不能直接当停留时长。
12. 24,081 条连续 2 秒记录是 capture-only（只采集未推理），因此 0 检测是真实状态；本次不伪造检测，也不把这些帧算作有效观察机会。

根因不是单一 UI 问题，而是“检测身份、首见证据、观察机会、移动状态、生命周期、页面聚合”六层缺少统一契约。

## 3. 数据模型与迁移

数据库从 `user_version=5` 迁移到 `6`。迁移只补列、建表、从已有证据回填，不删除图片、不合并身份、不覆盖用户数据。

### 3.1 原始观察事件

原始观察继续使用既有 `detections` 表，不复制一份平行数据。它已包含：

- `track_id`（Object ID；AMBIGUOUS 时为 NULL）
- `captured_at_utc`
- `bbox_norm` / `bbox_px`
- `conf`
- `region_id` / `region_name`
- `crop_path`，截图通过 `captures.file_path`
- 来源通过 `captures.source_kind`

这满足“原始观察事件”的字段要求，并避免两套事件表产生不一致。

### 3.2 首次观察证据

`tracks` 新增并永久保留：

- `first_capture_id`
- `first_detection_id`
- `first_region_id`
- `first_region_name`
- `first_bbox_norm`

写入使用 `db.set_first_observation()` 的 `COALESCE` 语义：仅在为空时补写，后续观测永远不覆盖。历史数据从该 track 最早的 detection 回填。

### 3.3 移动事件

移动事件继续使用 `memory_events`。本次增加：

- 只有已确认身份观测才可写入；
- `from_region_name` / `to_region_name` 使用语义区域；
- `confidence` 记录本次匹配置信度；
- `evidence_detection_id` / `evidence_capture_id` 绑定证据；
- 返回旧位置会创建新的移动事件。

`tracks` 新增移动状态：

- `movement_status`: `NEVER_MOVED` / `MOVED_STABLE` / `MOVING` / `UNKNOWN`
- `move_candidate_*`: 当前待确认位置、首次命中时间、命中次数、首条证据

### 3.4 生命周期

`tracks` 新增：

- `lifecycle_status`: `ACTIVE` / `INACTIVE`
- `lifecycle_changed_at_utc`

`PENDING` 不塞进 track 生命周期字段，而由 `pending_links` 表示：身份不确定的观测没有 Object ID，不会进入任何物品的正式移动历史。

新增 `lifecycle_events` 审计表，记录 `became_inactive` / `reappeared` 及证据。

### 3.5 有效观察机会

新增 `observation_opportunities`：

- 每帧最多一条，按 `capture_id` 唯一；
- 只有真实来源、时间可信、质量可用、检测链路成功完成的帧才 `valid=1`；
- `recorded`（只采集未推理）、`low_quality`、遮挡/黑帧、`detect_failed`、时间未同步、`replay` 都是 `valid=0` 并记录原因。

真实数据库回填结果：

| 类型 | 数量 |
|---|---:|
| 总 capture | 24,106 |
| 有效观察机会 | 15 |
| capture-only 2 秒记录（无效） | 24,081 |
| replay（无效） | 10 |
| 总机会记录 | 24,106 |

### 3.6 多视角身份样本

新增 `track_views`，保存同一 Object ID 的多个 DINOv2 视图、颜色直方图、bbox、区域和证据时间。匹配时取主原型与最多 8 个视图的最大余弦相似度。历史 detection 已回填 176 个视图。

### 3.7 迁移真实验证

在真实本地库副本上演练并完成迁移后，实际库：

- `user_version = 6`
- 35 条 track 全部有 `object_uid`
- 33 条 track 有首见 detection（2 条没有 detection 的旧档案不会被伪造首见）
- 176 条 `track_views`
- 24,106 条 observation_opportunity
- 迁移后 `init_schema()` 可重复执行，不重复全表回填
- 备份保留在 `data/backups/findy_pre_lifecycle_20261122_200615.sqlite`

## 4. 身份识别方案

不引入新的 Re-ID 模型。现有 DINOv2 + Matcher 在加多视角后已能覆盖本次可验证范围。

### 4.1 匹配流程

1. OWLv2 检测 ROI。
2. DINOv2 提取 ROI 特征。
3. 候选池：同类 + 配置的混淆类别组。
4. 对每个候选计算：
   - 主原型余弦相似度；
   - 最多 8 个历史视角的最大余弦相似度；
   - 颜色相似度（主颜色直方图与视角直方图取最大）；
   - 区域先验；
   - 时间新鲜度；
   - bbox IoU 奖励。
5. 使用 top-1 / top-2 margin 三态判定。
6. AMBIGUOUS 写 `pending_links`，不建 Object、不写移动历史。
7. MATCHED / NEW 才写正式观察与位置记忆。
8. NEW 建 Object 时同时写永久首见证据；MATCHED 按多样性补多视角样本。

### 4.2 位置变化后的重识别

同一物品被移动后区域先验和 IoU 会下降。若仅依赖总分，强外观样本可能掉进 AMBIGUOUS。

新增位置不变性保护（可配置）：

- `strong_reid_embedding = 0.94`
- `strong_reid_min_score = 0.72`

仅当：

- 状态原本是 AMBIGUOUS；
- 最强外观相似度 ≥ 0.94；
- 总分 ≥ 0.72；
- top1/top2 间距仍满足 `match_margin`

才提升为 MATCHED。两个同款物品同时高分时，margin 仍会把结果留在 AMBIGUOUS，不会被强制合并。

### 4.3 Track ID / Object ID

- 持久化 Object ID：`tracks.id`
- 对外稳定身份号：`tracks.object_uid`（迁移为 `obj-000011` 形式，新建为随机稳定 id）
- 原始观测通过 `detections.track_id` 指向 Object ID
- 待确认观测 `detections.track_id = NULL`，通过 `pending_links` 保留候选
- 本系统目前没有持久化短时帧间 track，因此不存在“短时 track 被误当 Object”的第二套 ID

### 4.4 真实数据审计

当前本地真实库（不是准确率 ground truth）：

| 指标 | 数值 |
|---|---:|
| detections | 200 |
| MATCHED | 132（66.0%） |
| NEW | 32（16.0%） |
| AMBIGUOUS | 25（12.5%） |
| manual | 11（5.5%） |
| 有检测的 Object | 33 |
| 疑似重复身份（0.92 阈值） | 0 |
| pending_links | 24 |

疑似重复为启发式提示，阈值 0.92，不等于人工确认的重复建档率。

### 4.5 身份测试集与指标

测试文件：`tests/test_identity_v4.py`。

校准/训练序列与评估序列分开：

- 校准：A、B 两个初始身份向量；
- 评估：A 新视角、B 新视角、新物品 C、A/B 等距歧义样本。

独立评估结果：

| 指标 | 结果 |
|---|---:|
| 非歧义身份查询正确数 | 3 / 3 |
| 已见物品重识别成功率 | 2 / 2 |
| 新物品确认 | 1 / 1 |
| AMBIGUOUS 样本 | 1 |
| 错误合并 | 0 |
| 重复建档 | 0（2 个已知身份 + 1 个新身份 = 3 条） |
| 歧义比例 | 1 / 4 个评估查询 = 25% |

这是合成向量 + MockDetector 的离线结果，不冒充真实设备准确率。

覆盖的测试：

- 不同角度 → 多视角恢复同一 Object
- 不同位置 → 强外观重识别保持同一 Object
- 两件同款交替出现 → 不合并
- 外观高度相似 → margin 保护
- 短暂不确定/遮挡语义 → AMBIGUOUS，不写移动历史
- 跨数小时/数天重新出现 → 同一 Object ID
- 已失效物品重新出现 → 恢复 ACTIVE，保留首见

## 5. 移动事件状态机

实现：`findy/memory_events.py`。

### 5.1 写入条件

只有 MATCHED / NEW / 用户确认观测调用 `record_confirmed_observation()`。AMBIGUOUS 不调用。

### 5.2 状态转换

```text
首次确认 → NEVER_MOVED
同一语义位置 → 清空候选，保持 NEVER_MOVED / MOVED_STABLE
新语义位置第 1 次 → MOVING（只更新最后看到，不冒充最后确认位置）
同一新位置连续命中且满足最小间隔 → 创建 move 事件 → MOVED_STABLE
返回旧位置 → 同样进入 MOVING，稳定后创建新的 move 事件
```

生产默认：

- `move_confirm_observations = 2`
- `move_confirm_min_seconds = 10`

参数可配置。测试中为兼容旧用例显式设为 1 次，但生产 YAML 是 2 次。

### 5.3 不产生移动事件的情况

- 同一区域重复识别
- bbox 轻微变化
- 相机抖动
- 短暂遮挡
- 单帧误检
- 身份 AMBIGUOUS
- 位置仍无法确认（MOVING 期间）

## 6. 生命周期判定

实现：`findy/lifecycle.py`。

### 6.1 状态

- `ACTIVE`：正常观察
- `INACTIVE`：满足失效条件
- `PENDING`：由 `pending_links` 表示，不写入 track 生命周期

### 6.2 判定条件

必须同时满足：

1. 距最后确认观察 **超过 7 天**（`elapsed_days > 7`，恰好 7 天不判失效）；
2. 该区间内有效观察机会 ≥ 12；
3. 有效观察覆盖的不同 UTC 日期 ≥ 5 天；
4. 最近一次有效观察机会距现在 ≤ 36 小时。

### 6.3 参数依据

- 7 天：用户已明确的产品规则，写死在默认配置。
- 12 次：约等于至少 2 次/天、跨 6 天的保守最小证据量，低于正常 60 秒采集密度，避免“有一两帧就判死”。
- 5 天覆盖：防止只在最后一天拍了几帧就判定 7 天未出现。
- 36 小时最近机会：设备离线、遮挡、服务故障期间即使时间超过 7 天也不得判失效。

以上 12/5/36 是工程默认值，已全部配置化，未冒充已确认产品规则。

### 6.4 失效后重新出现

`on_confirmed_observation` 在 MATCHED 时检测 `lifecycle_status=INACTIVE`：

1. 恢复 `ACTIVE`；
2. 写 `lifecycle_events(kind='reappeared')`；
3. 保留原 `first_*`；
4. 保留全部移动事件；
5. 按位置状态机判断是否新增移动事件；
6. 身份不确定仍进入 PENDING，不合并。

### 6.5 真实库状态

当前真实库 33 个有观测物品均为 ACTIVE。`refresh()` 检查 33 个，0 个变更；原因是当前数据时间范围不足 7 天，且有效机会只有 15 次，不能判定失效。这是预期行为，不是失败。

## 7. 最近观察页面与 API

### 7.1 页面

- 删除独立“观察时间线”导航入口；
- `/timeline` 307 重定向到 `/observe`；
- `/observe` 上方保留最新画面、时间、设备/来源、识别结果；
- 下方改为“物品移动记录”，按 Object ID 聚合；
- 默认显示最近 3 条移动，支持“展开全部历史”；
- 未移动物品只显示首见 + 当前最后观察，不重复列出每帧；
- 已失效物品显示失效徽章、最后出现时间/位置/截图/原始检测框；
- 移动状态、生命周期状态分别展示。

### 7.2 API

新增：

- `GET /api/observe/items?limit=100&move_limit=3`
- `GET /api/objects/{object_id}/movements?move_limit=50`
- `GET /api/objects/{object_id}/habits`
- `GET /api/lifecycle/status`
- `POST /api/lifecycle/refresh`

扩展：

- `GET /api/status` 增加 lifecycle、strong_reid、multi_view 信息
- `GET /api/objects` 增加 `object_uid` / `lifecycle_status` / `movement_status`
- `GET /api/tracks/{id}` 增加首见、生命周期事件、习惯统计、AI 推断占位

`/api/observe/items` 返回三类页面数据：

- 首见证据（截图/bbox/时间/位置）
- 最后观察（时间/位置/截图/bbox）
- 移动历史（总数、最后移动、最近 3 条）

## 8. AI 习惯数据基础

实现：`LifecycleManager.habit_stats()`，不开发完整预测系统。

- 按观察会话统计位置访问次数；
- 会话按 `session_gap_minutes=10` 合并；
- 单次会话停留至少 30 秒作为下限，避免 0 秒；
- 输出各位置访问次数、停留秒数、占比、最后访问时间；
- 输出移动次数、观察跨度、每周移动频率；
- 不使用“每秒重复帧数”直接当停留时长；
- `sufficient_data` 明确标注样本是否足够。

AI 推断单独存 `ai_habit_inferences`，带 `is_prediction=1`，不会写入 `last_seen_location` / 最后观察。本版本只建结构和读取接口，不生成预测。

## 9. 测试与验收

### 9.1 自动化测试

命令：

```powershell
.venv314\Scripts\python.exe -m pytest -q --disable-warnings --maxfail=1
```

结果：

```text
331 passed, 17020 warnings in 61.56s
```

最终新增/修改测试：

- `tests/test_identity_v4.py`：多视角、同款干扰、位置变化、AMBIGUOUS、Object ID、独立评估指标
- `tests/test_lifecycle.py`：有效机会、离线、遮挡、7 天边界、失效恢复、首见永久、100 次同位置、移动稳定确认、返回旧位置、6 条历史默认 3 条、未移动展示
- `tests/test_observations_api.py`：按物品聚合、移动历史 404、生命周期 API、习惯 API
- `tests/test_pipeline.py`：真实 pipeline 写入有效观察机会
- `tests/test_api.py`：时间线合并、重定向、导航移除、移动记录页面资产

本结果包含新增的位置变化重识别用例；最终签收以该次全量运行结果为准。

### 9.2 测试矩阵

| 验收项 | 结果 | 证据 |
|---|---|---|
| 同一物品不同角度 | PASS | `test_multi_view_recovers_novel_angle` |
| 同一物品不同位置 | PASS | `test_same_object_keeps_identity_after_position_change` |
| 两件同款交替出现 | PASS | `test_two_similar_items_are_not_merged` |
| 外观高度相似 | PASS | top-2 margin + `test_identity_metrics_on_held_out_sequence` |
| 短暂不确定/遮挡 | PASS（语义） | AMBIGUOUS 测试 + 遮挡机会不计测试 |
| 离开数小时/数天重新出现 | PASS | Object ID 稳定、`test_inactive_item_reappears_through_pipeline` |
| 失效物品重新出现 | PASS | `test_reappearance_restores_identity_and_keeps_first_evidence` |
| 100 次同位置 | PASS | 0 条 move |
| 确认移动新增 1 条 | PASS | `test_position_change_needs_stable_hits...` |
| 返回旧位置新增 1 条 | PASS | 同上 |
| 6 条移动默认只给 3 条 | PASS | `test_default_display_limits_three_moves...` |
| 未移动只显示首见 | PASS | `test_never_moved_item...` |
| 失效最后出现截图/bbox | PASS | `test_reappearance...` 中 `inactive_view` |
| 7 天 + 有效机会不足不失效 | PASS | `test_insufficient_opportunities...` |
| 7 天 + 足够机会失效 | PASS | `test_enough_recent_opportunities...` |
| 恰好 7 天不失效 | PASS | `test_exactly_seven_days_is_not_yet_inactive` |
| 设备离线不误判 | PASS | `test_device_offline...` |
| 遮挡/低质量不计数 | PASS | `test_occlusion_and_detection_failure...` |
| 首次截图/bbox 永久 | PASS | `test_first_observation_is_not_overwritten` |
| 日历边界 | PASS | 同上 |

### 9.3 真实库迁移验证

- 迁移前备份已生成并通过 SQLite backup 校验。
- 迁移完成后 `user_version=6`、35 个 object_uid、33 个首见、176 个视图、24,106 个机会。
- `/api/observe/items` 在真实库返回 33 张物品卡；`pending_identity_count=24`。
- `/timeline` 返回 307 到 `/observe`。
- 真实库当前 0 条移动事件；页面正确显示“从未发生位置变化”。

### 9.4 浏览器验收

真实本地库 `/observe`：

- 33 张物品卡渲染；
- 无独立时间线导航；
- 首见截图检测框存在；
- 未移动物品没有重复观察行；
- 24 条身份待确认提示可见；
- console error 0、failed request 0；
- 截图：`data/screenshots/observe_lifecycle_v6.png`（本地证据，不提交）。

移动/失效视觉状态使用真实库的临时副本（明确标注模拟）：

- 6 条移动默认显示 3 条；
- 展开后显示 6 条；
- 已失效徽章与“最后一次出现”可见；
- console error 0；
- 截图：`data/screenshots/observe_cases_simulated.png`（本地证据，不提交）。

## 10. 未完成事项、风险与 NOT VERIFIED

1. **真实设备长期验证 NOT VERIFIED**：本次没有让 ESP32 连续运行 7 天再人工确认失效；生命周期逻辑由离线机会数据和自动化测试验证。
2. **真实移动事件 NOT VERIFIED**：真实库当前没有物理移动证据，Case B/C 的浏览器验收用了明确标注的数据库副本模拟。
3. **真实标注身份准确率 NOT VERIFIED**：`datasets/real_esp32_m1` 只有 12 张图、6 张 AI 辅助初标、0 张人工验证；不能作为准确率 ground truth。报告的 3/3 等指标来自合成评估集。
4. **2 秒连续记录仍是 0 检测**：24,081 条是 capture-only 导入，未跑 OWLv2；本次没有伪造检测，也不把它们算作有效观察机会。若要让它们产生真实物品记录，需要选择性抽样推理，不能全量逐帧跑模型。
5. **多视角上限**：回填保留了 176 个视图；在线匹配每 track 只读最近 8 个视图，旧视角仍保留但可能不参与匹配。后续可按多样性重排。
6. **区域语义依赖 zones 标定**：未标定区域会退回“画面左/中/右”粗位置，可能降低移动语义质量。
7. **PENDING 未做独立页面改造**：继续复用 `/unknown` 与 pending API；本次只确保它不进入正式移动历史。
8. **AI 习惯预测未实现**：仅建立统计和分离存储结构，不声称已有预测能力。
9. **生产 WAL 异常已规避**：真实库在迁移过程中出现过 SQLite `unable to open database file`，通过分阶段提交和 JOURNAL 重置完成迁移；最终 `init_schema()` 可重复执行。该现象未被完全归因到单一外部原因，保留为运维风险。
10. **未提交数据/截图**：`data/`、`.tmp_store/` 为本地证据，不进入 Git。

## 11. 交付文件

核心代码：

- `findy/lifecycle.py`（新增）
- `findy/schema.sql`
- `findy/db.py`
- `findy/config.py`
- `findy/pipeline.py`
- `findy/memory_events.py`
- `findy/api.py`
- `config/findy.yaml`

前端：

- `web/observe.html`
- `web/static/movement.css`（新增）
- `web/static/app.js`
- `web/index.html` / `web/items.html` / `web/unknown.html` / `web/logs.html` / `web/settings.html`（移除时间线导航）
- `web/timeline.html`（删除，旧 URL 307 到 `/observe`）

测试：

- `tests/test_identity_v4.py`（新增）
- `tests/test_lifecycle.py`（新增）
- `tests/test_observations_api.py`（新增）
- `tests/test_pipeline.py`
- `tests/test_api.py`
- `tests/conftest.py`

## 12. 最终按 PASS / FAIL / NOT VERIFIED 分类

| 类别 | 结论 |
|---|---|
| 数据迁移与历史兼容 | PASS |
| 首见证据永久保留 | PASS |
| 原始观察事件契约 | PASS |
| 多视角身份与同款防合并 | PASS（合成/回放） |
| AMBIGUOUS 不写正式历史 | PASS |
| 移动去抖、MOVING、返回旧位置 | PASS（模拟/自动化） |
| 生命周期时间 + 机会 + 覆盖度 | PASS（模拟/自动化） |
| 失效恢复 | PASS（模拟/自动化） |
| 最近观察按物品聚合 | PASS |
| 时间线导航移除/重定向 | PASS |
| 浏览器真实库页面 | PASS |
| 移动/失效页面视觉 | PASS（明确标注模拟副本） |
| 真实 ESP32 长期 7 天验证 | NOT VERIFIED |
| 真实物理移动现场验证 | NOT VERIFIED |
| 真实标注身份准确率/错误合并率 | NOT VERIFIED |
| 24,081 条 2 秒 capture-only 帧的识别 | NOT VERIFIED（未伪造） |
| AI 习惯预测 | NOT VERIFIED（仅建数据基础） |
