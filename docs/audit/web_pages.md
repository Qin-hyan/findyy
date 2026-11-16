# Findy 产品网页审计与信息架构重构方案

- 日期：2026-11-16
- 审计对象：`web/index.html`、`web/items.html`、`web/search.html`、`web/timeline.html`、`web/observe.html`、`web/workbench.html` 及 `web/static/{app.js,workbench.js,main.css,styles.css,warm.css,workbench.css}`
- 代码基线：分支 `dev/esp32-mainline`，commit `da8f951`（2026-11-16）
- 运行基线：本机 `127.0.0.1:8765`（`findy serve`，审计期间只读访问；副作用见 §0.3）
- 数据库基线：`data/findy.sqlite` 当前只有 **10 帧抓拍、49 条检测、6 条轨迹**，全部 `source_kind=replay`，时间集中在 **2026-10-28 10:00–10:25**；`acceptance_runs=0`、`acceptance_events=0`、`feedback=0`
- 视觉证据：本轮用 Chromium 1254 在 1440×900 与 390×844 下截取 6 个页面，保存在 `.tmp/audit_shots/`（`.tmp/` 已 gitignore，不进入仓库）；桌面/移动端页面均无 page 级横向溢出，console error 为 0
- 历史文档只作背景，不作为页面行为依据：`docs/PROJECT_STATUS.md`、`docs/full-site-redesign.md`、`docs/evidence/*`。其中 `docs/full-site-redesign.md` 的描述与实际页面已出现漂移（见 §5.4）

---

## 0. 执行摘要

### 0.1 一句话结论

**四个产品页（最近观察 / 找找物品 / 我的物品 / 观察时间线）不是四个任务，而是同一份 SQLite 数据的四个容器**：同一批物品（`/api/objects`）在「我的物品」球体、网格、「找找物品」默认列表里反复出现；同一批抓拍（`/api/captures`）在「最近观察」首图、最近记录、「观察时间线」里反复出现。页面差异主要由**容器形态**（大图 / 筛选栏+卡片 / 3D 球 / 时间轴）承担，而不是由**用户任务**承担，因此用户感知为“四个页面像同一个功能”。首页则走向另一个极端：只有营销 Hero + 搜索框，不呈现任何本机数据，与产品数据完全脱节。

### 0.2 五个关键事实（全部可从当前运行实例复核）

1. **当前所有展示内容都是 replay 演示数据**：`/api/status` 返回 `source.type=replay`、`provenance={"replay":10}`、`replay_remaining=6`；DB 中 10 帧全部 `source_kind=replay`。但五个产品页没有统一的“当前为回放演示”横幅；`items` 页甚至完全没有来源标识。
2. **首页没有产品数据**：`loadHome()` 只绑定搜索跳转和轮播（`web/static/app.js:1698-1711`）；`/api/status` 每 6 秒轮询（`app.js:2269-2278`）但首页没有任何状态 DOM 可写，失败也不可见。
3. **“我的物品”同页重复同一份列表**：默认同时渲染 3D 球体与全部物品网格（`items.html:58-81` + `app.js:1642-1643`），移动端实测 **30 个球体 tile + 6 个网格 tile**；球体只是同一 6 件物品的视觉复制，不是第二视图。
4. **“找找物品”默认不是“查找”，而是物品库列表**：未输入时用 `/api/objects` 直接渲染“最近记住的 6 件物品”（`app.js:725-749`、`702-723`），与“我的物品”网格同源、同字段、同裁剪图、同统计。
5. **“最近观察”和“观察时间线”是同一抓拍流的两个裁剪**：前者取 `limit=1` 大图 + `limit=6` 列表（`app.js:526`、`1776`），后者取 `limit=12`（`app.js:2092`），两边都按日期分组、都用同一套 `timelineDayMeta/timelineSourceBadge`，且都要为每条记录再发一次 `/api/captures/{id}`（`app.js:1785`、`2116`）。

### 0.3 审计副作用（如实记录）

- 为核对“查找页真实查询路径”，本轮用浏览器打开过一次 `/search?q=键盘在哪？&autorun=1`（桌面 + 移动各一次），该页面会自动执行 `POST /api/query`，因此 `query_log` 新增 2 行：`id=4,5`，`raw_text=键盘在哪？`，`created_at_utc=2026-11-16T01:40:51Z / 01:41:04Z`。这是系统正常的查询日志写入，**未新增/修改抓拍、轨迹、检测、验收数据**（`acceptance_runs/events` 仍为 0）。除此之外未调用 `POST /api/capture`、`/api/service/*`、`/api/acceptance/*`，未改库文件。
- 审计服务如需继续使用，可直接复用当前 8765 进程；本轮未重启、未停止它。

---

## 1. 审计方法与证据口径

### 1.1 证据口径

- 页面行为以实际 HTML/JS 为准，逐条给出“文件:行号 / 选择器”。
- “真实”分四类标注：
  - **真实(DB)**：当前 SQLite 记录直接产生，可在 API 响应中看到；
  - **真实(回放)**：结构上是真实 DB 记录，但 `source_kind=replay`，不是用户真实设备/真实场景数据；
  - **客户端派生**：由真实响应在前端聚合/过滤/格式化，不是独立数据源；
  - **静态/假承诺**：写死在 HTML/CSS/JS，或控件不可用、与后端事实不符。
- 无法确认的写 `NOT VERIFIED`。

### 1.2 当前运行数据快照（2026-11-16 只读查询）

| 对象 | 实测值 | 证据 |
|---|---|---|
| 抓拍 | 10 帧，`2026-10-28 10:00:00`–`10:25:00`，全部 `source_kind=replay`、`status=ok` | `/api/captures?limit=20`；`findy/schema.sql:43-69` |
| 检测 | 49 条；`matched=43`、`new=5`、`ambiguous=1` | `/api/captures/6`；DB `detections` |
| 轨迹/物品 | 6 条 active：手机 1、笔记本电脑 1、鼠标 1、**键盘 3** | `/api/objects`；DB `tracks` |
| 相机/区域/词表 | 1 台相机、3 个区域、23 个 object_class | DB `cameras/regions/object_classes` |
| 采集源 | `type=replay`、`configured_type=replay`、`replay_remaining=6`、`esp32_url=null` | `/api/status.source` |
| 图像文件 | 10/10 抓拍图存在，49/49 裁剪图存在 | DB `file_path/crop_path` 文件检查 |
| 查询/反馈/验收 | `query_log=3`（审计前）、`feedback=0`、`acceptance_runs=0` | DB |
| 时间同步 | 10 帧 `time_synced=1`，`time_source=file_mtime`（回放文件时间）；`time_ago` 均为“18 天前” | `/api/objects`；DB `captures.time_source` |

> 这组数据说明：**页面确实在展示真实的 DB 记录，但这是 18 天前的回放演示库，不是“今天”的真实设备数据**。当前 UI 没有把这件事讲清楚。

### 1.3 页面尺寸实测（full-page）

| 页面 | 桌面 1440 宽 | 移动 390 宽 | 备注 |
|---|---|---|---|
| `/` | 988px | — | 仅 Hero 一屏 |
| `/observe` | 1649px | 1795px | 大图 + 6 条最近记录 |
| `/search`（默认） | 1500px | 2933px | 移动端筛选栏占 270px，结果从 604px 才开始 |
| `/search?q=键盘在哪？` | 1099px | — | 回答 + 3 条结果 |
| `/items` | 1300px | 1418px | 球体 + 6 格网格 |
| `/timeline` | 1615px | — | 10 条观察 |
| `/workbench` | 3743px | 6097px | 内部工具，信息密度高 |

---

## 2. 全站公共外壳（四个产品页“像同一个功能”的第一层原因）

四个产品页 + 首页共享同一套顶栏、导航、头像、背景、页脚与页面骨架，这不是“视觉一致性”，而是**结构同质化**：

| 公共部件 | 位置 | 作用/事实 |
|---|---|---|
| 顶栏 + logo | `index.html:21-39`；`items.html:21-39`；`search.html:21-39`；`observe.html:21-39`；`timeline.html:21-39` | 5 个页面完全相同的 header 结构与导航项 |
| 导航 5 项 | 同上 `26-32` | 首页 / 最近观察 / 找找物品 / 我的物品 / 观察时间线；**没有“设置/设备”入口** |
| 装饰头像 | 同上 `33-37`；`warm.css:216-230` | 无账户系统、无登录；纯静态装饰，暗示不存在的用户中心 |
| 统一背景图 | `warm.css:3450-3458`（`body.app-main:not(.home-page)`） | 除首页外四页共用 `findy-universal-background.png` + 84%–94% 暖白遮罩 |
| 页面骨架 | `warm.css:233-237`（`.app-page`，`--site-max:1500px`） | 四个产品页同宽、同 padding、同标题样式 |
| 页脚 | `index.html:66-69`、`items.html:94-97`、`search.html:101-104`、`observe.html:124-127`、`timeline.html:60-63` | 同一句“本地运行/不上传/仅供参考”，外加唯一 `/workbench` 入口 |
| 统一暖色卡片语言 | `.result` `warm.css:2016`、`.object-tile` `2441`、`.timeline-event-card` `2894`、`.observe-row` `1736` | 都是“圆角暖白卡片 + 左缩略图 + 右侧两行文案”，没有为各页定义不同的信息形态 |

