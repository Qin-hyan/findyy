# Findy 真实复杂桌面 Ground Truth 数据集规范（Ground Truth Dataset Protocol）

> 文档版本：v0.1.0-draft（2026-11-27）｜数据集状态：**BLOCKED / AWAITING USER DATA**
> 适用目录：`tests/fixtures/ground_truth/`｜标注 schema：`protocol/annotation_schema.json`｜事件字典：`protocol/event_types.md`
> 事实基线：仓库内**没有**任何真实复杂桌面照片、连续视频或事件标注，`manifest.csv` 只有表头。
> 本文件只定义“要什么、怎么采、怎么标、怎么算”，**不包含采集结果，也不包含任何合成或伪造数据**。

## 0. 先看结论（诚实版）

- 本规范是**协议与目录骨架**，不是数据集。当前真实素材为 **0 张照片、0 段视频、0 个事件标注**。
- 所有验收指标当前均为 **NOT_VERIFIED**；第 8 节的门槛是**提议值**，只有真实数据到位后按基线标定才生效。
- 静态照片**只能**测复杂度、检测能力、遮挡可见性与身份区分；**不能替代连续视频的动态事件验证**：
  单张照片没有“变化发生的时刻”，无法计算 Change Recall/Precision、Duplicate Event Rate、Event Latency、
  Occlusion Recovery Accuracy，也无法区分“物品离开”与“被遮挡后未恢复”。
- 不采集、不合成、不伪造：不得用生成图、公开图、`data/demo_frames/` 或手填事件来“填充”本数据集。
- 与既有 `datasets/real_esp32_m1/` 的关系：后者是同一桌面 12 张静态抓拍 + AI 初标（0 张人工 `verified`），
  面向单图检测/re-ID；本数据集面向**复杂桌面 + 连续视频 + 事件级 GT**。两者**不得混算**，也不得互相替代。

### 0.1 本规范成立的前提

1. 用户提供真实桌面素材，并同意“素材本地留存、纯文本标注可入 Git”；采集参数如实记录，不确定填 `unknown`。
2. 标注由人完成并通过第 7 节质量门控；AI 只能做辅助初标，且必须标 `ai_assisted`。
3. 评估参数（8.1 节）固定并随报告记录，禁止调参后不记录或只报最好结果。

## 1. 目标与非目标

### 1.1 目标

1. 为“本地变化检测 → 云端 VLM 识别 → Observation/Identity/Object/Memory”链路提供**可复现、可审计**的真实复杂桌面 GT。
2. 覆盖 7 类复杂桌面特征（见 1.3），并给出可参数化的变化事件指标，让“算法是否变好”可判定。
3. 让静态照片与连续视频各司其职：照片测“看得见/认得出/分得清”，视频测“变化是否及时、准确、不重复地被发现”。
4. 数据与标注可长期演进：原始素材本地留存、标注文本可入 Git、版本与质量可追溯。

### 1.2 非目标

- 不是模型训练集；不承诺任何精度结论；不追求逐帧全量标注（事件级 + 采样帧级即可）。
- 不替代真实产品验收（端到端延迟、VLM 成本、云端不可用等另测）。
- 不覆盖隐私场景（人脸、证件、屏幕内容）；拍摄时须主动规避（见第 10 节）。
- 当前不做跨用户/跨家庭泛化结论：单用户、单桌面为主，样本量不足时只报计数。

### 1.3 验收覆盖矩阵（复杂桌面特征 → 采集载体 → 指标）

| 复杂特征 | 采集载体 | 主要验收指标 |
|---|---|---|
| 物品密集堆叠 | `desk_dense` 场景：照片 + 视频 | Change Recall / Precision、检测漏检率 |
| 互相遮挡、局部可见 | 遮挡脚本 + `occlusion_level` 1–3 | Occlusion Recovery Accuracy、可见性状态一致率 |
| 外观相似（同类多件） | 同场景放 2–3 件相似物（如两只黑色耳机） | Identity Association Accuracy、误合并率 |
| 大量线缆 / 细长结构 | `desk_cables` 场景 | bbox IoU 敏感度、Change Precision |
| 强光反射与过曝 | `backlit` 光照 + 台灯直射 | 光照变化误报率（FP）、局部过曝下的 Recall |
| 桌面分区 / 抽屉 / 高度差 | `desk_drawer`、`desk_zone` 场景 | 移动事件 Recall、`position_description` 一致性 |
| 复杂前后遮挡（多层） | 多层堆叠后抽取下层物品 | Occlusion Recovery Accuracy、Event Latency |

