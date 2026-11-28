# 位置记忆循环存储实施与验收报告（阶段 B 实现）

- 日期：2026-11-16
- 设计：`docs/design/position_memory.md`
- 代码：`findy/position_memory.py`、`findy/memory_events.py`、`findy/user_logs.py`、`findy/pipeline.py`、`findy/api.py`、`findy/schema.sql`、`findy/config.py`
- 测试：`tests/test_position_memory.py`（7）、`tests/test_memory_events.py`（7）、`tests/test_user_logs.py`（6）、`tests/test_memory_api.py`（4）
- 全量测试：`pytest tests` → **223 passed**（2026-11-16 复跑）

## 1. 实现的存储模型

新增表（`user_version=5`）：

| 表 | 作用 | 是否参与 FIFO |
|---|---|---|
| `position_samples` | 位置学习样本（ROI 副本 + 特征字节 + 区域/时间） | ✅ 参与 |
| `memory_events` | 同一物品确认移动事件；`gap_days` 为两次移动间隔；`status/seen/dismissed` 支持卡片关闭 | ❌ 不参与（长期状态） |
| `user_logs` | 用户日志与图片、`related_event_id`、软删除 | ❌ 永不清理 |
| `memory_storage_config` | 用户可设的位置学习额度（单行） | — |
| `tracks` 新列 | 最小长期状态摘要（last_confirmed_seen_at / last_seen_location / evidence / last_confirmed_move_*） | ❌ 不参与 |

## 2. 默认额度的真实数据依据

`python tools/measure_memory_sizes.py --db data/findy.sqlite` 实测（旧 demo DB，49 条检测）：

| 指标 | 实测 |
|---|---:|
| ROI 裁剪图中位 | 5,247 B |
| embedding 中位 | 1,536 B |
| 单样本中位（含 256B 行开销） | **7,039 B** |
| 单样本均值 | 7,821.5 B |
| P95 | 18,277 B |
| 256 MB 估算容量 | ≈ 34,320 样本 |
| 按 200 样本/天 | ≈ **172 天** |

因此默认额度采用 **256 MB**（可在设置页/API 修改，1MB~64GB）。不是随意写死的常量：代码里是配置默认值，且文档引用了本测量。

## 3. FIFO 行为与保护（代码事实）

- 写入新样本时：同物品旧样本取消 `protected`，新样本标记 `protected=1`（每件物品最后一次确认证据）。
- 超额度时按 `COALESCE(observed_at_utc, created_at_utc) ASC, id ASC` 删除未保护/未 pinned 样本，并只删除 `data/memory_fifo/` 下由本模块拥有的 ROI 副本；最多循环 10000 次防止死循环。
- 单条新样本本身大于额度：保留该样本并返回 `over_quota=true`，不无限清理。
- 用户日志/日志图片/物品档案/最小摘要从不进入 FIFO 查询；测试 `test_user_logs_and_images_survive_fifo` 验证 20 次淘汰后日志与图片仍存在。
- 统计 `stats()` 每次基于**当前保留样本**计算，返回 `based_on=current_retained_samples`，样本<5 时 `insufficient_samples=true`。

## 4. 迁移与回滚验证

- 迁移：`schema.sql`（CREATE TABLE IF NOT EXISTS）+ `_ensure_column` 补 `tracks` 新列 + `PRAGMA user_version=5`。
- 在旧 demo DB 副本（user_version=2）上实测：迁移后 `user_version=5`，新增 7 张表（含 pending_links/track_events/cloud_outbox 等历史迁移），`tracks` 7 个新列齐全，原有 10 captures/49 detections/6 tracks 数据保留。输出 `MIGRATION OK`。
- 回滚：停止服务 → 恢复迁移前备份（复制 `data/findy.sqlite`）→ 新表/新列对旧代码无影响；不删除用户日志/图片。

## 5. 边界与未验证项

- **NOT VERIFIED（真实设备）**：所有实现基于本机 SQLite/测试与隔离浏览器实例；ESP32 真机未上电，未验证真机长时间运行下的 FIFO 行为。
- **NOT VERIFIED（真实长期数据）**：没有真实的 300 天跨期数据；300 天场景由测试构造的真实事件时间（`timedelta(days=300)`）验证计算，UI 卡片截图使用隔离 DB 注入事件（已在报告中标注，不冒充真实历史）。
- 样本只由 matched/new/用户确认写入；ambiguous/pending 不写，避免低置信数据污染位置学习。
- FIFO 不删除 detections/captures 原图（证据链保留）；位置学习 ROI 副本才参与淘汰。
- 用户日志图片为本地文件；本轮未做云端同步（遵循用户授权边界）。

## 6. 复现命令

```powershell
cd D:\Findyy
.\.venv314\Scripts\python.exe -m pytest tests/test_position_memory.py tests/test_memory_events.py tests/test_user_logs.py tests/test_memory_api.py -q
.\.venv314\Scripts\python.exe -m pytest tests -q
.\.venv314\Scripts\python.exe -X utf8 tools\measure_memory_sizes.py --db data\findy.sqlite
# 迁移副本验证（不会修改 data/findy.sqlite）：
#   copy data/findy.sqlite .tmp_store/migration_test.sqlite
#   调用 Database(path).init_schema() 后检查 user_version=5 / 新表 / 新列
```