**结论**：用户进入任意一页，看到的都是“同一顶栏 + 同一背景 + 同一标题 + 同一张张缩略图卡片”。页面差异只剩下“卡片排成网格、排成时间轴、放成球形、配一个搜索框”。这就是“四页看起来像同一功能”的直接视觉原因。

---

## 3. 逐页审计

### 3.1 首页 `/`（`web/index.html`）

**用户任务假设（现状）**：品牌落地页 + 搜索入口，回答“Findy 是什么/怎么开始问”。

**信息层级与主操作**

1. Hero 背景轮播（两张静态产品摄影）
2. 主标题“Findy，记住你的物品” + 副标题“自然界的Ctrl+F”
3. 唯一输入框 + 提交箭头；提交后跳 `/search?q=...&autorun=1`
4. 底部监管文案与 `/workbench` 链接

主操作：输入问题并跳转查找页。

**API 调用**

| 触发 | 调用 | 参数 | 数据表 | 结果 |
|---|---|---|---|---|
| 每 6s | `GET /api/status` | 无 | `captures/tracks/detections` 的聚合 + 配置 | 无可见渲染（`app.js:235-289` 只写 `pill-*`，首页不存在这些 id；`setPill` 静默返回） |
| 表单提交 | 前端跳转 `/search?q=&autorun=1` | q | 无 | 不直接请求 API（`app.js:1703-1708`） |

**真实数据 / 静态装饰**

| 区块 | 选择器/行号 | 判定 |
|---|---|---|
| Hero 两张背景 | `index.html:43-44`；`warm.css:451-462` | **静态**品牌产品图，不是抓拍、不是用户数据 |
| 轮播圆点 | `index.html:59-62`；`app.js:1648-1696` | 静态内容 + 真实交互（6s 自动切换） |
| 搜索框 | `index.html:50-56` | 真实跳转，但不是查询执行 |
| 头像 | `index.html:33-37` | **静态装饰**，无账户 |
| 页脚“本地运行·不上传” | `index.html:67` | 与代码一致：全站无外链（grep `https?://` 只命中 workbench 示例文本），但属于静态声明 |
| 本机概览/最近观察 | 无 | 已在改版中删除（`docs/full-site-redesign.md:72`），**首页不回答“今天有什么变化”** |

**空/错误/加载**：无。首页没有数据依赖，也没有 loading/error 状态；服务不可用时首页完全无感。

**移动端**：Hero 最小高度 `max(720px, 100vh-96px)`（`warm.css:3936-3939`），搜索框满宽（`3983-3992`），可用；但手机首屏几乎只有营销图，无法确认设备/数据状态。

**结论**

- 首页是“营销页”，不是“产品首页”。用户登录后最关心的“今天有什么变化/有什么待确认”完全缺失。
- 搜索框与 `/search` 页重复：首页输入后跳转，查找页本身又有同样一个输入框（`search.html:48-55`），主操作被拆成两处入口。
- 若保留营销定位，应移到 `/welcome` 或在首屏下方折叠；产品首页必须给数据。

---

### 3.2 最近观察 `/observe`（`web/observe.html`）

**用户任务假设（现状）**：看“最近一帧 + 识别摘要”，并触发抓拍/自动采集。

**信息层级与主操作**

1. 页面标题 + 静态“全部设备”胶囊（`observe.html:42-50`）
2. 最近一帧大图 + 检测框 + 识别摘要悬浮层（`52-83`）
3. 右侧摘要：来源 badge、抓拍 id、时间、区域、识别物品列表、立刻抓拍/自动采集（`86-110`）
4. 最近记录：同日分组的 6 条历史抓拍（`113-121`），点击切换上方大图
5. 页脚

主操作：**立即抓拍**（`observe.html:105`，`app.js:2130-2132`）；次操作：开始/停止自动采集（`106`，`app.js:573-582`）。

**API 调用**

| 触发 | 调用 | 参数 | 数据表/文件 | 输出块 |
|---|---|---|---|---|
| 首次加载 | `GET /api/captures?limit=1` | limit=1 | `captures` | 取最新帧 id（`app.js:525-537`） |
| 之后 | `GET /api/captures/{id}` | id | `captures/detections/object_classes/regions` | 大图、检测框、摘要、右侧列表（`app.js:478-523`） |
| 首次 + 每次抓拍后 | `GET /api/captures?limit=6` | limit=6 | `captures` | 最近记录（`app.js:1773-1793`） |
| 每条记录 | `GET /api/captures/{id}` ×6 | id | 同上 | 每行物品/区域（`app.js:1785`） |
| 自动模式 | `GET /api/status` 每 6s | 无 | 聚合状态 | 按钮文字/可用态（`app.js:269-281`）；仅 autoRunning 时刷新抓拍（`2269-2276`） |
| 立即抓拍 | `POST /api/capture` | 无 body | 写 `captures/detections/tracks` | 成功后重新拉详情 + 状态 + 最近记录（`app.js:539-571`） |
| 自动采集 | `POST /api/service/start` / `stop` | 无 body | 服务状态 | 切换按钮（`app.js:573-582`） |
| 图像 | `GET /api/captures/{id}/image`、`GET /api/detections/{id}/crop` | id、thumb | 本地文件 | 大图/缩略图/裁剪图 |

**真实数据 / 静态装饰**

| 区块 | 行号/选择器 | 判定 |
|---|---|---|
| 大图、检测框、摘要、时间 | `app.js:478-523`、`167-223` | **真实(回放)**：来自 DB 与本地图片 |
| 摘要里的来源 badge | `observe.html:81`、`app.js:195-201` | 真实，但初始 HTML 写死 `src-esp32`/“真实设备”（`observe.html:88`）→ 首屏/失败时误报真机 |
| “全部设备” | `observe.html:46-49` | **静态假承诺**：不是按钮、无设备选择；DB 只有 1 台相机 |
| 最近记录列表 | `app.js:1714-1793` | **真实(回放)** |
| “识别摘要”悬浮层 | `observe.html:61-76` | 真实数据（检测列表） |
| “查看识别详情 →” | `observe.html:107`、`app.js:2135-2142` | 交互真实（打开摘要），但文案暗示“详情页”，实际只是同一摘要面板 |
| 页脚 | `observe.html:124-127` | 静态声明 |

**空/错误/加载**

- 加载：`observe.html:56`、`72`、`74`、`91`、`100`、`119` 都有“正在读取…”占位。
- 空：`app.js:175-185` 把无抓拍渲染为“还没有抓拍记录/点击立即抓拍开始记录”，合理。
- **错误混淆（重要）**：最新帧请求失败时直接 `showEmptyCapture()`（`app.js:526-529`），服务不可用会显示成“还没有抓拍记录”，而不是“读取失败”；只有最近记录区会显示“读取历史抓拍失败”（`app.js:1777-1779`）。同一页会出现“空状态 + 错误状态”并存。
- 抓拍失败有真实错误文案（`app.js:550-554`），但无重试按钮。
- 手动抓拍成功后会刷新列表（`app.js:559-561`）；**非自动模式下，其他来源新增的抓拍不会自动出现在页面**（轮询只在 `autoRunning` 时刷新，`app.js:2272-2276`）。

**移动端**：大图与摘要改为上下结构（`warm.css:3774-3777`），页面 1795px；可用，但“全部设备”仍是无功能胶囊。

**结论**：页面本身的数据是真实的（回放库），“抓拍/自动采集”是可执行的真实操作。问题在于：它是“最新帧查看器 + 抓拍控制台 + 迷你时间线”的混合体，与时间线页大量重叠；且默认写死“真实设备”，对回放数据不诚实。

---

### 3.3 找找物品 `/search`（`web/search.html`）

**用户任务假设（现状）**：自然语言提问 → 带证据的位置回答；同时兼做物品分类/时间筛选浏览。

**信息层级与主操作**

1. 大标题“找找你想要的物品”
2. 查询输入框 + 意图标签 + 提交（`search.html:48-55`）
3. 左侧筛选：物品类型计数、时间范围（`58-88`）
4. 右侧结果：结果计数、排序胶囊、回答区、结果卡片列表（`90-97`）