### 1.4 与现有数据/工具的关系

- `datasets/real_esp32_m1/`：静态单图 + AI 初标，继续用于检测/re-ID 基础设施验证，**不并入**本数据集。
- `tools/dataset_manifest.py` / `tools/eval_dataset.py`：清单/划分/防泄漏与 `iou_px` 贪心匹配可复用；二者面向静态图 `manifest.jsonl`，不处理视频事件与延迟。
- `tools/label_tool.py`：单图 bbox 标注器，不覆盖事件时间轴；本数据集不强行复用。
- 计划中的 `tools/eval_ground_truth.py`：读取 `manifest.csv` + `annotations/*.json`，实现第 8 节指标；**当前未实现**。

## 2. 采集规范（用户提供素材后执行）

### 2.1 场景与桌面基线

- 每个场景先拍**桌面基线**：保持“日常真实状态”，**不要整理**；基线要能代表用户平时最乱的样子。
- 基线照片至少 3 个视角：`wide`（正常坐姿平视）、`top`（俯视，尽量垂直）、`zone_*`（分区特写 1–3 张）。
- 基线用于：遮挡/密集度参照、身份关联对照、回归对比；基线本身也按帧级 GT 标注可见物品。
- 场景定义：`desk_dense`（密集堆叠）、`desk_cables`（线缆/细长）、`desk_drawer`（抽屉/高度差）、`desk_zone`（分区桌面）。

### 2.2 机位与构图

- 机位固定：三脚架/夹具固定，拍摄中**不得移动**；每段视频开始前拍一张 `wide` 基线并记录机位编号。
- 构图：桌面主体占画面 60%–85%；保留桌面边缘与至少一个分区边界作为位置参照。
- 高度：广角机位距桌面 45–75 cm、俯角 15°–35°；俯视基线可 70°–90°。

### 2.3 光照组合（每组必须独立成 session）

| lighting | 条件 | 必须覆盖 |
|---|---|---|
| `day` | 白天自然光 + 室内常亮灯，无直射阳光 | 是 |
| `night_lamp` | 夜间只开桌面台灯（单侧光源） | 是 |
| `backlit` | 窗户/强光源在镜头前方，桌面部分过曝 | 是 |
| `mixed` | 台灯 + 屏幕光/顶灯混合，含反光面 | 建议 |

- 每组光照下都要包含“物品密集 + 至少一处遮挡 + 至少一条线缆”。
- 光照变化本身是脚本动作（见 2.6 第 11 步），用于测“无关光照变化”是否被误报为物品事件。

### 2.4 相机与参数

| 项 | IMX219（ESP32-S3-EYE 主线） | USB 相机（对照） |
|---|---|---|
| 分辨率 | 1920×1080（若带宽不足退 1280×720，须记录） | 1920×1080 |
| 帧率 | 30 fps（最低 15 fps；低于 15 不用于 Event Latency 结论） | 30 fps |
| 焦距/视场 | 固定焦距，禁止数码变焦 | 固定，禁止自动变焦 |
| 曝光 | 固定曝光/白平衡（避免自动曝光掩盖光照变化） | 固定曝光/白平衡 |
| 编码 | H.264 MP4，恒定帧率；禁止抽帧后重新封装冒充连续视频 | 同左 |

- 同一 session 只用一台相机；`camera` 字段二选一。若需对比两机位，建两个 session。
- 必须记录：分辨率、fps、编码、曝光/白平衡设置、镜头型号；无法确认的填 `unknown`，不得猜。

### 2.5 时长、帧率与分段

- 每段连续视频 **3–5 分钟**（最低 2 分钟；低于 2 分钟不用于回归门槛）。
- 一个 session = 一次连续录制 + 其基线照片；同一条件重拍用 `tNN` 递增，不复用 session_id。
- 视频内动作之间留 **5–10 s 静止窗口**（用于 no_change GT 与去抖确认）。

### 2.6 固定脚本化操作序列（每段视频按顺序执行并计时）

