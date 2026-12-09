# 首页长期记忆 / 物品日志 / 存储设置：网页实施与浏览器验收

- 日期：2026-11-16
- 代码：`web/index.html`、`web/items.html`、`web/settings.html`、`web/static/app.js`、`web/static/warm.css`、`findy/api.py`（页面路由）
- 隔离实例：`127.0.0.1:8770`（MockDetector + replay + 临时 DB，未污染 `data/findy.sqlite`）
- 浏览器验收：**51/51 PASS**（Playwright + Chromium 1254，无 console error）
- 证据截图：`docs/evidence/memory/home-memory.png`、`item-logs.png`、`settings-storage.png`、`object-create.png`

## 1. 首页长期记忆卡片

- 数据：`GET /api/memory/events/long-term`（后端仅返回 `gap_days >= long_gap_threshold_days` 且 `status=active` 的确认移动事件）。
- 卡片文案：“时隔 {gap_days} 天，{物品名}再次移动了”；展示上次移动日期、本次移动日期、当前位置、当前观察裁剪图。
- 旧日志：优先 `related_event_id` 明确关联；否则仅展示“与上次移动时间接近”的日志，并明确标注“仅时间接近，未确认关联”；无日志时省略，不虚构。
- 操作：`查看物品档案 →`（`/items?track=<object_id>` 自动打开详情）、`不再提醒`（POST dismiss，稳定 event_id；已关闭不再展示）。
- 无长期事件时显示空态说明，不展示假卡片。

## 2. 物品详情：位置变化 + 用户日志
- 位置变化：展示 `memory_events`（from→to、移动时间、距上次移动天数、长期记忆标记）。
- 用户日志：列表（文字、图片缩略图、创建时间、固定标记）；表单支持文字 + 可选 JPEG/PNG（≤10MB）；
  编辑（PATCH）、删除（软删除，DELETE）均调用真实 API；默认私密。
- 物品详情 API 同时返回 `last_confirmed_seen_at`、`last_confirmed_move_*`、`memory_stats`、`move_events`、`logs`。
- 浏览器实测：创建一条日志后详情出现，删除后消失（`item-logs.png`）。

### 2.1 用户主动登记物品（物品库）

- 表单：名称（≤60 字）、类别（来自 `config/objects.yaml` 目录）、描述/备注（≤1000 字）、照片（JPEG/PNG，≤10MB）；
- `POST /api/objects` 写入本地 `tracks`（`user_created=1`、`description`、`cover_image_path`），并用照片生成初始视觉特征；
- 建档照片保存在 `data/object_covers/`，受保护、不参与位置学习 FIFO；
- 物品列表用 `cover_url` 作为无检测图时的展示图；详情显示描述与建档照片；
- 限制：暂无档案编辑/删除接口；单张照片的视觉身份真实精度 NOT VERIFIED。设计见 `docs/design/object_profiles.md`。

### 2.2 物品日志页 `/logs`

- 跨物品的用户日志流：只展示 `user_logs`（用户主动记录），系统观察事件不混入；
- 顶部可按物品/标题/内容筛选；每条显示物品档案链接、正文、时间、图片缩略图；
- API：`GET /api/logs?limit=200`（join tracks/object_classes，排除软删除）；
- 浏览器验收 2 项；截图 `docs/evidence/memory/logs-page.png`。

## 3. 存储设置页 `/settings`- 展示：已使用/额度/剩余/样本数、进度条、接近上限提示；FIFO 说明；受保护数据说明。
- 设置：输入 MB 保存（PUT `/api/memory/storage`）、恢复默认（读取 `default_storage_bytes` 后 PUT）。
- 本地备份：“立即备份”调用 `POST /api/backup`，显示最近备份时间与份数；恢复只走 CLI（见 `docs/design/backup_restore.md`）。
- 浏览器实测：额度设为 128MB 后刷新；创建本地备份后状态更新（`settings-storage.png`）。
- 入口：物品库工具栏“存储设置”、首页长期记忆区“存储设置”、物品详情“存储设置”。

## 4. 浏览器验收（50/50 PASS，摘要）

新增检查：

| # | 检查 | 结果 |
|---|---|---|
| 1 | 首页显示长期记忆卡片 | PASS |
| 2 | 标题含“时隔 300 天” | PASS |
| 3 | 标注上次/本次移动 | PASS |
| 4 | 展示旧日志（明确关联） | PASS |
| 5 | 物品详情打开 | PASS |
| 6 | 物品详情显示身份事件 | PASS |
| 7 | 物品日志创建成功 | PASS |
| 8 | 物品日志删除成功 | PASS |
| 9 | 设置页显示存储使用量 | PASS |
| 10 | 存储额度真实保存为 128MB | PASS |
| 11 | 设置页显示已使用/额度 | PASS |
| 12 | 用户登记物品出现在列表 | PASS |
| 13 | 登记物品详情显示描述 | PASS |
| 14 | 登记物品显示建档照片 | PASS |
| 15 | 设置页可创建本地备份 | PASS |
| 16 | 物品档案改名成功 | PASS |
| 17 | 物品档案描述更新 | PASS |
| 18 | 归档物品从列表消失 | PASS |
| 19 | 疑似重复面板出现/有候选 | PASS |
| 20 | 确认合并后重复减少 | PASS |
| 21 | 日志页显示用户日志 | PASS |
| 22 | 日志页有日志卡片 | PASS |
| 23 | 日志页删除日志 | PASS |
| 21 | 日志页显示用户日志 | PASS |
| 22 | 日志页有日志卡片 | PASS |
| 23 | 日志页删除日志 | PASS |
| — | 其余 27 项（来源横幅/质量/待确认/首页今天/查找默认引导/时间线） | PASS |

## 5. 诚实边界（不要误读）

1. 浏览器验收中的“300 天长期记忆卡片”是在**隔离测试 DB 中注入的事件**（便于验证 UI 渲染）；事件时间差计算本身由 `tests/test_memory_events.py` 与 `tests/test_memory_api.py` 用真实后端逻辑验证（`timedelta(days=300)` → `gap_days=300.0`）。**不能把该截图当作真实 300 天历史数据。**
2. 当前抓拍源是 replay + MockDetector（DEMO_SIMULATED）；首页/设置页顶部有回放横幅，未冒充真机。
3. 真实 ESP32 未上电：移动事件由真实设备长时间运行触发的完整链路 **NOT VERIFIED**。
4. 移动检测基于“区域变化 + 已确认身份（matched/new/用户确认）”；没有三维位置，不代表精确坐标。
5. 用户日志图片保存在本地；本轮未做云端同步/分享。

## 6. 复现

```powershell
# 隔离实例（MockDetector + replay，临时 DB）
$env:FINDY_MOCK_ANNOTATIONS='[{"class_zh":"杯子","confidence":0.9,"bbox_px":[80,120,260,300]}]'
.\.venv314\Scripts\python.exe -m findy --config .tmp\webcheck.yaml serve --port 8770
# 浏览器检查（Anaconda 环境内 Playwright）
D:\Anaconda3\python.exe .tmp\webcheck.py http://127.0.0.1:8770 .tmp_store\webcheck .tmp_store\webcheck\data\findy.sqlite
```

## 7. 本轮验收补充

- 浏览器最终：**51/51 PASS**（新增物品日志页 2 项）。
- 后端测试：`pytest tests` → **249 passed**（日志页 2 项、EXIF 1 项等）。
- 设计：`docs/design/backup_restore.md`、`docs/design/duplicate_audit.md`。
- 真实设备/真实图像上传仍未验证；本页截图中的回放数据均标 DEMO_SIMULATED。
