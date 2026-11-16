# 网页 P0：数据来源真实化与假控件清理（阶段 5 第一步）

- 日期：2026-11-16（Asia/Shanghai，非高峰窗口）
- 依据：`docs/audit/web_pages.md` §0.2 / §7 / §8.2（P0 清单）
- 改动：`web/static/app.js`、`web/static/warm.css`、5 个产品页 HTML（仅文案/来源展示，未改信息架构）
- 验证：Playwright + Chromium 实机浏览器检查 **29/29 PASS**；`pytest tests` = 170 passed（含 `tests/test_summary_today.py` 3 项、`tests/test_identity_v3.py` 5 项）；`node --check app.js` OK
- 证据截图：`docs/evidence/web-p0/observe-provenance-banner.png`、`docs/evidence/web-p0/items-source-badges.png`、`docs/evidence/web-p0/items-pending-confirm.png`、`docs/evidence/web-p0/home-today.png`、`docs/evidence/web-p0/observe-quality.png`、`docs/evidence/web-p0/item-detail-events.png`

## 1. 本次修掉的不真实点

| 问题（web_pages.md 证据） | 修复 |
|---|---|
| 五个产品页没有统一来源横幅，`observe.html:88` 静态写死“真实设备” | 所有页面动态渲染 `#provenance-banner`：真实设备=绿色“真实设备采集”；回放=琥珀色“图片回放演示（DEMO_SIMULATED），不是真实设备画面”并链接 `/workbench`；上传=“用户上传图片 · 非实时”；服务不可用=红色提示。数据来自 `/api/status.source` |
| `/observe`、`/timeline` 顶部“全部设备”是无事件的静态 chip | 替换为 `#source-pill`，显示当前采集源（图片回放 / ESP32 真机 / 上传图片） |
| `/items` “最近发现 ⌄”假排序控件 | 改为“按最近观测排序”（描述真实排序，不再伪装可点下拉） |
| `/search` “最近优先 ⌄”假排序 + 禁用的“自定义时间” | 改为“按相关度排序”；移除不可用的自定义时间按钮（其余时间范围筛选真实可用，保留） |
| 物品卡片无来源 badge，回放与真机不可区分 | 每个物品卡渲染 `source-badge`（数据来自 `/api/objects[].source_kind`，取该物品最近一次观测来源） |
| `/observe` 读取最近抓拍失败被伪装成“还没有抓拍记录” | `loadLatestCapture()` 区分失败与空：失败时显示“读取最近抓拍失败：本地服务不可用，页面数据可能过期”，并写 `capture-status` / `capture-summary` |
| 身份 v2 灰区挂起只有 API，用户无法在页面确认 | `/items` 新增“待确认关联”区：展示裁图、类别、置信度、来源、候选物品与相似度；提供“确认是同一件 / 不是同一件（新建档案）”，调用 `/api/links/{id}/confirm|reject`，处理成功后刷新物品库与待确认列表 |
| 首页完全没有产品数据（web_pages.md §0.2 第 2 条） | 新增 `GET /api/summary/today`（按**入库时间**统计今日抓拍/见过物品/新物品/待确认/最新物品/最近身份事件）；首页新增“今天”区展示真实统计、最新 3 件物品、最近事件，并在文案中明确“回放数据拍摄时间可能是历史时间” |
| 抓拍质量门控结果只在 API 中，用户看不到低质量/跳过检测的原因 | `/observe` 新增质量徽标：不可用帧显示“质量不可用 · 已跳过检测”（红），过曝/模糊等提示“质量提示：过曝、模糊”（琥珀）；识别摘要文案同步说明质量原因，避免把“没检测到”误读为“没有物品” |
| 身份变更（新建/匹配/自动确认/合并）只在数据库事件里，用户在物品详情看不到 | 物品详情新增“身份变更记录”：展示最近 6 条 `track_events`（类型、时间、方法：用户确认/强证据自动确认、相似度；新建事件不显示无意义的相似度） |
| `/search` 默认把全库物品当“查找结果”，与 `/items` 重复 | 默认不再渲染全库列表：显示“输入问题开始查找”引导（指向 `/items` 浏览）；只有输入问题或选择分类/时间筛选后才展示结果 |

## 2. 浏览器实测（隔离实例，非 8765）

隔离实例：`127.0.0.1:8770`，`config=.tmp/webcheck.yaml`（replay + MockDetector + temp DB，避免污染现有数据）。检查脚本：`.tmp/webcheck.py`（临时，未入库）。