主操作：输入问题并提交（`app.js:751-775`）；筛选是次操作。

**API 调用**

| 触发 | 调用 | 参数 | 数据表 | 输出块 |
|---|---|---|---|---|
| 首次加载 | `GET /api/objects` | 无（后端默认 `limit=100,status=active`） | `tracks/detections/object_classes/regions` | 默认“最近记住的 N 件物品”+ 分类计数（`app.js:725-749`） |
| 提交查询 | `POST /api/query` | JSON `{text}` | 查询 `tracks/detections/captures/regions/query_log`；**写 `query_log`** | 回答文本、意图、notes、结果/事件（`app.js:751-819`） |
| 筛选 | 无 API | 前端 `state.searchCategory/searchRange` | 已加载结果 | 客户端过滤（`app.js:613-620`、`702-723`） |
| 深链 | `/search?q=...&autorun=1` | q | 同上 | 自动查询（`app.js:2223-2233`） |

**真实数据 / 静态装饰**

| 区块 | 行号/选择器 | 判定 |
|---|---|---|
| 回答文本/意图/notes | `search.html:51`、`95`；`app.js:777-819` | **真实(回放)**：由 `/api/query` 返回；含时间、区域、置信度、关联分 |
| 结果卡片 | `app.js:664-700` | **真实(回放)**：真实裁剪图、来源 badge、时间、区域、关联状态、观测次数 |
| 默认“最近记住的 N 件物品” | `app.js:702-723`（`715`） | **真实(回放)，但职责错位**：未查询时把物品库列表塞进查找页 |
| 分类计数 | `app.js:622-646` | **客户端派生**：来自已加载对象 |
| “最近优先 ⌄” | `search.html:93` | **静态装饰**：`span.sort-pill`，无点击事件 |
| “自定义时间” | `search.html:83-85` | 禁用控件（`disabled`），明确“暂未开放”；不假，但不应在演示页出现 |
| 意图标签 | `search.html:51` | 真实（`app.js:784`） |
| 筛选“最近一周/一月” | `search.html:77-82` | 真实客户端过滤，但只作用于当前最多 100 条对象（`app.js:613-620`），不是全库 |
| 示例问题/最近查询 | 无 | **未接入**：`/api/status.examples`、`/api/queries` 都可用但搜索页未使用 |

**空/错误/加载**

- 加载：`search.html:92`“正在读取本地物品库…”，查询时结果区“正在检索本地记忆…”（`app.js:762`）。
- 空：`app.js:717-720`“没有符合条件的记录”。
- 错误：`/api/objects` 失败显示“读取本地物品库失败，请确认本地服务正常”（`app.js:744-748`）；查询失败显示“查询失败：…”（`app.js:771-774`）。错误态真实，但无重试按钮。
- **默认态问题**：用户点进“找找物品”，在没提问前看到的是完整物品库列表（截图 `search_desktop.png`），会误以为这就是“查找”功能；查询后才切换为回答。这让“查找”和“我的物品”在首次使用体验上几乎相同。

**移动端**：筛选面板堆到结果上方，实测高约 270px（`warm.css:3785-3792`），结果区从 604px 才开始（实测），整页 2933px；筛选按钮高 32px（`warm.css:3821-3827`），小于 44px 触控目标。移动端“先看到一堆筛选、再看结果”。

**结论**：这是唯一真正执行“回答问题”的页面，但默认状态把它的身份抹掉了。回答区虽然真实，却是**小号文本块**（`#answer`），排在结果计数之后、卡片之前，视觉权重低于物品卡；“结论先行”没有做到。结果卡片的标题是**时间**（`app.js:691` `<h3>${timeLabel}</h3>`），不是物品名/结论，用户需要读小字才知道查到了什么。

---

### 3.4 我的物品 `/items`（`web/items.html`）

**用户任务假设（现状）**：浏览我记录过的物品；查看单件详情。

**信息层级与主操作**

1. 标题 + 视图切换（3D 球体 / 平铺视图，`items.html:42-56`）
2. 球体区：可拖拽旋转、点击选中、计数“共记录 N 件物品”（`58-69`）
3. 全部物品网格：计数、静态排序胶囊、物品卡（`71-81`）
4. 物品详情弹层：真实裁剪图、名称、区域、来源、观测次数、最近出现、最近观测记录、跳查找/时间线（`84-92`；`app.js:1442-1505`）

主操作：点击物品查看详情（`app.js:1367-1369`）；视图切换是次操作。

**API 调用**

| 触发 | 调用 | 参数 | 数据表 | 输出块 |
|---|---|---|---|---|
| 首次 + 每 6s | `GET /api/objects` | 无 | `tracks/detections/object_classes/regions` | 球体 + 网格 + 计数（`app.js:1610-1645`、`2271`） |
| 点物品 | `GET /api/tracks/{track_id}` | id | `tracks/detections/captures/link_candidates` | 详情弹层（`app.js:1442-1505`） |
| 图像 | `GET /api/detections/{id}/crop`、`/api/captures/{id}/image` | id | 本地文件 | 裁剪图/历史缩略图 |

**真实数据 / 静态装饰**

| 区块 | 行号/选择器 | 判定 |
|---|---|---|
| 球体 | `app.js:1271-1327` | **真实(回放)**，但 `orbCopiesFor` 把 6 件物品复制成 30 个 tile（`app.js:840-849`、`1297-1298`），视觉上像 30 件 |
| 网格 | `app.js:1329-1372` | **真实(回放)**：真实裁剪图、名称、时间、观测次数 |
| 计数“共记录 6 件物品” | `items.html:64`；`app.js:1641` | **真实但语义错误**：6 是 track 数；其中 3 条都是“键盘”，把同一物理物品拆成 3 件 |
| “最近发现 ⌄” | `items.html:76` | **静态装饰**：不是按钮、无排序逻辑 |
| “全部物品（6）” | `items.html:74`、`app.js:1333` | 真实计数 |
| 物品卡来源 | `app.js:1352-1366` | **缺失**：网格卡没有来源 badge（球体也没有），回放数据在此页与真机数据不可区分 |
| 详情弹层来源 | `app.js:1462`、`1485` | 有来源文本（如“图片回放”），但仍不是 badge；`candidates` 未展示 |
| 详情操作 | `app.js:1491-1494` | 只有“查找这个物品 / 观察时间线”，**没有改名、合并、确认/纠错**；后端已有 `label/merge/feedback` 但全站未使用（grep `web/static/*.js` 无 `/api/tracks/*/label`、`/api/tracks/merge`、`/api/feedback` 调用） |
| 页脚 | `items.html:94-97` | 静态声明 |

**空/错误/加载**

- 加载：网格 `items.html:79`、详情 `89`。
- 空：球体 `items.html:68`、网格 `app.js:1334-1336`“还没有记录到物品”。
- 抓取失败：网格“读取物品库失败，请确认本地服务正常”（`app.js:1618-1630`）；计数变 0 且球体空文案改为错误（`1621-1628`）。
- 详情失败：弹层内“读取物品详情失败：…”（`app.js:1501-1503`）。
- `/api/status` 失败在 items 页不可见（只写不存在的 `pill-db`，`app.js:286-288`）。

**移动端**：球体 350px + 网格 2 列同时显示（`warm.css:4204-4237`），页面 1418px；实测 30 个 orb tile 与 6 个 grid tile 并存。球体在触屏上可拖拽（`app.js` 的 pointer 事件），但没有“点击后滚到网格对应物品”的联动，30 个球体副本与 6 个网格物品之间没有语义关系。

**结论**：这是最接近“物品库”的页面，但没有承担“建档/编辑/确认”的职责：不能改名、不能合并重复轨迹、不能确认/纠错。它不是“我的物品”，而是“系统当前 track 列表的两种可视化”。

---

### 3.5 观察时间线 `/timeline`（`web/timeline.html`）

**用户任务假设（现状）**：按时间回看历史观察，展开证据。

**信息层级与主操作**

1. 标题 + 静态“全部设备”胶囊（`timeline.html:42-50`）
2. 日期分组的纵向时间线：日期头（今天/昨天/月日 + 星期 + 当天条数）、事件卡（缩略图、时间、来源、物品标签、区域/数量、展开箭头）（`52-57`；`app.js:1951-2078`）
3. 展开后：原图 + 检测框 + 识别证据列表 + 关联分 + “打开完整观察 →”（`app.js:1914-1949`）
4. 加载结束提示（`timeline.html:56`；`app.js:2126`）

主操作：展开某条观察看证据（`app.js:2014-2032`）；“打开完整观察”跳 `/observe?capture=id`。

**API 调用**