1. `T0`：空镜/基线 5 s（不动）。
2. 放入物品 A 到桌面左前区，静止 5 s。
3. 放入物品 B，紧挨 A 并**部分遮挡 A**，静止 5 s。
4. 在 A/B 前方堆第三件 C，形成**多层遮挡**，静止 5 s。
5. 手伸入画面拿走 C（`object_left`），静止 5 s。
6. 移动 A 到右侧分区（`object_moved`），静止 5 s。
7. 用纸/手/另一物品遮住 B 下半部（`object_occluded`），静止 3–5 s。
8. 移开遮挡物，B 重新可见（`object_reappeared`），静止 5 s。
9. 手在画面中经过但不触碰任何物品（`irrelevant_motion`），静止 5 s。
10. 放入一件与 A 外观相似的物品 D（`object_appeared`），静止 5 s。
11. 开/关台灯或拉窗帘（`lighting_change`），静止 5 s。
12. 复位：拿走新增物品、A 放回初始分区、关灯，回到基线状态，静止 5 s。

- 每一步的**开始/结束时间**由标注者记录（允许 ±0.5 s 人工误差），用于对齐 GT 与系统事件。
- 允许重复 2–12 步多轮；每轮之间必须回到静止窗口，避免事件粘连。
- 动作只用手，**不入镜人脸**；如需人物走动，仅拍腿部/背影并另行授权。

### 2.7 采集时必须记录（写入 manifest.csv）

`session_id`、`asset_type`、`file_path`、`camera`、`scene`、`resolution`、`fps`、`duration_s`、`lighting`、`captured_at`、`annotator`、`annotation_file`、`status`、`notes`。
其中 `captured_at` 用 UTC ISO8601（如 `2026-12-01T09:30:12Z`），`notes` 记录机位编号、曝光设置、是否重拍、异常（如“第 3 步手抖导致提前遮挡”）。

### 2.8 拍摄注意事项

- 开拍前擦拭镜头；指纹/灰尘会被算法误判为遮挡或污渍。
- 先固定曝光/白平衡，确认画面稳定再录制；禁止自动曝光掩盖光照差异。
- 每段视频开头用手写纸板记录 `session_id`（画面边缘 2 s 后拿走，不进入标注）。
- 动作速度自然（单步 1–3 s）；每步结束后手离开画面，避免手部被当成物品。
- 同一 session 内**不得补拍拼接**；原始文件不改名/不转码/不裁剪，转码须另存并在 `notes` 记录。
- 每段拍完立即登记 `manifest.csv`，当天完成备份。

### 2.9 素材自检清单（每个 session 采完即查）

- [ ] 视频可正常解码，帧率恒定，时长 2–5 分钟；相机全程未移动、无自动曝光跳变。
- [ ] 2.6 的 12 步都执行了，静止窗口 ≥ 5 s；基线照片 ≥ 3 张且对焦清晰。
- [ ] `manifest.csv` 行与文件一一对应；素材位于 `.gitignore` 覆盖目录，画面无隐私敏感内容。

## 3. 目录结构与命名规范

```
tests/fixtures/ground_truth/
  README.md
  manifest.csv                    # 素材清单（当前只有表头）
  images/<session_id>/            # 基线照片、复杂度照片（真实素材不入 Git）
  videos/<session_id>/            # 连续视频（真实素材不入 Git）
  annotations/<session_id>.json   # session 级事件/帧标注（文本，可入 Git）
  protocol/annotation_schema.json
  protocol/event_types.md
```

- 真实媒介的推荐根目录是 `data/datasets/ground_truth/`（已被 `.gitignore` 的 `/data/` 覆盖），
  `manifest.csv.file_path` 使用**仓库相对路径**，允许两种前缀：`data/datasets/ground_truth/`（推荐）或
  `tests/fixtures/ground_truth/`（仅当 `.gitignore` 已覆盖该目录，见第 10 节）。
- 命名四元组：
  - `scene`：`desk_dense` / `desk_cables` / `desk_drawer` / `desk_zone`
  - `lighting`：`day` / `night_lamp` / `backlit` / `mixed`
  - `camera`：`imx219` / `usb`
  - `take`：两位序号 `t01`、`t02`…，同一条件重拍递增