| # | 检查 | 结果 |
|---|---|---|
| 1 | 首页出现来源横幅 | PASS |
| 2 | 首页横幅标注 `DEMO_SIMULATED` | PASS |
| 3 | `/observe` 来源 pill 绑定真实状态（“图片回放”） | PASS |
| 4 | `/observe` 横幅为回放演示 | PASS |
| 5 | `/observe` 无假“全部设备” | PASS |
| 6 | 抓拍成功写入（回放源） | PASS |
| 7 | `/items` 移除假“最近发现” | PASS |
| 8 | `/items` 显示真实排序说明 | PASS |
| 9 | 每件物品有来源徽标 | PASS（4/4） |
| 10 | 来源徽标为“回放” | PASS |
| 11 | `/search` 移除假“自定义时间” | PASS |
| 12 | `/search` 无假“最近优先” | PASS |
| 13 | `/timeline` 无假“全部设备” | PASS |
| 14 | `/timeline` 有来源横幅 | PASS |
| 15 | 浏览器无 console error | PASS |
| 16 | `/items` 显示待确认关联区 | PASS |
| 17 | 待确认区计数为 1 | PASS |
| 18 | 待确认卡片有拒绝按钮 | PASS |
| 19 | 点击“不是同一件（新建档案）”后待确认区消失（真实调用 reject API） | PASS |
| 20 | 首页“今天”有 4 项统计 | PASS |
| 21 | 今日入库计数为 2（真实抓拍 2 帧） | PASS |
| 22 | 文案标注入库时间口径 | PASS |
| 23 | 首页“今天”展示最新物品 | PASS |
| 24 | 黑帧上传被质量门控判为不可用（真实 `/api/observe` + 质量评估） | PASS |
| 25 | `/observe` 显示“质量不可用 · 已跳过检测”徽标 | PASS |
| 26 | 物品详情打开并显示“身份变更记录” | PASS |
| 27 | 物品详情显示 `track_events`（新建物品） | PASS |
| 28 | `/search` 默认显示查找引导（不再默认全库列表） | PASS |
| 29 | `/search` 默认结果计数为“输入问题开始查找” | PASS |

截图可见：回放横幅 + “图片回放” pill + 卡片“回放”徽标；页面不再把回放数据说成真实设备。图片内容为仓库既有 COCO 公开演示图（`data/demo_frames`，DEMO_SIMULATED），不含用户真实桌面。

## 3. 仍存在的 P0/P1 问题（未做，不要当成已完成）

1. **四页信息架构尚未重构**：本次只做“真实化/去假控件 + 首页今天 + 搜索默认引导”，“/”仍以品牌 Hero 为主、`/observe` 与 `/timeline` 仍重复（web_pages.md §6 拆页方案未实施）。
2. **pending 确认入口已接入 `/items`**（确认/拒绝可用），但尚未在 `/observe`/`/search` 暴露，也没有批量确认与候选二选一 UI；物品库合并入口仍未接。
3. **物品详情仍未展示 quality / 处理耗时 / 来源混合警告的完整字段**（API 已提供）。
4. **“最近观测排序”是静态说明**，没有实现可切换排序；属于文案诚实化，不是功能。
5. 首页“今天”按**入库时间**统计（不是拍摄时间）；回放演示的拍摄时间可能旧，文案已如实说明，不能当作“今天真实看到”。
6. 未做移动端截图复验（上轮审计有移动端截图；本次改动在 1440×900 验证，移动端布局沿用原响应式规则；待确认卡片/今日统计有移动端降级样式但未实机验证）。
7. 浏览器验收中的 pending 记录是**为 UI 验证构造的数据**（直接写本地隔离 DB），真实“灰区→确认/拒绝”链路由 `tests/test_identity_v2.py` 的 API 测试覆盖；不能把该 UI 检查当作真实采集流程证据。
8. 身份事件（track_events）只在身份 v2 之后产生；旧库历史事件为空，首页“最近事件”会隐藏而不是伪造。

## 4. 下一步（阶段 5 P0/P1）

1. 网页接入 pending 确认/拒绝（items 或独立“待确认”区），并展示 `identity.pending_links`。
2. 物品详情展示 quality flags、`track_events`（合并/确认历史）。
3. 按 `web_pages.md` §6 拆页：首页=今天/变化/待确认；items=物品库（合并/改名）；search=结论+证据；log=合并 observe+timeline；settings=设备/隐私/云端授权。
4. 首页真实数据：`GET /api/summary/today`（需后端新增）。
5. 移动端 390×844 复验与可访问性检查。

## 5. 复现

```powershell
# 隔离实例（MockDetector + replay，不污染 data/findy.sqlite）
$env:FINDY_MOCK_ANNOTATIONS='[{"class_zh":"杯子","confidence":0.9,"bbox_px":[80,120,260,300]}]'
.\.venv314\Scripts\python.exe -m findy --config .tmp\webcheck.yaml serve --port 8770
# 浏览器检查（Anaconda 环境内有 Playwright + Chromium 1254）
D:\Anaconda3\python.exe .tmp\webcheck.py http://127.0.0.1:8770 .tmp_store\webcheck
# 期望：15/15 PASS
```