| 触发 | 调用 | 参数 | 数据表 | 输出块 |
|---|---|---|---|---|
| 首次 | `GET /api/captures?limit=12` | limit=12 | `captures` | 时间线帧列表（`app.js:2091-2127`） |
| 每条 | `GET /api/captures/{id}` ×12 | id | `captures/detections/regions/object_classes` | 每条证据、检测列表（`app.js:2113-2122`） |
| 轮询 | `GET /api/status` 每 6s；仅 `autoRunning` 时刷新时间线 | 无 | 聚合 | 状态/自动刷新（`app.js:2269-2278`） |
| 图像 | `/api/captures/{id}/image`、`/api/detections/{id}/crop` | id | 本地文件 | 缩略图/展开大图/裁剪图 |

**真实数据 / 静态装饰**

| 区块 | 行号/选择器 | 判定 |
|---|---|---|
| 日期分组、事件卡 | `app.js:1951-2078` | **真实(回放)** |
| 展开证据 | `app.js:1914-1949`、`1867-1912` | **真实(回放)**：原图、bbox、检测列表、关联分 |
| 最新标记 | `app.js:1980`、`warm.css:2926` | 真实（按排序第一条） |
| “全部设备” | `timeline.html:46-49` | **静态假承诺**：无设备筛选；只有 1 台相机 |
| “已加载全部记录/显示最近 12 条观察” | `app.js:2126` | 真实（但无“加载更多”，12 条是硬上限） |
| 页脚 | `timeline.html:60-63` | 静态声明 |

**空/错误/加载**

- 加载：`timeline.html:54`“正在读取历史抓拍…”。
- 空：`app.js:2102-2106`“还没有抓拍记录，先去最近观察抓拍一张”。
- 错误：`app.js:2095-2099`“读取历史抓拍失败，请确认本地服务正常”。
- 结束态：`app.js:2126` 区分“全部记录”/“最近 12 条”。
- 刷新：只有在自动采集运行时才轮询刷新（`app.js:2277`）；手动抓拍后时间线不会自己出现新记录，需要刷新页面。
- **证据重复**：同一次抓拍在“最近观察”首图、最近记录、时间线各出现一次；时间线内部还有 replay 造成的重复时间戳（10:00、10:05、10:10、10:15 各有两条），用户看到 10 条“几乎一样”的观察。

**移动端**：最新事件放大、缩略图 92–100px、证据区单列（`warm.css:3867-3896`），可用；但同样存在“全部设备”假胶囊和长列表无分页。

**结论**：这是证据质量最高的一页（真实原图 + bbox + 关联分），但它的“日志”职责被“最近观察”抢走了一半；且它只记录“系统抓拍事件”，没有“用户确认/纠错/备注”等用户日志，因此还不是真正的“时间线/日志”。

---

### 3.6 验收工作台 `/workbench`（`web/workbench.html`，内部页，不作为产品页）

**用户任务假设**：工程验收——设备探测/切换、抓拍、检测、轨迹、查询、六项验收与导出。

**实际能力（全部为真实操作）**

- `/api/status`、`/api/captures`、`/api/objects`、`/api/tracks/{id}`、`/api/query`
- `POST /api/capture`、`/api/service/start|stop`
- `POST /api/device/probe`、`/api/device/connect`、`/api/source/reset`
- `GET /api/acceptance`、`POST /api/acceptance/run/start|finish`、`GET /api/acceptance/run/{id}/export`
- 代码位置：`web/static/workbench.js:405,703,739,763,785,807,848,906,1077,1151,1298,1487,1696,1726,1759`

**静态内容**

| 区块 | 行号 | 判定 |
|---|---|---|
| 顶部说明“所有数据均来自同源 /api” | `workbench.html:25` | 真实（代码无外链） |
| 找物查询默认回答（“你好，我是 Findy这里可以查询本机记忆里的物品位置…”） | `workbench.html:196-201` | **静态示例文本**，直接放在 `#answer` 里；未查询时也显示，容易被误读为系统回答。应标注“示例”或移除 |
| 操作引导 8 步 | `workbench.html:226-264` | 静态说明，合理 |
| 配置示例 | `workbench.html:246-257` | 静态说明，合理 |
| 验收横幅/状态 | `workbench.html:46-60` | 由 `/api/acceptance` 真实计算，`NOT VERIFIED` 不伪装 PASS |

**结论**：工作台是当前唯一“设备/设置/验收”入口，但它被放在产品页脚里（“验收工作台”），普通用户没有合适的“设备与设置”页面；工作台又包含了抓拍、物品、查询、设备等全部能力，进一步造成“产品页 vs 内部工具”边界混乱。

---

## 4. 数据来源矩阵

### 4.1 产品页面 × 数据块 × API × 数据表 × 真实性

| 页面 | 数据块 | 前端位置 | API / 参数 | 数据表 / 文件 | 真实性 |
|---|---|---|---|---|---|
| `/` | Hero 背景 | `index.html:43-44`；`warm.css:451-462` | 无 | `web/static/images/*.png` | 静态 |
| `/` | 搜索框 | `index.html:50-56`；`app.js:1703-1708` | 前端跳转 | 无 | 静态交互 |
| `/` | 状态轮询 | `app.js:235-289`、`2269` | `GET /api/status` | 服务/采集源/聚合状态 | 真实状态，但无渲染 |
| `/observe` | 最近一帧 | `observe.html:52-83`；`app.js:478-523` | `GET /api/captures/{id}` | `captures/detections/regions/object_classes` + 图像文件 | 真实(回放) |
| `/observe` | 帧列表 | `app.js:1714-1793` | `GET /api/captures?limit=6` + 6×`/api/captures/{id}` | 同上 | 真实(回放) |
| `/observe` | 当前大图 | `observe.html:58` | `GET /api/captures/{id}/image` | `captures.file_path` 文件 | 真实(回放) |
| `/observe` | 检测框/裁剪 | `app.js:297-345` | `GET /api/detections/{id}/crop` | `detections.crop_path` | 真实(回放) |
| `/observe` | 来源 badge | `observe.html:81`；`app.js:195-201` | 同 capture 详情 | `captures.source_kind` | 真实(回放)；初始 HTML 是假真机 |
| `/observe` | 抓拍/自动采集 | `observe.html:105-106`；`app.js:539-582` | `POST /api/capture`、`/api/service/start` / `stop` | 写 `captures/detections/tracks` | 真实操作（会写入 DB） |
| `/search` | 默认物品列表 | `app.js:725-749` | `GET /api/objects` | `tracks/detections/object_classes/regions` | 真实(回放) |
| `/search` | 分类计数 | `app.js:622-646` | 无（由对象派生） | 同上 | 客户端派生 |
| `/search` | 回答/意图/notes | `app.js:777-819` | `POST /api/query {text}` | 查询 `tracks/detections/captures`，写 `query_log` | 真实(回放) |
| `/search` | 结果卡/证据 | `app.js:664-700` | 同上响应 | 同上 + 裁剪图 | 真实(回放) |
| `/search` | 时间筛选 | `app.js:613-620` | 无（前端过滤） | 已加载对象 | 客户端派生 |
| `/items` | 球体/网格/计数 | `app.js:1271-1372`、`1610-1645` | `GET /api/objects` | `tracks/detections/object_classes/regions` | 真实(回放) |
| `/items` | 详情弹层 | `app.js:1442-1505` | `GET /api/tracks/{id}` | `tracks/detections/captures/link_candidates` | 真实(回放) |
| `/items` | 来源 | 网格/球体无；详情文本 `app.js:1485` | 同上 | `tracks/source_kinds` | 真实(回放)，但列表缺 badge |
| `/timeline` | 帧列表/分组 | `app.js:2034-2127` | `GET /api/captures?limit=12` + 12×`/api/captures/{id}` | `captures/detections/regions` | 真实(回放) |
| `/timeline` | 展开证据 | `app.js:1914-1949` | 同上 + 图像 | 同上 + `captures.file_path`、`detections.crop_path` | 真实(回放) |
| `/workbench` | 状态/设备/抓拍/轨迹/查询/验收 | `workbench.html:34-223`；`workbench.js` 多处 | 见 §3.6 | 全库 + 本地文件 | 真实操作/真实(回放) |

### 4.2 后端接口使用矩阵