- `session_id` 格式（唯一）：
  `gt_<scene>_<lighting>_<camera>_<yyyymmdd>_<take>`，例如 `gt_desk_dense_day_imx219_20261201_t01`。
  正则：`^gt_(desk_dense|desk_cables|desk_drawer|desk_zone)_(day|night_lamp|backlit|mixed)_(imx219|usb)_\d{8}_t\d{2}$`
- 文件名：
  - 视频：`videos/<session_id>/<session_id>.mp4`（一段 session 一个主视频；重拍新建 session）
  - 基线照片：`images/<session_id>/baseline_<view>.jpg`，`view ∈ wide|top|zone_left|zone_center|zone_right|detail_<slug>`
  - 复杂度照片：`images/<session_id>/<yyyymmddTHHMMSSZ>_<seq2>.jpg`（`seq2` 两位序号，避免同秒重名）
  - 标注：`annotations/<session_id>.json`（一个 session 一个文件；照片 session 也用它，只填 `frames[]`）
- `object_id` 格式复用既有实例 ID 规则：`^[a-z][a-z0-9]*(?:_[a-z0-9]+){1,7}$`，例如 `keys_desk_01`。
  必须跨帧稳定；不得用 bbox 序号、文件名或类别名代替。`object_id` 只在**本 session 内**唯一，
  不得跨 session 复用同一 ID（跨 session 的同一实物通过 `objects[].description` 说明，不做自动关联）。
- 目录名 `yyyymmdd` 用采集当地日期（Asia/Shanghai），`captured_at` 用 UTC；`session_id` 登记后不可改名，重拍保留旧 session 并置 `status=rejected`。

## 4. 标注规范

### 4.1 事件字段表（写入 `events[]`）

| 字段 | 类型 | 取值 / 约束 | 必填 | 示例 |
|---|---|---|---|---|
| `event_id` | string | `^evt_[a-z0-9_]{2,40}$`，session 内唯一 | 是 | `evt_0007` |
| `frame_id` | string | 视频帧 ID `f000123`（0 起帧号）或照片文件 stem | 是 | `f000123` |
| `timestamp` | number | 相对录制起点的秒（0 起，精度 0.001）；照片为 `0` | 是 | `42.500` |
| `object_id` | string \| null | 物理实例稳定 ID；非物品事件必须为 `null` | 是 | `keys_desk_01` |
| `object_category` | string \| null | 中文类别（优先 `config/objects.yaml`，自定义需 `objects[].custom_class=true`） | 是 | `钥匙` |
| `bbox` | number[4] \| null | `[x1,y1,x2,y2]` 像素；物品事件必填，取事件发生帧的最后可见位置 | 是 | `[420,310,512,388]` |
| `visibility_state` | enum | `visible` / `partially_visible` / `occluded` / `out_of_frame` / `unknown` | 是 | `partially_visible` |
| `occlusion_level` | integer | `0` / `1` / `2` / `3`（定义见第 6 节）；非物品事件为 `0` | 是 | `2` |
| `position_description` | string \| null | 桌面分区 + 相对位置，中文自由文本；物品事件必填 | 是 | `桌面左前区，键盘右侧约 10cm` |
| `event_type` | enum | 见第 5 节与 `event_types.md`（8 类） | 是 | `object_moved` |
| `confidence` | number | `[0,1]`，**标注者**对该事件的判断置信度（不是模型分数） | 是 | `0.9` |
| `annotator_notes` | string | 可空字符串；记录遮挡物、歧义、不确定原因 | 是 | `被水杯挡住下半部，移动后仍在同一分区` |

可选辅助字段（不参与必填，但建议填）：`previous_visibility_state`（枚举同 `visibility_state`，`object_occluded`/`object_reappeared` 必填）、
`related_event_id`（关联事件，如“移动导致遮挡”）、`timestamp_utc`（UTC ISO8601，便于与系统日志对齐）。

### 4.2 `objects[]` 与 `frames[]`

- `objects[]`：本 session 出现过的物理实例字典，每项 `object_id`、`object_category`、`object_category_en`，
  可选 `aliases`（别名数组）、`custom_class`（自定义类别）、`description`。所有 `events[].object_id` 必须在此登记。
- `frames[]`（可选）：采样帧级标注，每项 `frame_id`、`timestamp`、`visible_objects[]`；
  `visible_objects[]` 每项 `object_id`、`bbox`、`visibility_state`、`occlusion_level`。用于检测/遮挡 GT。
