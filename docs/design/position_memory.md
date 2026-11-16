# 位置记忆循环存储与长期移动事件设计（阶段 A）

- 日期：2026-11-16
- 状态：设计已定，实施中（阶段 B/C）
- 代码基线：`dev/esp32-mainline`（170 tests / 41 cloud tests 已复跑）
- 关联文档：`docs/dev_checkpoint.md`、`docs/long_term_roadmap.md`、`docs/BASELINE_AUDIT.md`

## 1. 目标与边界

Findy 需要在**用户可控的有限存储**内持续学习物品位置，并在同一物品很久以后再次移动时，把“上次确认移动”与“本次确认移动”联系起来，展示给用户（示例：时隔 300 天耳机再次移动）。

本设计只做位置学习与长期记忆，不替换现有：
- 质量门控（`findy/imaging.py`）、OWLv2/DINOv2 本地检测、身份 v2/v3（pending/margin/merge）；
- 云端骨架与 `cloud_sync` 元数据同步桥；
- 用户日志/物品档案属于用户内容，**永不进入位置学习 FIFO**。

**关键语义纠正**：300 天是“同一物品上一次确认移动 → 本次确认移动”的间隔，不是物品消失/设备离线/两次普通出现的时间差。VLM 不计算该间隔，全部由后端根据真实事件时间计算。

## 2. 数据模型（新增表/列）

### 2.1 `tracks` 增加“最小长期状态摘要”（不参与 FIFO）

| 列 | 含义 |
|---|---|
| `last_confirmed_seen_at` | 最近一次身份确认（matched/manual）的出现时间 |
| `last_seen_location` | 最近确认出现的位置（区域名） |
| `last_seen_evidence_id` | 最近确认出现的 detection id（证据引用） |
| `last_confirmed_region_id` | 最近确认出现区域 id（用于判断位置是否变化） |
| `last_confirmed_move_at` | 最近一次确认“位置移动”的时间 |
| `last_confirmed_move_location` | 最近一次确认移动后的位置 |
| `last_confirmed_move_event_id` | 对应 `memory_events.id`（事件被清理/归档时允许为空） |

这些字段只保留“计算下一次移动间隔所需的最小状态”，不是历史数据库。

### 2.2 `position_samples`（参与 FIFO 的位置学习样本）

| 列 | 说明 |
|---|---|
| `id` / `object_id` / `detection_id` / `capture_id` | 关联；object_id 指向 `tracks.id`（稳定 object_id） |
| `roi_path` | **归此表所有**的 ROI 图片副本（`data/memory_fifo/…`），FIFO 可删除 |
| `image_bytes` / `feature_bytes` | 实际占用（图像字节 + 特征/中间结果字节） |
| `region_id` / `region_name` / `observed_at_utc` | 位置与观测时间 |
| `protected` | 1 = 每件物品“最后一次确认出现的证据截图”等关键样本，不淘汰 |
| `created_at_utc` | 真实写入时间（FIFO 排序优先用 observed_at，缺失时用 created_at） |

### 2.3 `memory_events`（确认移动事件 + 长期记忆卡片）

| 列 | 说明 |
|---|---|
| `object_id` | 同一件物品（`tracks.id`） |
| `from_region_id/name`、`to_region_id/name` | 移动前后位置 |
| `previous_event_id` | 同一物品上一条确认移动事件 |
| `moved_at_utc` | 本次移动的观测时间（真实时间，不用接收时间冒充） |
| `gap_days` | `moved_at - previous.moved_at` 的天数；无上一事件为 NULL |
| `evidence_detection_id/capture_id` | 本次移动的证据 |
| `status` | `active` / `dismissed`（用户关闭卡片，稳定 event_id） |
| `seen_at_utc` / `dismissed_at_utc` | 已读/关闭追踪 |
| `dedupe_key` | `object_id:evidence_detection_id`，UNIQUE，防同一观测重复建卡 |

### 2.4 `user_logs`（用户日志；FIFO 永不清理）

| 列 | 说明 |
|---|---|
| `object_id` | 绑定稳定 object_id |
| `title` / `body` | 用户文字 |
| `image_path` / `image_sha256` | 用户上传/拍摄图片（本地文件，受保护） |
| `related_event_id` | 用户明确关联某次移动事件（可空） |
| `is_pinned` | 用户固定保留 |
| `created_at_utc` / `updated_at_utc` / `deleted_at_utc` | 创建/修改/软删除 |

### 2.5 `memory_storage_config`（单行）

`max_storage_bytes`、`default_storage_bytes`、`warning_threshold`、`eviction_policy='FIFO'`、`updated_at_utc`。

### 2.6 关系（文字 ER）

```
tracks 1──N position_samples        (FIFO 可淘汰)
tracks 1──N memory_events           (移动事件；最小摘要引用 last_confirmed_move_event_id)
memory_events 1──N user_logs        (related_event_id 可空)
tracks 1──N user_logs               (object_id，永不 FIFO)
detections 1──1 position_samples / memory_events.evidence_detection_id
memory_storage_config (单行，全局额度)
```

## 3. FIFO 循环存储策略

### 3.1 计算“使用量”

`used = Σ(position_samples.image_bytes + feature_bytes + 256B 行开销)`。
用户日志、日志图片、物品档案、`tracks` 最小摘要、最后一次确认证据**不计入**位置学习配额，也不被淘汰。