| 接口 | 实现位置 | 当前前端使用 | 现有能力 | 对新 IA 的结论 |
|---|---|---|---|---|
| `GET /api/status` | `findy/api.py:213-251` | 五个产品页（几乎不可见）+ 工作台 | source/provenance/replay_remaining/classes/examples/zones/service/warmup | **足够**做全局来源横幅/设置页；`classes` 可做搜索建议 |
| `GET /api/objects` | `api.py:331-345` | items、search | `limit=100`、`status=active`；返回 track 最新检测、区域、来源、观测数 | **需扩展** q/category/sort/cursor；返回 `pending` 标记 |
| `GET /api/tracks/{id}` | `api.py:347-391` | items 详情 | track + 50 条检测、region_history、source_kinds、candidates | **足够**做详情/证据；前端未用 `candidates` |
| `POST /api/tracks/{id}/label` | `api.py:393-398` | **无** | 改名 | 接线到物品库编辑 |
| `POST /api/tracks/merge` | `api.py:400-406` | **无** | 合并重复轨迹 | 接线到“3 个键盘”合并 |
| `POST /api/feedback` | `api.py:408-413` | **无** | confirm/wrong_object/wrong_region | 接线到待确认/纠错 |
| `GET /api/queries` | `api.py:415-420` | **无** | 最近查询 | 接线到查找页“最近查询” |
| `GET /api/captures` | `api.py:422-447` | observe、timeline、workbench | `limit`；返回缩略图/来源/耗时 | **需扩展** cursor/since/source；**需减 N+1** |
| `GET /api/captures/{id}` | `api.py:449-493` | observe、timeline、workbench | 帧 + 全部检测 | 足够；列表页应改用 expand 或批量接口 |
| `POST /api/capture` | `api.py:254-275` | observe、workbench | 真实抓拍（replay 时消耗回放帧） | 移到设置/日志页次要操作 |
| `POST /api/observe` | `api.py:277-303` | **无** | 上传图片识别 | 可选：P2 上传入口 |
| `POST /api/query` | `api.py:306-324` | search、workbench | 自然语言回答 + 证据；写 query_log | 足够 |
| `GET /api/query/parse` | `api.py:326-328` | **无** | 意图解析 | 可用于搜索建议/预览 |
| `POST /api/service/start` / `stop` | `api.py:535-553` | observe、workbench | 自动采集开关 | 移到设置页 |
| `POST /api/device/probe` / `connect`、`/api/source/reset` | `api.py:570-699` | workbench only | 设备探测/会话级切换 | **移到产品设置页** |
| `GET/POST /api/acceptance*` | `api.py:765-817` | workbench | 六项验收/导出 | 保持内部工作台 |
| **缺失** | — | — | 今日摘要、统一事件流、待确认列表、设置读写、数据导出/删除、物品登记照、用户备注、鉴权 | 见 §6.5 |

### 4.3 静态/假承诺清单（逐条）

| # | 元素 | 位置/选择器 | 事实 | 处置建议 |
|---|---|---|---|---|
| 1 | 头像 | `index.html:33-37` 及四页同位置；`warm.css:216-230` | 无账户/登录 | 改为“设置”图标并链接 `/settings`；否则删除 |
| 2 | “全部设备” | `observe.html:46-49`；`timeline.html:46-49` | 只是 `span.filter-pill`，无事件；DB 仅 1 台相机 | 删除；如做多设备需真实 selector + API |
| 3 | “最近发现 ⌄” | `items.html:76` | `span.sort-pill`，无排序逻辑 | 删除或实现排序 |
| 4 | “最近优先 ⌄” | `search.html:93` | `span.sort-pill`，无排序逻辑 | 删除或实现排序 |
| 5 | “自定义时间” | `search.html:83-85` | `disabled`，无实现 | 演示版删除；后续再开放 |
| 6 | 初始“真实设备”badge | `observe.html:88` | HTML 写死 `src-esp32`；实际 source=replay | 初始改为“读取中/未知来源”，只由 JS 按 `source_kind` 设置 |
| 7 | 首页 Hero 产品图 | `index.html:43-44`；`warm.css:451-462` | 静态品牌图，不是抓拍 | 保留在 `/welcome`；产品首页不要把它当数据 |
| 8 | 工作台默认回答 | `workbench.html:196-201` | 静态示例文本冒充对话开场 | 加“示例”标签或清空，仅 placeholder |
| 9 | “查看识别详情 →” | `observe.html:107` | 只打开同一摘要面板 | 改文案为“查看识别摘要”，避免暗示详情页 |
| 10 | 首页搜索框/查找页搜索框 | `index.html:50-56`、`search.html:48-55` | 两个入口做同一件事 | 统一为全局命令栏，或首页只保留入口 |
| 11 | 页脚“不上传” | 各页页脚 | 代码无外链（grep 已确认），但这是静态声明 | 保留，但可加“已由网络检查验证”说明 |
| 12 | 旧版文档描述 | `docs/full-site-redesign.md:64-72` | 描述“首页只保留 Hero、全站无句号”等，但实际移动端导航是单行 5 项、并非文档所述两行；`docs/evidence/ui-four-pages/*` 还是深色旧版 | 更新文档/证据；验收以当前代码为准 |

---

## 5. 重复与“四页一功能”诊断

### 5.1 数据重复（同一批记录被多页重复消费）

| 重复对象 | 出现位置 | 次数 | 证据 |
|---|---|---|---|
| 6 条 active track | `items` 球体（30 tile）、`items` 网格（6）、`search` 默认列表（6）、`search` 筛选计数（6） | 4 个表面 | `app.js:1271-1327`、`1329-1372`、`725-749`、`622-646` |
| 10 帧抓拍 | `observe` 最新一帧、`observe` 最近 6 条、`timeline` 10 条、`workbench` 抓拍区 | 4 个表面 | `app.js:526`、`1776`、`2092`；`workbench.js:906` |
| 统计“6 件物品/10 次观察” | `items` 计数、`search` 默认标题、`search` 分类“全部”、`timeline` 日期头“10 次观察”、`observe` 最近记录 | 5 处 | `items.html:64`、`app.js:715`、`634-636`、`2058`、`1714-1762` |
| 最新帧内容 | `observe` 首图 = `timeline` 第一条 = 首页无 | 2 个产品页 | `app.js:526`、`2063` |
| 详情入口 | `search` 结果 → `/observe?capture=`；`timeline` 展开 → `/observe?capture=`；`items` 详情 → `/search?q=`；`observe` → `/timeline` | 形成闭环跳转，没有任何页面成为“终点” | `app.js:661`、`1945`、`1491-1494`、`observe.html:116` |

### 5.2 请求重复（N+1 与无效轮询）

- `/observe` 首屏：1 次 status + 1 次 captures + 1 次 detail + 1 次 captures(6) + 6 次 detail = **10 个请求**；其中 6 次 detail 只为拿每行物品/区域（`app.js:1773-1793`）。
- `/timeline` 首屏：1 次 status + 1 次 captures(12) + 12 次 detail = **14 个请求**（`app.js:2091-2127`）。
- 五个产品页每 6s 都轮询 `/api/status`（`app.js:2269-2278`），但只有 observe 的抓拍按钮/自动采集状态真正使用它；items 额外每 6s 拉一次 `/api/objects`（`2271`），search/timeline/observe 的数据轮询只依赖 `autoRunning`，手动模式不会刷新。
- `/api/captures` 只支持 `limit`，没有 `since/cursor/source`；`/api/objects` 只支持 `limit/status`，没有 `q/category/since/cursor`。

### 5.3 为什么“四个页面像同一个功能”

1. **同一份数据**：四个页面共享 `/api/objects` 与 `/api/captures` 两个数据源，且都没有不同的“主数据”。
2. **同一套卡片**：`.result` / `.object-tile` / `.observe-row` / `.timeline-event-card` 都是“缩略图 + 名称/时间 + 元信息”的同构卡片（`warm.css:2016/2441/1736/2894`）。
3. **同一套外壳**：同一 header/背景/页脚/标题（§2）。
4. **没有唯一的“页面结论”**：observe 没有“今天变化”结论；search 默认没有回答；items 没有“我该确认什么”；timeline 没有“用户日志”。每页都只是“数据的另一种摆法”。
5. **互相跳转闭环**：每个页面都把详情推给另一个页面，导致用户感觉“点来点去都是同一批图”。
6. **重复的统计**：6/10 等数字在多个页面重复出现，且没有一个全局“今天”的状态。

### 5.4 文档与证据漂移（影响验收）

- `docs/full-site-redesign.md:64-72` 声称首页“只保留 Hero、不展示本机概览”（与代码一致），但同时移动端导航描述为“折成两行横向滚动”（`full-site-redesign.md:16`）；实际 CSS 在 860px 以下把导航排成 `order:3; flex:1 0 100%` 的单行横向滚动（`warm.css:3729-3742`），390px 截图是一行 5 项、字号 11.5px。
- `docs/evidence/ui-four-page` 的截图是深色旧版（`docs/evidence/ui-four-pages/01_observe_desktop.png`），与当前暖色页面不是同一代。
- `docs/evidence/full-site-redesign/*.png`（2026-11-09）展示的是 ESP32 真机 10/30 数据，而当前 DB 只有 10/28 的 replay 数据；**这些截图无法由当前运行实例重现**，不能作为本轮演示验收证据。
- 结论：验收应以“当前 `da8f951` + 当前 DB + 现场截图”重新生成证据，不能沿用旧截图。