- **照片 session 规则**：`events[]` 必须为空数组；每张照片对应 `frames[]` 一项（`frame_id` 用文件 stem，`timestamp=0`）。
- **视频 session 规则**：`duration_s > 0`，`events[]` 至少 1 条；帧级标注按 30–60 s 采样即可，不要求逐帧。
- 标注文件只允许**相对路径**，禁止绝对路径、禁止 base64/缩略图/图像字节等字段；只提交文本 JSON，不提交图像。

### 4.3 标注流程

1. 先通看全片，列出 `objects[]`（本 session 所有物理实例），确认相似物品能区分。
2. 按时间轴逐个定位事件首帧，填满 12 个必填字段；拿不准的写低 `confidence` + `annotator_notes`。
3. 每次可见性状态迁移必须对应一条事件（第 6 节状态机）；静止窗口每 10 s 打一个 `no_change` 点。
4. 保存后跑 schema/引用校验（计划中的 `eval_ground_truth.py --check`），再按第 7 节双标/仲裁并更新 `manifest.csv.status`。
5. 标注变更时 `label_version` 递增并在 `notes` 注明原因。

### 4.4 常见标注错误（必须避免）

- 把光照变化/阴影移动记成 `object_moved`；把遮挡记成 `object_left`（物品仍原地、遮挡物可解释）。
- 把一次连续变化拆成多条相邻事件（< `T_match` 同对象同类型应合并）；bbox 取错帧。
- 跨 session 复用 `object_id`，导致身份关联指标虚高。
- 用模型输出直接当 GT（AI 只能初标，必须人工复核）。

## 5. 事件类型字典（摘要，完整定义见 `protocol/event_types.md`）

| event_type | 中文 | 一句话定义 | 指标归类 |
|---|---|---|---|
| `object_appeared` | 新物品进入 | session 内首次出现、之前无该 `object_id` 记录 | change |
| `object_left` | 物品离开 | 物品离开画面/被带走，后续不再出现 | change |
| `object_moved` | 物品移动 | 同一 `object_id` 在画面内位置发生实质变化 | change |
| `object_occluded` | 物品被遮挡 | 物品仍在画面内，但被其他物体/手遮挡 | change |
| `object_reappeared` | 物品重新出现 | 遮挡解除或离开后返回，且 `object_id` 有历史记录 | change |
| `no_change` | 状态未变化 | 静止窗口内物品状态无变化（按打点记录） | non-change |
| `irrelevant_motion` | 无关运动 | 人手/人物/宠物经过等非物品状态变化 | non-change |
| `lighting_change` | 光照变化 | 开关灯、拉窗帘、过曝/反光变化，非物品状态变化 | non-change |

- `change` 事件进入 Change Recall/Precision 的分母；`non-change` 事件用于测误报（FP）与误报率。
- 同一物理动作可能产生多条事件（不同 `object_id`），但同一物品的同一变化只记一条主事件，其余用 `related_event_id` 关联。

### 5.1 事件切分与合并规则

- 同一 `object_id`、同一 `event_type`、时间间隔 < `T_match` 的连续判定合并为一条事件，时间取首次可判定帧。
- 不同 `object_id` 的事件即使时间重叠也各自记录（例如 A 被 B 遮挡：B 可能同时有 `object_moved`）。
- `no_change` / `irrelevant_motion` / `lighting_change` 不参与“变化事件”召回，但参与误报统计；事件必须能回答“哪个物品、什么变化、何时、可见性如何”。

## 6. 遮挡等级与可见性状态机

### 6.1 遮挡等级（按可见面积百分比，标注者目测）

| occlusion_level | 名称 | 可见比例 | 判定说明 |
|---|---|---|---|
| `0` | none | 100% | 完整可见，无遮挡物压边 |
| `1` | light | 70%–99% | 边缘/角落被挡，不影响识别 |
| `2` | partial | 30%–69% | 关键部位被挡，仍可辨认类别/身份 |
| `3` | heavy | 1%–29% | 仅局部可见，类别或身份存疑，需 `annotator_notes` 说明 |

- 完全不可见（0%）不使用等级 4：改记 `visibility_state=occluded` 且 `occlusion_level=3`，
  若已离开画面则记 `out_of_frame`。