### 3.2 淘汰顺序

1. 新样本写入（先标记 `protected=1` 如为最新证据；同一物品旧样本取消 protected）；
2. 若 `used > max_storage_bytes`：按 `COALESCE(observed_at_utc, created_at_utc) ASC, id ASC` 取**未 protected** 的最早样本删除；
3. 删除对应 `roi_path`（仅 `data/memory_fifo/` 下由本模块拥有的文件），并更新使用量；
4. 循环直到满足额度或没有可淘汰样本（最多 10000 次防死循环）；
5. 若单条样本本身大于额度：保留该样本并写 `over_quota=true` 警告，不无限清理。

### 3.3 受保护数据（FIFO 永不淘汰）

- `tracks` 物品档案与 2.1 最小长期状态摘要；
- `user_logs` 及其图片；
- 每件物品最后一次确认出现的证据截图（`position_samples.protected=1`）；
- 用户固定/收藏内容（本轮先保留字段 `is_pinned`，FIFO 忽略 pinned）。

### 3.4 习惯统计随淘汰更新

统计必须基于**当前保留样本**实时计算，不缓存“完整历史”：
- 位置频次、最常见位置；
- 时间段分布（按本地小时分桶）；
- 位置转移次数；
- 移动间隔（来自 `memory_events`，不受 FIFO 影响）；
- 样本量不足（如 <5）时输出 `insufficient_samples=true`，不给确定性结论。

## 4. 长期移动事件生命周期

```
确认观测(matched/manual, 质量可用, 时间可信)
  → 与 tracks.last_confirmed_region_id 比较
    ├─ 相同：仅更新 last_confirmed_seen_at / last_seen_location / evidence
    └─ 不同：创建 memory_events(kind=move)
         gap_days = moved_at - last_confirmed_move_at（若有）
         更新 tracks.last_confirmed_move_at/location/event_id
         若 gap_days >= long_gap_threshold_days（配置，默认暂定 180，300 只是示例）
           → 首页长期记忆卡片（event_id 稳定）
```

### 4.1 防误触发

- 身份不确定（ambiguous/pending）不生成；
- 质量不可用/低质量帧不生成（继续使用质量门控）；
- 时间戳缺失/异常（非 UTC、早于上次确认）不生成；
- 同一 `evidence_detection_id` 建卡幂等（dedupe_key UNIQUE）；
- 同一位置变化不重复建卡；
- 不归因用户本人移动，文案使用“再次移动/位置发生变化”。

### 4.2 与日志关联

- 事件详情按 `object_id` 查询日志：`related_event_id` 明确关联的优先；
- 否则按日志 `created_at_utc` 与**上一次移动时间**接近（窗口可配置，默认 ±14 天）作为“可能相关”，文案必须显示“仅为时间接近，未确认关联”；
- 没有日志时不虚构内容，事件仍可展示。

### 4.3 首页展示

首页长期记忆卡片（`gap_days >= threshold` 且 `status=active`）：
- 标题：“时隔 {gap_days} 天，{物品名}再次移动了”
- 上次移动日期、本次移动日期、当前观察图片、相关旧日志预览（有则展示，无则省略）
- 点击进入物品档案，显示移动前后位置、证据截图、相关日志。

卡片去重：同 `memory_events.id` 只出现一次；`dismissed` 后不再出现（可追踪）。

## 5. 迁移与回滚

- 迁移方式：`schema.sql` 使用 `CREATE TABLE IF NOT EXISTS` 新增表；`tracks` 新列通过 `Database._ensure_column` 补列；`PRAGMA user_version=5`。
- 迁移前备份：复制 `data/findy.sqlite` 到 `data/backups/findy-<timestamp>.sqlite`（运维命令，不自动删旧备份）。
- 回滚：停止服务 → 恢复备份数据库 → 新表/新列未被旧代码使用，可安全共存；不删除用户日志与图片。
- 所有新列 nullable，旧数据无摘要时首次确认观测会建立 baseline（不生成事件）。

## 6. 配置项（默认值需实测后确定）

| 配置 | 默认 | 说明 |
|---|---|---|
| `memory.default_storage_bytes` | **268435456（256 MB）** | 实测（`tools/measure_memory_sizes.py`，旧 demo DB 49 条检测）：单样本中位 **7,039 B**、均值 **7,821 B**（ROI 副本中位 5,247 B + embedding 1,536 B + 256 B 行开销）；256MB ≈ 34,320 样本 ≈ 按 200 样本/天约 **172 天**。系统默认值在配置中集中定义，可按用户设置覆盖。 |
| `memory.max_storage_bytes` | 同默认 | 用户可改 |
| `memory.warning_threshold` | 0.9 | 接近上限提示 |
| `memory.eviction_policy` | FIFO | 固定 |
| `memory.long_gap_threshold_days` | 180 | 300 只是示例，可配置 |
| `memory.log_link_window_days` | 14 | 日志时间接近窗口 |

## 7. 测试清单（阶段 B/C/F）

详见实施提交中的 `tests/test_position_memory.py`、`tests/test_memory_events.py`、`tests/test_user_logs.py`：
FIFO 边界/单条大于额度/保护样本/用户日志不受影响/统计随淘汰变化/300 天间隔计算/同观测幂等/时间异常/质量异常/日志关联窗口/软删除/迁移兼容。