---

## 6. 信息架构重构方案（重点）

### 6.1 划分原则

按**用户任务**而不是按**数据表**划页。产品只需要回答 5 个问题：

1. **今天有什么变化/要我确认什么？** → 今日首页
2. **我记录了哪些物品？怎么改名/合并/登记？** → 物品库
3. **我现在找不到它，它在哪？证据是什么？** → 查找
4. **它今天/这几天经历了什么？我做过的确认/纠错在哪？** → 日志/时间线
5. **我的设备连上了吗？现在真机还是回放？隐私/数据怎么管？** → 设备与设置

`/workbench` 保留为工程验收工具，**不出现在产品主导航**。

### 6.2 新页面职责矩阵

| 页面（建议路由） | 用户问题 | 唯一主操作 | 首屏必须回答 | 明令不做 | 现有 API 能支撑 | 需新增/扩展 |
|---|---|---|---|---|---|---|
| **今天** `/` | 今天有什么变化？有什么要我确认？ | 处理“待确认”（进入确认流程） | 数据来源与新鲜度、今天新增/移动/待确认数量、最近一帧、待确认 top3 | 不做营销大图、不铺全库物品、不铺长历史、不做设备设置 | `/api/status`、`/api/captures?limit=1`、`/api/objects` 可临时拼装 | `GET /api/summary/today`；`GET /api/review/pending` |
| **物品库** `/items` | 我记录了哪些物品？它叫什么、在哪、最近何时见到？ | 编辑/合并/确认一件物品（或登记新物品） | 物品卡（真实裁剪图、名称、区域、最后出现、观测次数、来源、待确认标记） | 不展示抓拍长流、不做自然语言查询、不默认放 3D 球 | `GET /api/objects`、`GET /api/tracks/{id}`、`POST /api/tracks/{id}/label`、`POST /api/tracks/merge`、`POST /api/feedback` | 扩展 `/api/objects`（q/category/sort/cursor/pending）；登记照 P2 |
| **查找** `/search` | 我现在找不到 X，它在哪？证据是什么？ | 提问并读证据 | 结论优先（位置/时间/置信度/关联分/不确定性）+ 证据卡 | 默认不展示全库物品；不浏览/编辑物品；不展示无关最近抓拍 | `POST /api/query`、`GET /api/query/parse`、`GET /api/queries`、`/api/status.examples` | `GET /api/query/suggestions`（可选）；搜索页接线示例/历史 |
| **日志** `/log` | 它今天/这几天经历了什么？我的确认/纠错在哪？ | 展开证据并确认/纠错 | 日期分组事件流；每帧只出现一次；待确认/已确认状态；系统事件与用户记录分 tab | 不做“立即抓拍”主操作；不重复首页最新大图；不做全库浏览 | `GET /api/captures`、`GET /api/captures/{id}`、`POST /api/feedback` | 扩展 `/api/captures`（cursor/since/source）；新增 `GET /api/events`（系统+用户） |
| **设备与设置** `/settings` | 连的哪台设备？真机还是回放？自动采集？数据怎么删/导出？ | 检查/切换设备（probe→connect→reset） | 采集源、地址、最后探测、回放剩余、自动采集状态、隐私/存储说明 | 不展示识别结果、不做查询、不做验收 PASS 结论 | `GET /api/status`、`POST /api/device/probe`、`POST /api/device/connect`、`POST /api/source/reset`、`POST /api/service/start` / `stop`、`POST /api/capture` | `GET/PUT /api/settings`、`GET /api/export`、`DELETE /api/data`（P2） |
| **验收工作台** `/workbench`（内部） | 这台机器六项验收过不过？证据能不能导出？ | 运行验收 / 导出证据 | 六项状态、simulated、来源、错误原文 | 不作为用户产品页；不从主导航进入 | `/api/acceptance*`、设备/抓拍 API | 现有即可 |

### 6.3 导航与路由调整

**新主导航（4 项 + 1 图标）**：`今天` / `物品库` / `查找` / `日志` / `设置（齿轮）`；工作台不进主导航，只在设置页底部以“工程验收”弱入口出现。

**旧路由处理**：

- `/observe` → 重定向 `/` 的“最近一帧”卡片，或 `/log#capture-{id}`；保留 `?capture=` 深链到日志展开。
- `/timeline` → 重定向 `/log`。
- `/workbench` 保留，但页脚不再全站露出“验收工作台”；改由设置页内部入口 + 直接 URL。
- `/search?q=&autorun=1` 保留（兼容旧链接与物品详情“查找这个物品”）。

**首页不再放 Hero 产品摄影**：若需要品牌页，另设 `/welcome` 或在“今天”页顶部做一条可关闭的品牌条；产品首页的第一屏必须是数据与待确认。

### 6.4 新页面与数据模型映射