- 多个遮挡物叠加时按**最终仍可见面积**取等级，并在 `annotator_notes` 写明遮挡物。
- 过曝/反光导致“看不清”不算遮挡：记 `lighting_change`，`visibility_state` 按是否还能辨认轮廓填 `visible` 或 `unknown`，
  不得抬高 `occlusion_level`。

### 6.2 可见性状态机

```
visible ──遮挡增加──> partially_visible ──遮挡增加──> occluded
   ^                        │                          │
   └────遮挡解除────────────┴────────遮挡解除──────────┘   → object_reappeared
visible/partially_visible ──离开画面/被拿走──> out_of_frame  → object_left
out_of_frame ──带历史返回──> visible                        → object_reappeared
out_of_frame ──首次出现──> visible                          → object_appeared
unknown 仅允许出现在 session 开头/标注缺失，且必须尽快修正
```

- 每次状态迁移必须对应一条 `events[]`；不允许“状态变了但没有事件”。
- `object_reappeared` 必须填 `previous_visibility_state`；若 `previous_visibility_state=out_of_frame`，
  且 `object_id` 在 `objects[]` 中不存在，则只能记 `object_appeared`。
- 状态机用于校验标注逻辑，不要求逐帧记录中间状态；事件时间点取**首次可判定的那一帧**。

## 7. 质量门控（GT 本身的可信度）

1. **双人标注**：前 2 个 session 100% 双人独立标注；之后每个 session 至少 30% 事件双标，
   且每类事件双标数 ≥ 5 条。初标稿保留为 `annotations/<session_id>.a.json` / `.b.json`（计划中）。
2. **仲裁**：第三人依据原始视频裁决分歧，结果写入最终 `annotations/<session_id>.json`；分歧与裁决理由写进 `annotator_notes`。
3. **一致性门槛**：`event_type` Cohen's κ ≥ 0.80；时间戳差 ≤ 1.0 s 视为一致；`bbox` IoU ≥ 0.70；
   `visibility_state` 完全一致率 ≥ 0.90；`occlusion_level` 相差 1 级可接受、相差 ≥2 级记为错误。
4. **抽检**：仲裁后随机抽 20% 事件复核，必须覆盖全部 8 类事件与全部 lighting 条件。
5. **错误率上限**：事件类别错误 ≤ 2%；事件漏标 ≤ 5%；`bbox` 错误（IoU<0.5）≤ 5%；时间戳偏差 > 2 s ≤ 5%。
   任一项超限 → 该 session 重标，不进入评估集。
6. **版本与追溯**：`label_version` 每次保存递增；评估报告必须记录标注文件 sha256 与标注者。
7. **禁止行为**：AI 初标必须标 `annotator=ai_assisted` 且不得当作人工 GT；未双标/未仲裁的 session 状态只能是 `annotated`，不能是 `verified`。

## 8. 验收指标定义与计算式

### 8.1 可参数化匹配规则（TP 判定）

参数（配置文件/CLI 传入，报告必须记录实际取值）：

| 参数 | 默认值 | 含义 | 建议可调范围 |
|---|---|---|---|
| `T_match` | 2.0 s | 预测事件与 GT 事件的时间窗 | 0.5–10 |
| `tau_iou` | 0.5 | 无 `object_id` 时，按类别 + bbox IoU 匹配的阈值 | 0.3–0.9 |
| `T_recover` | 30 s | 遮挡后允许恢复的最长间隔 | 10–120 |
| `T_nochange` | 5 s | `no_change` 打点周围判定误报的窗口 | 1–15 |
| `C_min` | 0.6 | 低于该 `confidence` 的 GT 事件不参与指标（仍保留在文件） | 0.5–0.9 |
| `N_min_events` | 50 | 变化事件数低于该值只报计数，不出结论 | 固定 |

判定步骤（对 `C_min` 以上的 GT 事件与系统预测事件）：

1. **对象匹配**：两边都有 `object_id` 且相等 → 匹配；否则要求 `object_category` 相等且 bbox IoU ≥ `tau_iou`。
2. **类型匹配**：`event_type` 必须完全相等；默认**没有**等价类（`object_occluded` 与 `object_left` 永不互换）。
3. **时间匹配**：`|t_pred − t_gt| ≤ T_match`（秒，同一回放时间轴）。
4. **一对一**：按时间差升序贪心匹配，每条 GT 最多配一条预测，每条预测最多配一条 GT。
5. **重复判定**：一条预测若能匹配到已被匹配过的 GT（同对象、同类型、时间窗内），记为 **Duplicate**，不重复计入 FP。
6. **no_change 误报**：系统在 `T_nochange` 窗口内对同一对象报出任何 `change` 事件 → 记 FP（系统事件不属于任何 GT 变化）。

### 8.2 指标

- **Change Recall** = `TP / (TP + FN)`，分母只含 `change` 类 GT 事件。
- **Change Precision** = `TP / (TP + FP)`；FP = 未匹配的预测变化事件 + 类型/对象不匹配 + non-change 窗口误报；
  Duplicate 单独统计，不重复计入 FP（另报 strict 版本，把 Duplicate 也算 FP）。
- **Duplicate Event Rate (DER)** = `D / N_gt_chg`，`D` 为重复预测事件数，`N_gt_chg` 为 change 类 GT 事件总数；
  同时报 `D / N_pred_chg` 作为辅助。
- **Event Latency**（秒）：对每个 TP，`latency_i = t_confirmed_i − t_gt_i`，
  `t_confirmed` 取系统事件落库/确认时间（如 `memory_events.confirmed_at_utc`），`t_gt` 为标注时间戳；
  报 median、p90、max；负值（系统早于 GT 时间）保留计数并 clamp 到 0 后聚合，视为时钟/对齐误差。
- **Identity Association Accuracy (IAA)**：对同一 GT `object_id` 的已匹配事件两两成对，
  `IAA = 正确对（预测 object 相同）/ 全部对`；另报“拆分率”（同一 GT 对象被预测成多个对象）与
  “合并率”（不同 GT 对象被预测成同一对象）。样本对 < 20 时标 `INSUFFICIENT_DATA`。
- **Occlusion Recovery Accuracy (ORA)**：GT 中每条 `object_occluded`，若 `T_recover` 内存在同对象的
  `object_reappeared`，则计为“可恢复遮挡”；预测的 reappeared 事件匹配成功且其预测对象 ID 与遮挡前一致 → 正确。
  `ORA = 正确恢复数 / 可恢复遮挡数`；无恢复的遮挡单列计数，不强行记错。

### 8.3 提议门槛（**未生效**，待真实基线标定）

| 指标 | 提议门槛 | 说明 |
|---|---|---|
| Change Recall | ≥ 0.80 | 变化事件至少八成被检出 |
| Change Precision | ≥ 0.80 | 误报可控 |
| Duplicate Event Rate | ≤ 5% | 去重有效 |
| Event Latency p90 | ≤ 3.0 s（max ≤ 10 s） | 用户可接受的确认延迟 |
| Identity Association Accuracy | ≥ 0.90 | 相似物品不串身份 |
| Occlusion Recovery Accuracy | ≥ 0.75 | 遮挡恢复可跟踪 |

- 全部门槛只在样本量达标后生效：`N_gt_chg ≥ 50`、session ≥ 4、每个 lighting 条件 ≥ 10 条变化事件；否则只报计数与 `INSUFFICIENT_DATA`，且必须同时报告样本量与参数，禁止只报百分比。

## 9. 评估流程（离线回放 → 指标 → 失败分析 → 回归门槛）

1. **数据校验**：校验 `manifest.csv`、`annotations/*.json`（schema + 引用完整性 + 无绝对路径 + 无图像内容），
   重算素材/标注 sha256；缺失素材时明确 `NOT_VERIFIED`，不得跳过继续算指标。
2. **离线回放**：以固定帧率（默认原始 fps，可选 5 fps 降采样并记录）把视频逐帧送入本地变化检测/VLM 链路，
   记录系统产出的每次事件（类型、对象、区域、`moved_at`/`confirmed_at`）；回放期间禁止联网上传。
3. **时间对齐**：回放起点记为 `t=0`，系统事件时间统一换算到同一秒轴；换算公式写入报告。
4. **指标计算**：按第 8 节参数计算六项指标 + 计数 + 分层（lighting / occlusion_level / scene）。
5. **失败样本分析**：把 FP/FN、延迟超限、身份拆分/合并、遮挡未恢复分桶，列出帧区间与事件 ID；
   需要人工看帧时只在本地生成缩略图，不得入库、不得上传。