| 新页面 | 主要数据模型 | 关键字段 | 证据接口 |
|---|---|---|---|
| 今天 | `captures`（今天帧数/最后抓拍）、`tracks`（今天 last_seen 的物品）、`detections.link_status=ambiguous` + `link_candidates`（待确认）、`captures_by_source`（来源） | `captured_at_local/utc`、`time_synced`、`source_kind`、`link_status`、`link_score`、`sightings` | 新 `/api/summary/today`；`/api/status` |
| 物品库 | `tracks` + 最新 `detections` + `object_classes` + `regions` + `link_candidates` | `label`、`class_zh`、`color`、`status`、`sightings`、`source_kinds`、`pending` | `/api/objects`（扩展）、`/api/tracks/{id}` |
| 查找 | 查询 `tracks/detections/captures/regions`；`query_log` | `answer`、`intent_zh`、`notes`、`confidence`、`link_score`、`sighting`、`capture_id` | `/api/query`、`/api/query/parse` |
| 日志 | `captures` + `detections` + `feedback`（用户确认/纠错）+ `query_log`（可选“我问过”） | `source_kind`、`time_synced`、`link_status`、`feedback.action`、`notes` | `/api/captures*`、`/api/feedback`、新 `/api/events` |
| 设置 | `cameras`、`regions`、`tracks/detections` 统计、配置 | `source.type/provenance`、`replay_remaining`、`last_probe`、`auto interval`、存储路径/容量 | `/api/status`、device/*、service/* |
| 工作台 | `acceptance_runs/events` + 全库 | `PASS/FAIL/NOT VERIFIED`、`simulated` | `/api/acceptance*` |

### 6.5 需要新增/扩展的接口

**P0 不需要新后端**：用 `/api/status` + `/api/objects` + `/api/captures` 即可完成“来源横幅、错误态、去重、徽章、空状态”。

**P1 需要**：

| 接口 | 方法 | 参数/返回要点 | 用途 |
|---|---|---|---|
| `/api/summary/today` | GET | `{date, captures_today, new_tracks, moved_tracks, pending_review, ambiguous, last_capture:{id,time,source}, source:{type,provenance}, storage:{...}}` | 今日首页首屏 |
| `/api/review/pending` | GET | `[{detection_id,capture_id,track_id,class_zh,confidence,link_score,candidates[],time}]` | 待确认列表 |
| `/api/events` | GET | `types=system,user`、`since`、`cursor`；统一事件（capture、track_new、track_moved、feedback、query） | 日志页统一事件流 |
| `/api/objects` 扩展 | GET | `q`、`category`、`status`、`cursor`、`limit`、`pending`、`sort` | 物品库搜索/排序/分页 |
| `/api/captures` 扩展 | GET | `cursor`、`since`、`source`、`include=detections`（减少 N+1） | 日志页分页与证据 |
| `/api/query/suggestions` | GET | 由 catalog examples + 最近查询 + 常查物品生成 | 查找页示例/自动补全 |

**P2 需要**：

| 接口 | 用途 |
|---|---|
| `POST /api/tracks/{id}/register-photo`（或 `POST /api/tracks/register`） | 用户登记“这是我的钥匙”参考照，提升同款多件区分 |
| `POST /api/notes` / `GET /api/notes` | 用户日志/备注（“我把钥匙放抽屉了”），与系统事件分离 |
| `GET/PUT /api/settings/privacy` | 保留天数、采集频率、是否允许上传/云端授权（当前无云，需显式“未启用”） |
| `GET /api/export`、`DELETE /api/data` | 数据导出/清理 |
| 鉴权/会话 | 当前只监听 127.0.0.1、无鉴权（`config/findy.yaml:8-9`；`api.py` 无 middleware）；若未来局域网/云端必须补 |

> 设计约束：新增接口不能伪造数据。所有“空/未知/未同步”必须返回 `null`/`unknown` 并在 UI 如实显示；`source_kind`、`time_synced`、`link_status` 必须随每条证据返回。

---

## 7. 分阶段落地顺序与验收标准

### P0（先让演示“不撒谎、不重复”，约 1–2 天，不改 schema）

**改动**

1. **全局来源横幅**：所有产品页从 `/api/status.source` 读 `type/provenance/replay_remaining`；若 `type!=esp32` 或 `provenance.esp32==0`，顶部常驻“演示数据 · 图片回放 · 数据时间 … · 剩余 N 帧”，并提供“去设置切换真机”。用 `source_kind` 给每个物品/每一帧加 badge。
2. **删除/实现假控件**：头像→设置入口；删除“全部设备”（observe/timeline）、“最近发现/最近优先”（items/search）、隐藏“自定义时间”；`observe.html:88` 初始改为“读取中”。
3. **状态真实化**：`showEmptyCapture` 只在 `captures=[]` 时使用；请求失败显示“读取失败 + 重试”，不要伪装“还没有抓拍记录”（`app.js:526-529`）。
4. **去重（前端即可）**：items 默认只显示网格，球体改为可选视图（不要默认 30 tile + 6 网格同屏）；search 未输入时不渲染 `/api/objects` 全列表，改为“输入一个问题 + 示例问题 + 最近查询”；结果卡标题改为物品名/结论，时间降到副标题。
5. **物品来源与待确认**：items 卡片显示 `sourceBadge(source_kind)` 与“待确认”标记（`link_status=ambiguous`）；物品详情接 `candidates` 提示“可能是同一物品”，提供“合并/改名”按钮（直接调用已有 API）。
6. **文档/证据**：把旧截图标注“历史证据”；演示验收必须以当前 DB 重新截图并记录 commit/DB 计数/source。
7. **验收脚本**：headless 检查“页面上的每个数字都能在 API 响应中找到”“回放时源码中无静态‘真实设备’”“每个列表项有来源 badge”。

**P0 验收标准（可测）**

- 在 `replay` 数据下，5 个产品页首屏都能看到“演示数据/图片回放”与数据时间；`grep src-esp32` 在静态 HTML 中不再出现。
- 断网/停服务时，任一页不再显示“还没有数据”，而是显示读取失败 + 重试。
- items 页默认只出现一种视图；同页物品视觉数量 = API `objects.length`（6），不是 30。
- search 初始页不显示“最近记住的 N 件物品”全列表；直接显示提问引导/示例。
- 所有物品卡/抓拍行有来源 badge；来源文字与 `/api/status.source` 一致。
- 现有 6 条 track 中 3 条“键盘”可被合并/改名；操作后 `/api/objects` 与页面同步更新。
- 页脚/导航不再出现“验收工作台”作为产品入口；设置入口可达。

### P1（按任务拆页，约 3–5 天）

**改动**

1. 后端：实现 `/api/summary/today`、`/api/review/pending`、`/api/events`；扩展 `/api/objects` 与 `/api/captures` 的查询参数；给 `/api/captures` 支持 `include=detections` 消除 N+1。
2. 新首页“今天”：数据卡 + 最近一帧 + 待确认 top3 + 快捷提问；Hero 移到 `/welcome`。
3. 物品库：网格为主、球体可选；编辑/合并/确认流程；空库引导“去设置开始采集”。
4. 查找：回答区置顶（结论、时间、区域、置信度、关联分、notes），证据卡其次；示例问题/最近查询来自 `/api/status.examples` + `/api/queries`。
5. 日志：合并 observe + timeline；tab“系统事件 / 我的记录”；每帧一次、可展开证据、可确认/纠错；旧 `/observe`、`/timeline` 重定向。
6. 设置：把 workbench 的设备探测/切换/自动采集移到产品设置页；工作台只留验收。
7. 导航调整为“今天 / 物品库 / 查找 / 日志 / 设置”。

**P1 验收标准**

- 五个用户任务各自有唯一主操作；任一页面不再出现另一个页面的主操作（例如日志页没有“立即抓拍”主按钮；物品库没有查询框；查找页没有全库列表）。
- 同一帧抓拍在产品内只出现一次；同一件物品在产品内只出现一次（除非用户主动打开证据）。
- 从“找不到钥匙”开始：查找给出结论 + 证据 + “这个判断不对”纠错；纠错写入 `feedback` 并在日志“我的记录”出现。
- 从“3 个键盘”开始：物品库可改名/合并，合并后 `/api/objects` 返回 1 条。
- 设置页能显示“当前 replay、剩余 6 帧、数据 10/28”，能探测并切换真机；切回配置源。
- 页面请求数：observe/timeline 不再 N+1（首屏 ≤ 4 个请求/页）。
- 移动端 390px：无 page 级横向溢出；导航触控高度 ≥44px；查找页筛选不再挡在结果前。

### P2（长期，1–2 周）

1. 用户备注/确认日志入库（`notes`/扩展 `feedback`），日志实现真正的“系统 vs 用户”。
2. 物品登记照 + 同款多件消歧；track 拆分/合并的可视化。
3. 保留策略、导出、删除、隐私设置；如支持局域网/云端，补鉴权与 HTTPS。
4. 清理 CSS/JS 技术债：`styles.css`（216 行深色旧主题）、`main.css`（1459 行旧 dark app 壳）不再被产品页引用；删除 `warm.css` 中 `home-overview/home-dashboard/home-capture/mini-object/hero-float` 等无 DOM 引用选择器；建立视觉回归基线。
5. 真机长跑/多时段验收；真实移动端/Safari/Firefox/读屏验证。

**P2 验收标准**

- 数据可导出/可删除；删除后页面空状态与统计同步。
- 用户备注与系统事件在日志可分 tab 查看。
- 产品页 CSS 只依赖 `warm.css`（+ 基础 reset），未引用类名可用脚本扫描为零。
- 真机 run 至少 1 次 PASS + 1 次 replay 演示，证据 JSON 与页面时间/来源一致。

---

## 8. 真实接入审查：演示验收前的硬性要求

### 8.1 必须改成真实数据的内容

| 页面/区块 | 现状 | 必须达到的真实标准 | 验收方法 |
|---|---|---|---|
| 首页 | 无任何数据 | 首屏每个数字/状态来自 `/api/status` + `/api/summary/today`，并标数据时间与来源 | 断网/清空 DB 时显示真实空态；截图与 API 对照 |
| 所有页面来源 | 无全局横幅；items 无 badge；observe 初始假真机 | 每页/每卡都有 `source_kind` 派生 badge；replay 必须显著标注 | 将 DB 全部改为 replay 时，页面必须显示“演示/回放” |
| observe 首图/列表 | replay 数据可被当成真机 | 显示数据时间、来源、“非实时视频” | 对照 `captures.source_kind` |
| search 默认列表 | 全库物品冒充“查找” | 未查询不展示物品库；回答必须有 evidence（capture_id/crop/时间/区域/置信度/关联分） | 空输入断言无 `.result` 卡片 |
| items 计数 | tracks 数当“物品”数 | 展示“轨迹数”与“已确认物品数”语义；重复 track 可合并 | 3 个键盘场景：合并前 3、合并后 1 |
| timeline | 只有系统抓拍，无用户日志 | 系统事件与用户确认/纠错分离；重复帧去重或标注 | 同帧不重复；feedback 可查 |
| workbench 查询框 | 静态示例回答 | 示例明确标注“示例”，或空态 | DOM 断言无静态答案 |
| 页脚“本地运行/不上传” | 静态声明 | 网络请求仅同源；由自动化验证 | Playwright `request` 监听无外域 |

### 8.2 “静态假数据禁止上线”检查清单

> 适用于演示/验收版本；任何一项不通过即不得进入演示验收。

- [ ] **1. HTML 文本中不出现具体数量/日期/物品名等数据**（只允许 label、说明、空态文案）。检查：抽取 `body` 文本，白名单比对；`items.html:64/74`、`search.html:67/92` 这类 `—` 只能是 loading 占位，JS 未执行时不得展示成数据。
- [ ] **2. 所有数据节点初始为 loading/empty，不得含示例数据**；DOM 快照在 JS 执行前不得出现“6 件”“10 次”等数字。
- [ ] **3. 来源凭据全覆盖**：每张物品卡、每条抓拍行必须有由 `source_kind` 生成的 badge；静态 HTML 不得出现 `src-esp32`/“真实设备”（`observe.html:88` 必须改）。
- [ ] **4. 控件要么真、要么删**：无 `href="#"`、无装饰性 `sort-pill/filter-pill/avatar`；disabled 控件必须有真实原因并在演示版隐藏（`search.html:83-85`）。
- [ ] **5. 营销图与证据图分离**：`web/static/images/*.png` 只能出现在品牌/欢迎页，不得出现在任何“抓拍/物品/证据”区块；证据图必须是 `/api/captures/*/image` 或 `/api/detections/*/crop`。
- [ ] **6. 数字可追溯**：页面每个计数/统计必须能在同一时刻的 API 响应中找到；验收脚本自动比对 UI 文本与 API JSON。
- [ ] **7. 空/错误/加载/离线四态可复现**：停服务时必须显示“连接失败 + 重试”，不得显示“还没有数据”；空 DB 时显示真实空态并给下一步。
- [ ] **8. 查询必须有证据**：任何“找到/没找到”都来自 `/api/query` 的 `answer/results/notes`；前端不得拼“最可能”“位置”等结论。
- [ ] **9. 时间真实性**：`time_synced=false` 时必须显示“时间未同步”，不得显示猜测时间；replay 时间必须标明来源。
- [ ] **10. 不伪造验收**：workbench 的 `PASS/FAIL/NOT VERIFIED` 只能来自 `/api/acceptance`；未操作即 NOT VERIFIED；replay 不得通过真机项。
- [ ] **11. 无静态示例对话**：`workbench.html:196-201` 要么删除，要么标记“示例”并在一级视觉上弱化。
- [ ] **12. 无外链**：网络请求只允许同源 `/api/*`、`/static/*`、`/brand/*`；无 CDN/外字体/外图。
- [ ] **13. 截图证据可重现**：每份证据 JSON 记录 commit、DB 计数（captures/detections/tracks）、`source_kind`、`time_range`；同一 commit + DB 应能重现截图内容。
- [ ] **14. 文档与代码一致**：验收前用当前代码重新生成页面截图；旧 `docs/evidence/ui-four-pages`、`full-site-redesign` 截图标注为历史。
- [ ] **15. 无“假空态”**：接口 500/断网必须与“空数据”区分（当前 `app.js:526-529` 是反例）。
- [ ] **16. 自动化门禁**：`grep` 静态数字/静态 source badge + Playwright 四态断言 + 同源请求断言，全部进 CI/验收脚本。

### 8.3 推荐演示验收脚本（5 步）

1. 打开 `/`：确认“演示数据/回放/数据时间”横幅；今日数字与 `/api/summary/today` 一致；断网刷新显示错误态。
2. 打开 `/items`：确认只有一种主视图、6 条 track 全带来源 badge；“3 个键盘”可合并/改名。
3. 打开 `/search`：初始不显示全库；输入“键盘在哪？”得到结论 + 3 条证据 + 置信度/关联分/低置信提示。
4. 打开 `/log`：同一帧只出现一次；展开有原图+bbox+crop；对 ambiguous 做一次确认，日志出现用户记录。
5. 打开 `/settings`：确认 replay/剩余帧/最后抓拍；探测并切到真机（或演示不可用时的真实错误）；再切回；`/workbench` 跑 replay 验收，真机项 NOT VERIFIED、simulated=true。

---

## 9. NOT VERIFIED / 局限

以下本轮无法确认，不应在汇报中当作结论：

1. **真实设备路径未在本轮执行**：未抓拍、未切换 ESP32、未跑验收；页面在真机数据下的视觉/行为未验证。
2. **像素级视觉**：仅 Chromium 1254 headless（1440/390）截图；Safari/Firefox、真实触屏、折叠屏未验证。
3. **无障碍**：只做了代码层 aria/keyboard 检查（orb 支持方向键、dialog Escape 等），未做读屏/axe 全量审计。
4. **性能**：未做大数据量（数千帧/数百物品）与真实 OWLv2 推理下页面响应测速；N+1 是静态代码结论。
5. **首页 Hero 图片版权/生成方式**：`web/static/images/*.png` 为仓库静态资源，来源与授权 **NOT VERIFIED**。
6. **“用户真实任务偏好”**：本轮只依据页面/代码与已有调研文档，未做新用户测试。
7. **历史截图可重现性**：`docs/evidence/full-site-redesign/*` 与当前 DB 不一致（§5.4），无法用当前实例重现。
8. **多用户/鉴权/云端**：确认当前无鉴权、无账户、无云服务；若未来引入，安全边界未评估。
9. **数据准确性**：3 条“键盘”轨迹是否同一物理物品、replay 重复帧的成因、检测置信度 0.38 的可接受性，均需产品/算法侧判断，本轮只陈述数据。
10. **静态检查边界**：`grep` 只能证明当前代码无外链/无部分静态类；动态拼接内容未做全量污点分析。

---

## 10. 证据索引（文件:行号）

| 主题 | 证据 |
|---|---|
| 首页无数据 | `web/static/app.js:1698-1711`、`2206-2211` |
| 首页 Hero 静态图 | `web/index.html:42-63`；`web/static/warm.css:451-462` |
| 四页公共外壳 | `web/index.html:21-39`；`web/items.html:21-39`；`web/search.html:21-39`；`web/observe.html:21-39`；`web/timeline.html:21-39`；`warm.css:120-230`、`3450-3458` |
| 统一卡片语言 | `warm.css:2016`（result）、`2441`（object-tile）、`2894`（timeline-event-card）、`1736`（observe-row） |
| items 双视图重复 | `web/items.html:58-81`；`app.js:1271-1327`、`1329-1372`、`1642-1643`；`warm.css:2388-2398`；移动端实测 30 orb tile + 6 grid tile |
| search 默认全库列表 | `app.js:725-749`、`702-723`（`715` 文案）、`622-646` |
| observe/timeline 同源 | `app.js:526`、`1776`、`2092`、`2116`、`1785` |
| 来源缺失（items） | `app.js:1352-1366`、`1303-1322`；对比 `app.js:689`（search badge）、`1748`（observe）、`1987`（timeline） |
| 假真机初始值 | `web/observe.html:88`；`app.js:195-201` |
| 静态假控件 | `web/observe.html:46-49`；`web/timeline.html:46-49`；`web/items.html:76`；`web/search.html:83-85`、`93`；`web/index.html:33-37` |
| 空/错误态混淆 | `app.js:526-529`、`1777-1779`、`744-748`、`771-774`、`2095-2099` |
| 更新不及时 | `app.js:2269-2278`（仅 auto 时刷新 observe/timeline） |
| 数据写入接口 | `findy/api.py:254-275`（capture）、`306-324`（query，写 `query_log`）；`findy/query.py:626` |
| DB 表结构 | `findy/schema.sql:43-69`（captures）、`74-93`（tracks）、`95-117`（detections）、`119-126`（link_candidates）、`128-146`（feedback/query_log） |
| `/api/objects` 无 q/cursor | `findy/api.py:331-345` |
| `/api/captures` 仅 limit | `findy/api.py:422-447` |
| 编辑/合并/反馈接口存在但未用 | `findy/api.py:393-413`；`web/static/app.js` 无对应调用（grep） |
| 设备/采集切换只在工作台 | `web/static/workbench.js:703,739,763,785,807`；`api.py:570-699` |
| 工作台静态回答 | `web/workbench.html:196-201` |
| 工作台 4s 轮询声明 | `web/workbench.html:269` |
| CSS 技术债 | `web/static/styles.css`（216 行，旧深色）；`main.css`（1459 行，旧深色 app 壳）；`warm.css`（约 4400 行/87KB）；产品页同时加载三份：`index.html:16-18` 等 |
| 无 DOM 引用的旧选择器 | `warm.css:547`（home-overview）、`848`（hero-float）、`958`（home-dashboard）、`1091`（mini-object）、`1158`（home-capture）；`main.css:92`（app-local-badge）、`101`（app-workbench-link）、`107`（app-statusbar）；grep HTML/JS 无匹配 |
| 移动端导航/触控 | `warm.css:3729-3742`（单行导航）、`3899-3934`（40px 高、11.5px 字号）、`3821-3827`（32px 筛选按钮） |
| 当前数据快照 | 本轮只读 API/SQLite：10 captures/49 detections/6 tracks/1 camera/0 acceptance runs，全部 replay，2026-10-28 |
| 文档漂移 | `docs/full-site-redesign.md:16`、`64-72`；`docs/evidence/ui-four-pages/01_observe_desktop.png`；`docs/evidence/full-site-redesign/*.png` |

---

**审计结论一句话**：先别改颜色，先改“页面回答什么问题”。在 P0 把“来源/错误/去重/假控件”修到诚实可演示；在 P1 按“今天 / 物品库 / 查找 / 日志 / 设置”重组，`/observe` 与 `/timeline` 合并、`/workbench` 退回内部工具；只有当每页的首屏、主操作、数据源都不重叠时，“四个页面像同一个功能”的反馈才会真正消失。