6. **回归门槛**：与上一基线报告对比（同数据集版本、同参数、同模型/提示词版本）；任一指标下降 > 2 个百分点或触发 8.3 硬门槛 → 判回归；报告写入 commit、模型版本、参数与数据集 sha256。
7. **报告产物（计划中）**：`tools/eval_ground_truth.py` 输出 JSON + Markdown，明确 `status ∈ {VERIFIED, NOT_VERIFIED, INSUFFICIENT_DATA}`；当前无脚本、无数据，状态为 `NOT_VERIFIED`。

## 10. 数据安全与隐私

1. 原始照片/视频**不得入 Git、不得上传任何外部服务**；推荐存放于 `data/datasets/ground_truth/`（已被 `/data/` 忽略）。
2. 本骨架的 `tests/fixtures/ground_truth/images/`、`videos/` 是**空占位目录**；当前 `.gitignore` **未覆盖**它们。
   若确需把素材放在该目录，必须由用户/维护者先更新 `.gitignore` 并确认，否则禁止放入任何真实素材。
3. 只有文本可入 Git：`manifest.csv`、`annotations/*.json`、`protocol/*`、`README.md`；标注内不得含绝对路径、图像字节、缩略图。
4. 拍摄前取得用户明确同意，仅拍桌面与手部；不拍人脸、证件、屏幕内容、快递面单等可识别信息；必要时遮挡或移出画面。
5. `captured_at` 只记到分钟级也可接受；`position_description` 不写门牌/住址等敏感信息。
6. 删除任何素材或标注需**用户书面批准**；删除后同步更新 manifest 并留删除记录（谁、何时、原因）。
7. 评估回放与失败分析全部本地完成；云端 VLM 调用须使用用户已授权的通道，禁止把整段视频上传。
8. 报告与文档不得包含真实画面截图；如需示意，只允许使用与隐私无关的占位说明，禁止伪造“真实数据”。

## 11. 当前状态与需要用户提供的内容

**状态：BLOCKED / AWAITING USER DATA。** 数据集为空，指标未验证，禁止宣称任何精度或通过结论。

需要用户提供的清单（最低量 → 建议量）：

| 素材 | 最低量 | 建议量 | 说明 |
|---|---|---|---|
| 桌面基线照片 | 4 场景 × 2 光照 × 3 张 = 24 张 | 4 场景 × 4 光照 × 3 张 = 48 张 | 每场景 `wide`/`top`/`zone_*` 各一，保持日常真实状态 |
| 连续视频 | 2 场景 × 2 光照 × 1 段 = 4 段（每段 2–3 min） | 4 场景 × 4 光照 × 1 段 = 16 段（每段 3–5 min） | 按 2.6 脚本执行，固定机位 |
| 遮挡/堆叠专项 | 10 张照片 + 3 段视频 | 20 张照片 + 8 段视频 | 覆盖 occlusion_level 1–3、多层遮挡 |
| 相机覆盖 | IMX219 至少 1 组 | IMX219 + USB 各 1 组 | 记录分辨率/fps/曝光 |
| 光照覆盖 | `day` + `night_lamp` | 再加 `backlit` + `mixed` | 每组独立 session |
| 相似物品 | 2 组（如同款耳机/同色线缆） | 4 组 | 用于 Identity Association Accuracy |

需要用户确认的事项：

1. 是否允许拍摄**本人真实桌面**与手部操作；是否允许连续视频长期本地留存。
2. 桌面/房间中是否有不得入镜的物品（证件、屏幕、药品等），是否需要提前移除。
3. 是否允许在白天与夜间各配合拍摄一次（建议 08:00–22:00，单次 20–40 分钟）。
4. 素材交付方式：拷贝到本机 `data/datasets/ground_truth/`（推荐，不入 Git、不上传），并告知文件总量。
5. 是否同意把**文本标注**（不含图像）提交到 Git 仓库。

在用户提供素材并完成双标/仲裁前，本目录保持空壳：不创建空 `annotations/*.json`，不写入任何占位素材，不把 `manifest.csv` 填上虚构行。下一步：用户提供素材 → 按本规范登记与标注 → 实现 `tools/eval_ground_truth.py`（复用 `tools/eval_dataset.py` 的 IoU/匹配思想）→ 跑基线 → 标定 8.3 门槛。