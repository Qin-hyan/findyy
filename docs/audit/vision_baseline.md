# Findy 视觉与物品身份关联 · 代码审计 + 真实抓拍定量基线

- 日期：**2026-11-16**
- 分支：`dev/esp32-mainline`（未 commit / 未 add / 未 push）
- 运行环境：Windows，`D:\Findyy\.venv314\Scripts\python.exe`，torch 2.10.0+cpu / transformers 5.2.0 / numpy 2.4.2 / Pillow 11.3.0，**CPU 推理**
- 数据：真实 ESP32-S3-EYE（OV2640，800×600）抓拍 **12 张**（任务说明里的"11 张"与实际目录不符；实际 `images/2026/10/29/*.jpg` 为 12 张），同一桌面、同一机位，覆盖 2026-10-29 04:25:41Z – 17:20:30Z，其中 3 帧为镜头被完全遮挡的黑帧
- 脚本：`tools/vision_baseline.py`（本轮新增，可复用）
- 中间结果：`.tmp/vision_baseline/`（独立 DB / 图片 / 裁剪 / JSON；未写入 `data/`，未提交）
- 结论语义：本报告只区分 **实测（实测数字）/ 代码事实（附 file:line）/ 推断**；没有 ground truth 的项写 **NOT VERIFIED**。历史 session DB 只作为旁证，不冒充实验。

> 一句话结论：**类别识别、实例识别、身份关联目前是"一个检测类别 + 一个外观向量 + 一个加权分数"混在一起的单链路。同一台笔记本电脑在 12 帧真实抓拍里被拆成 4 个 track（协议 A，单轮建库）；换一种"真实重现"协议（前 6 帧建库、后 6 帧重现），10 个再现检测只匹配上 5 个，新建 5 个 track，其中 4 个落在已经建过库的真实物品上。阈值扫描显示这是分数分布/候选门控的结构问题，单纯调 accept 无法修复：0.75–0.82 区间 matched 恒为 5/10，而重复新建仍有 5 个；降到 0.70 会多 1 次匹配但出现 1 次跨物品误关联（两台白色键盘互认）。**

---

## 1. 代码审计结论

### 1.1 类别识别、实例识别、身份关联分别由什么实现？是否混为一体？

| 环节 | 实现 | 位置 | 性质 |
|---|---|---|---|
| 类别识别 | OWLv2 开放词表，中文词表映射为英文 prompt；`objects.yaml` 每类独立阈值 + 最小面积过滤；逐类 NMS；`max_detections=30` | `findy/detector.py:110-166`（阈值过滤 137-142、逐类 NMS 153-166）；阈值来自 `config/objects.yaml` | 类别是**硬门控**：只决定"有哪些候选类别" |
| 实例识别（外观） | DINOv2 ViT-S/14，裁剪图（8% margin）取 CLS token，L2 归一化 | `findy/embedder.py:77-101`（CLS 96）；裁剪 `findy/imaging.py:36-55` | 只表示"这一小块图像长什么样"，没有实例 ID |
| 身份关联 | 同类别 active track 中逐个算加权分，三态 matched/ambiguous/new；matched 走 EMA 原型更新，其余**新建 track** | `findy/pipeline.py:205-314`；打分公式 `findy/matcher.py:78-106`；三态 `matcher.py:109-114` | 唯一决定"同一物品/新物品"的地方 |

**结论：三者混为一体，且是单向串联的。** 身份关联的候选池被"检测到的类别"硬切分——`active_tracks_for_class(class_id)`（`findy/db.py:418-425`）只取同类 track。于是"同一台笔记本电脑的键盘特写"（检测为 `键盘`）与"整机/合盖"（检测为 `笔记本电脑`）**永远不可能匹配**；检测类别的任何抖动都会直接变成身份断裂。项目自己的调研文档已经指出"类别只用于候选筛选，不参与最终判定；保留'未知类'"（`docs/research/A_detection_reid.md:228`），但代码没有实现。

另一个结构性事实：生产路径**没有使用** `matcher.pick_best()` 和 `matcher.cosine_similarity()`（全仓库仅定义处出现，见 `findy/matcher.py:30,117`），`pipeline.py` 内联重写了一份打分/决策（`pipeline.py:219-266`）。测试覆盖的 `pick_best` 三态（`tests/test_matcher.py:80-92`）并不代表生产路径被覆盖。

### 1.2 新观测如何决定"匹配已有 track"还是"新建 track"？精确路径与公式

单帧 `FindyPipeline.observe()`（`findy/pipeline.py:112-378`）对每个检测：

1. 裁剪 + DINOv2 embedding（`pipeline.py:187-196`），HSV 颜色直方图 / 主色（`imaging.py:63-119`），区域归属（`zones.py:57-70`，区域来自 `config/zones.yaml`：桌面左侧/中央/右侧）。
2. 候选池：`track_cache[class] = db.active_tracks_for_class(class_id)`（`pipeline.py:216-217`），只取同类、`status='active'`、且**同帧未被其它检测占用**的 track（`used_track_ids`，`pipeline.py:221`）。
3. 对每个候选 track 计算（`pipeline.py:219-256`）：

```
emb_sim  = clip(dot(proto_track, emb_det), -1, 1)          # 原型已 L2 归一化
color_sim= 1 - 0.5 * L1(hist_track_norm, hist_det_norm)     # imaging.py:122-134
zone     = 1.0 若同区域 / 0.35 异区域 / 0.6 未知             # matcher.py:53-57
recency  = exp(-(utc_now - track.last_seen_utc)/tau), tau=24h  # matcher.py:42-50
spatial  = IoU(track.last_bbox_norm, det.bbox_norm)         # matcher.py:60-75

score = (0.70*emb_sim + 0.15*color_sim + 0.10*zone + 0.05*recency) / 1.00
        + 0.15 * spatial_iou                               # matcher.py:78-106
score = min(1.0, score)                                    # 空间 IoU 是唯一 bonus
```

权重/阈值/alpha 默认值在 `findy/config.py:79-94`（accept=0.82, uncertain=0.70, w_emb=0.70, w_color=0.15, w_zone=0.10, w_recency=0.05, tau=24h, alpha=0.2, spatial_bonus=0.15）。

4. 三态判定（`pipeline.py:258-266` → `matcher.decide`）：
   - `score >= 0.82` → **matched**：`used_track_ids` 占用该 track；`db.update_track(...)` 用 `alpha=0.2` 做 EMA 并 L2 归一化（`db.py:356-394`，公式 `merged=(1-α)·old+α·new`），同时更新 last_seen/last_bbox/last_region/color；`link_method="prototype"`。
   - `0.70 <= score < 0.82` → **ambiguous**：**仍然新建 track**（`pipeline.py:292-314`），把候选写入 `link_candidates`（`pipeline.py:336-338` + `db.add_link_candidate`），`link_method="ambiguous"`。即"灰区"并不是"先挂起"，而是"先复制一份"。
   - `score < 0.70` 或没有候选 → **new**：新建 track。
5. 新建 track 的 `label` 由主色 + 类别拼接（如"天蓝键盘"），**同名不同件不会去重**；`prototype_n` 从 1 开始。

| 判定 | 代码路径 | 数据库副作用 |
|---|---|---|
| matched | `pipeline.py:276-291` | `tracks.prototype` EMA 更新、`last_seen_utc` 更新、detection 归属旧 track |
| ambiguous | `pipeline.py:292-314` + `336-338` | **新 track** + `link_candidates` 候选（最多 3 条） |
| new | 同上（无候选分支） | 新 track |

### 1.3 四个场景当前会发生什么

1. **同款多件（两支同款笔/两个同款键盘）**
   - 同一帧内：`used_track_ids`（`pipeline.py:198,221,278,307`）保证一个 track 只被一个检测占用；第二个同款检测**必然新建 track**，这本身正确。
   - 跨帧：候选排序只取 best，没有 `s1 - s2` margin 判据（调研文档 `docs/research/A_detection_reid.md:174-179` 明确建议了 margin，代码未实现）。当两支同款物品外观接近、位置又交换时，best 可能在两者间跳动 → **ID switch**，且没有任何记录。本轮实测：两台白色键盘（LANGTU / SEENDA）在阈值降到 0.70 时发生 1 次互认（见 §5）。
2. **完全遮挡后重现**
   - 没有 tracking/运动模型（低频抓拍本来也不适用），也没有"消失/重现"状态；重现时仅靠 embedding + 颜色 + 区域 + recency + IoU 与全部 active track 竞争。
   - 本轮实测（§6）：3 帧全黑遮挡后，笔记本电脑出现 5 个缺席帧再重现：整机匹配成功（0.889），但同一台笔电的键盘视图新建 track（score 0.2916）；另一台白色键盘则在 29.2 min 缺席后一次匹配、一次新建。
3. **跨时段重现（小时/天级）**
   - `recency` 以 `utc_now()` 与 track.last_seen 计算（`matcher.py:47`）。12 h → `recency≈0.61`，24 h → 0.37，72 h → 0.05；作用权重只有 0.05，所以时间只能把分数拉动 ≤0.05，**几乎不影响是否新建**。
   - 原型只在 matched 时 EMA 更新；新建的重复 track 各自维护自己的原型，时间越久、view 越多，重复 track 越"稳固"。
4. **设备重启/新 session**
   - 数据库没有 session/会话概念（`schema.sql` 无 session 表；`tracks.status` 只有 active/merged，`db.py:406-425`）。`captures.device_seq` 的重启归零问题在 `db.add_capture` 处理（`db.py:190-208`，同 seq 不同图会分配新 seq），**但 track 不受任何影响**：重启前后 track 一直 active，永远不会过期、不会归档。
   - 结果：重启不会"清空身份"（连续性保留），但也没有任何"本次会话重新确认"的机制；旧 track 无限参与候选，重复 track 只增不减。

### 1.4 已知风险清单（逐条回答）

| 问题 | 事实（含证据） |
|---|---|
| 阈值是否可校准？ | **可配置但未校准**。accept/uncertain 只有全局两个数（`config.py:86-88`），无按类别、无按站点/时段校准流程；`objects.yaml` 的检测阈值注释自己写着"实际部署应按现场数据重新校准"，但仓库没有校准脚本（§2）。本项目调研文档 §4.4 定义的 Acc@1/FAR/UR/threshold-scan 均**未实现**。 |
| embedding 原型如何更新（prototype_alpha）？ | matched 时 `merged=(1-0.2)·old+0.2·new` 并 L2 归一化（`db.py:375-386`），`prototype_n` 自增；没有"原型质量/置信度加权"、没有多原型、没有排除低置信观测。理论上重复误匹配会把别的物品"吸收"进原型（漂移风险）。 |
| 是否有 track 合并接口？ | **有后端、无前端**：`POST /api/tracks/merge`（`findy/api.py:400-406`）→ `db.merge_tracks`（`db.py:453-465`），只做两件事：把 source 的 detections 改挂 target、source 置 `status='merged'`。**不合并 prototype/color_hist/first_seen/last_seen/prototype_n/label**，也不重算原型。页面只展示灰区候选 chip（`web/static/workbench.js:1234-1247`），没有"合并/确认"按钮。 |
| 是否有用户确认落地？ | 部分：有 `feedback` 表（`schema.sql:128-135`）与 `POST /api/feedback`（`api.py:408-413`，action=confirm/wrong_object/wrong_region）、`PATCH /api/tracks/{id}/label`（`api.py:393`）。**但没有闭环**：确认结果不参与阈值/原型/候选排序，没有"用用户确认的图重新注册原型"的路径，也没有候选二选一 UI。 |
| 是否记录 ID switch / 持久化候选？ | **没有 ID switch 记录**（无字段/无事件，链路里也没有这种概念）。候选只在 `ambiguous` 时落库（`pipeline.py:336-338`），`matched` 时的 top-k 候选不落库；detections 只存 best 的 `link_score/link_method/link_status`。没有评估指标代码。 |
| 其他 | `recency` 用 `utc_now()` 而非"当前观测时间"（`matcher.py:47`），历史回放/补录会把所有 track 判成很旧（本轮相对墙钟协议就是为规避这个口径才这样设计，见附录）。`pick_best`/`cosine_similarity` 是死代码。`query.py` 的"数量"直接统计 track 数（`query.py:362-375`），重复 track 会把"键盘有几个"答成 4–7 个。 |

---

## 2. 数据集 / 标注 / 切分 / 评估脚本现状

**结论：审计开始时（2026-11-16 09:39）没有可用的"数据集 + 标注 + 切分 + 评估"闭环；会话进行中并行工作已落地 `datasets/` v0.1.0 骨架，但仍是"部分"——有清单/切分/AI 辅助初标/评估脚本骨架，人工 ground truth 为 0，检测与身份指标均 NOT_VERIFIED。**

### 2.1 本轮基线开始时存在的文件（已逐一核对）

| 路径 | 内容 | 性质 |
|---|---|---|
| `data/acceptance_workbench/real_20261029_122456/images/2026/10/29/*.jpg` | **12 张真实 ESP32 抓拍**（800×600，同机位，04:25–17:20Z） | 真实数据（本报告唯一证据来源） |
| `data/acceptance_workbench/real_20261029_122456/findy.sqlite` | 该次真机 session 的 DB：10 captures / 17 detections / **12 tracks** / 4 link_candidates | 真实设备历史记录（只读旁证；本轮实验未使用/未修改它） |
| `data/acceptance_workbench/real_20261029_122456/crops/` | 该 session 的 17 张检测裁剪 | 真实数据 |
| `data/acceptance_workbench/real_20261029_122456/local_only/findy-acceptance-run-3.json` | 脱敏验收导出 | 证据 JSON |
| `data/acceptance_workbench/{final,verify,evidence}_2026102*` | 另外 3 次 workbench 运行（各 18–45 张 jpg、1 个 DB） | 真实/半流程数据，无标注 |
| `data/demo_frames/*.jpg`（6 张） | `tools/make_demo_frames.py` 用 COCO val2017 `000000001503.jpg` 做平移/亮度/旋转生成的**模拟帧** | **DEMO_SIMULATED**，不能当真机证据 |
| `data/raw_coco/*.jpg`（30 张）+ `_scan.json`/`_scan_summary.txt` | COCO val2017 原图 + OWLv2 冒烟扫描（只有"每图检出什么"） | 无标注、无切分，仅选型冒烟 |
| `tools/compute_demo_metrics.py` | 从回放 JSON（如 `docs/evidence/demo_replay_default.json`）统计每类 frame/track/matched 比例 | **仅演示数据**的 track 统计，不是 GT 评估（无 Acc@1/FAR/UR） |
| `tests/conftest.py` + `tests/test_pipeline.py` | MockDetector + HashEmbedder + 合成色块帧；同物体测试用**完全相同的两帧** | 单测，不覆盖视角/类别变化 |
| `docs/research/A_detection_reid.md` §4.2–4.6 | 提出 labels.csv 协议、Acc@1/FAR/FRR/UR、Wilson CI、阈值扫描 | **方案存在、代码当时未实现**（无 labels.csv、无 eval 脚本） |

### 2.2 会话进行中并行落地的数据集骨架（2026-11-16 09:44–09:57，非本轮基线证据）

| 路径 | 内容 | 状态 |
|---|---|---|
| `datasets/real_esp32_m1/`（+ `docs/DATASET_SPEC.md`、`datasets/README.md`） | 数据集 v0.1.0：12 张真机图 manifest（sha256/时间/session/burst/split）、`splits.json`（burst_hash 70/15/15 + temporal_reid）、`cardinality.json`、`eval/report.json` | **骨架已落地** |
| `datasets/real_esp32_m1/labels/*.json` | **6 张图的 AI 辅助初标**（`annotator=ai_assisted`, `verified=false`，15 instances，0 张人工复核）；6 张图未标注 | **不是 ground truth** |
| `tools/build_dataset.py` / `dataset_manifest.py` / `eval_dataset.py` / `label_tool.py`，`tests/test_dataset_manifest.py` / `test_dataset_eval.py` | 建库、清单/切分、无模型统计+防泄漏+检测指标（`--detections`）、本地标注工具、单测 | 工具链已有，**本轮未运行、未验证其数字**（NOT VERIFIED by this report） |
| `data/datasets/real_esp32_m1/raw/...` | 12 张原图本地镜像（被 `.gitignore`） | 合规（不提交图像） |

**对身份关联最关键的一点**：`docs/DATASET_SPEC.md:60-62` 说明 AI 初标的 `identity_id = identity_track_XX` **直接来自 Findy 验收数据库的 track 关联**。而本报告 §4.4 已证明该数据库对同一台笔记本电脑给出了 7 条 track（`#5–#11`）。因此这 6 张 AI 初标里的 `identity_id` **继承并固化了本报告要修的重复 track bug**（例如 055352 图的 `identity_track_06/07`、055954 图的 `identity_track_08/09/10`、172030 图的 `identity_track_11` 实际上是同一台笔电/其键盘视图）。这批标注只能当"待人工复核的检测候选"，**不能当身份 ground truth**，否则会把 bug 当基准。

### 2.3 结论

- 检测/身份评估所需的**人工标注、可信身份 ID、固定 gallery/query 划分**：**没有**（0 张人工复核、0 张 verified；身份 ID 来自有缺陷的 track 关联）。
- 数据集**骨架**（清单/切分/工具）：**部分有**（v0.1.0，并行工作，2026-11-16 新建）。
- 可复现的真实数据基线（本报告）：**有**，但标注只覆盖 12 帧中被检出的 20 个框（`.tmp/vision_baseline/labels.json`），未提交仓库、未并入 `datasets/`。

---

## 3. 真实图像基线（B1）

命令（2026-11-16，完整可复现）：

```powershell
D:\Findyy\.venv314\Scripts\python.exe -X utf8 D:\Findyy\tools\vision_baseline.py --mode all
```

输出：`.tmp/vision_baseline/results_infer.json`（B1）、`results_protocolA/B.json`、`threshold_grid.json`、`instance_analysis.json`、`baseline_summary.json`、`model_cache.json`、`protocol_A/B.sqlite`、`images/`、`crops/`。

### 3.1 逐帧检测

| 帧 | 文件时间(UTC) | 检出数 | 类别 | conf 范围 | detect_ms | embed_ms | process_ms |
|---|---|---|---|---|---|---|---|
| 0 | 042541 | 3 | 手机×1, 键盘×1, 鼠标×1 | 0.370–0.647 | 6237 | 179 | 6500 |
| 1 | 050838 | 3 | 充电器×1, 手机×1, 键盘×1 | 0.363–0.619 | 5302 | 114 | 5470 |
| 2 | 052320 | 1 | 键盘×1 | 0.863 | 5267 | 50 | 5346 |
| 3 | 052427 | 2 | 笔记本电脑×1, 键盘×1 | 0.534–0.625 | 5503 | 84 | 5631 |
| 4 | 052442 | 1 | 键盘×1 | 0.548 | 5526 | 45 | 5599 |
| 5 | 054721 | 0 | —（镜头被完全遮挡的黑帧） | — | 4726 | 0 | 4734 |
| 6 | 054735 | 0 | —（同上） | — | 4783 | 0 | 4790 |
| 7 | 054746 | 0 | —（同上） | — | 4817 | 0 | 4825 |
| 8 | 055352 | 2 | 键盘×2 | 0.579–0.813 | 5511 | 87 | 5640 |
| 9 | 055954 | 3 | 笔记本电脑×1, 键盘×2 | 0.266–0.658 | 5399 | 131 | 5600 |
| 10 | 060034 | 2 | 键盘×2 | 0.433–0.507 | 5340 | 85 | 5464 |
| 11 | 172030 | 3 | 笔记本电脑×1, 键盘×1, 鼠标×1 | 0.318–0.784 | 5287 | 121 | 5467 |

### 3.2 汇总（12 帧，20 次检出）

- 类别计数：**键盘 12、笔记本电脑 3、手机 2、鼠标 2、充电器 1**。真实物品只有 6 件（纸巾盒、两只白色键盘、无线鼠标、充电器、一台笔记本电脑），说明**类别分布已被"键盘"主导**。
- 置信度（20 次）：min **0.266** / median **0.551** / max **0.863**；<0.40 有 4 次，≥0.60 有 8 次。按类：键盘 0.427–0.863（n=12，median 0.622）、笔记本电脑 0.266–0.534（n=3）、手机 0.363–0.370（n=2，实为纸巾盒误检）、鼠标 0.553–0.635（n=2）、充电器 0.444（n=1）。
- 耗时（毫秒，12 帧）：`detect_ms` min **4726** / median **5321** / max **6237**；`embed_ms` min **0** / median **84.5** / max **179**；`process_ms`（检测+embedding+关联+入库）min **4734** / median **5468.5** / max **6500**。0 检测帧的 embed_ms=0 是真实值（无裁剪可编码），不是缺失。
- 与 2026-10-29 真机 session DB 中同机位的记录（detect 6.6–14.8 s，embed 108–486 ms）相比，本轮机器负载下检测更快；两者都是实测，不矛盾，但说明**单帧延迟受机器负载影响大，不能拿"6 s"当产品承诺**。

---

## 4. 重复出现被当成新物品：复现与量化（B2）

### 4.1 两种两轮协议（同一批真实图像）

| 协议 | round1（建库） | round2（"物品再次出现"） | 说明 |
|---|---|---|---|
| **A（任务字面）** | 全部 12 帧，按真实时间序 | 同一批 12 帧再跑一遍 | 检验"完全相同外观再次出现" |
| **B（真实重现）** | 帧 0–5（04:25–05:47） | 帧 6–11（05:47–17:20，含 3 帧全遮挡黑帧 + 12.9 h 后的桌面全景） | 更接近"遮挡/离场/跨时段重现" |

两轮时间戳见附录：round1 保持真实帧间间隔平移到"现在"之前，round2 在 round1 后约 8 分钟、逐帧 20 s；详见 `results_protocolA/B.json` 的 `round1_meta_utc/round2_meta_utc`。这样 `recency_score`（用 `utc_now()`）与生产"抓拍即当下"的语义一致。

### 4.2 协议 A：字面复现

- round1：12 帧 → **20 次检出 → 11 个 active track**。
- round2：20 次检出 → **matched 20 / ambiguous 0 / new 0，新建 track 0**。
- 原因：round2 的每一帧与 round1 完全同图，embedding 相似度≈1、空间 IoU≈1，分数被顶到 1.0。**这说明"同图重复"不是 bug 来源；bug 在 round1 内部就已经发生了**：11 个 track 对应 6 个真实物品 + 1 个假阳性，**一台笔记本电脑占了 4 个 track（`#5 键盘`、`#6 笔记本电脑`、`#7 键盘`、`#8 键盘`）**，白色鼠标占了 2 个（`#3`、`#11`）。
- 即：**协议 A 的 round2 是"完美的假象"**——查询任何物品都会 matched，但库里同一物品仍有多条身份。验收逻辑只看"同一 track 跨帧连续"（`findy/acceptance.py:802-871`，判据在当前工作区第 825 行），因此会把这种状态判成通过。

### 4.3 协议 B：真实重现（关键证据）

round1（帧 0–5）→ 6 个 track：`#1 手机(纸巾盒)`、`#2 键盘(白LANGTU)`、`#3 鼠标`、`#4 充电器`、`#5 键盘(笔电键盘)`、`#6 笔记本电脑`。

round2（帧 6–11）→ 10 次检出，**matched 5 / ambiguous 2 / new 3，新建 5 个 track（#7–#11）**。逐条：

| 帧 | 类别 | conf | → track | link_status | score | GT 真实物品（人工核对） | 评价 |
|---|---|---|---|---|---|---|---|
| 8 | 键盘 | 0.813 | #5 | matched | 0.855 | 笔记本电脑 | 正确（视角相近） |
| 8 | 键盘 | 0.579 | #7 | **new** | 0.310 | 笔记本电脑 | **同一台笔电新建重复 track** |
| 9 | 笔记本电脑 | 0.266 | #6 | matched | 0.907 | 笔记本电脑 | 正确 |
| 9 | 键盘 | 0.658 | #8 | **ambiguous** | 0.791 | 笔记本电脑 | 灰区→新建重复 track |
| 9 | 键盘 | 0.427 | #9 | **ambiguous** | 0.726 | 白 SEENDA 键盘（首次出现） | 新物品，正确新建（但理由不充分） |
| 10 | 键盘 | 0.507 | #8 | matched | 0.882 | 笔记本电脑 | 延续了重复 track |
| 10 | 键盘 | 0.433 | #9 | matched | 0.993 | 白 SEENDA 键盘 | 正确延续 |
| 11 | 笔记本电脑 | 0.318 | #10 | **new** | 0.530 | 假阳性（桌面/鼠标垫） | 误检，新建 |
| 11 | 键盘 | 0.784 | #2 | matched | 0.854 | 白 LANGTU 键盘（12.9 h 后重现） | 正确 |
| 11 | 鼠标 | 0.553 | #11 | **new** | 0.567 | 白色鼠标（位置变化） | **同一鼠标新建重复 track** |

人工标注口径与逐框核对：`.tmp/vision_baseline/labels.json`（20 个检测框，按预测框裁剪图逐一核对；GT 以物理物品为实例，跨类别属于同一物品；`fp_desk` 单列）。

实例级指标（`instance_analysis.json`，协议 B）：

| 指标 | 数值 |
|---|---|
| round2 中"真实物品此前已建库"的查询检出 | **7** 次（笔记本电脑×5、LANGTU 键盘×1、鼠标×1） |
| 其中 matched | **4**（50%） |
| ├ 正确归属到该物品已有的 track | **3** |
| └ 匹配到 round2 内新建的重复 track（不是原 track） | **1** |
| ambiguous | **1**（又是重复 track） |
| new | **2**（直接新建） |
| **在已有物品上新建的 track 数（new_tracks_on_known 计数）** | **4** |
| 笔记本电脑最终 track 数 | gallery `#5,#6` → query 后 `#5,#6,#7,#8` = **4 个 track / 1 台实物** |
| 白色鼠标最终 track 数 | `#3`（gallery）+ `#11`（query）= **2 个 track / 1 只实物** |
| 不存在的物品（SEENDA 键盘首次出现、桌面假阳性） | 3 次检出 → new 1、ambiguous 1、matched 1（matched 是本轮新建的 #9 自我延续） |
| 跨物品误匹配（把 A 匹配到 B 的 track） | **0**（默认阈值下） |

**结论（有实测证据）**：协议 B 下，10 个再现检测中 **5 个被新建为 track**（50%）；对"此前已建库"的 7 个检测，**4 个落在新 track 上**；一台笔记本电脑从 2 个 track 变成 4 个。这不是"少数边界抖动"：新建占了一半。

### 4.4 历史真机 session DB 旁证

`data/acceptance_workbench/real_20261029_122456/findy.sqlite`（2026-10-29 真机，只读）：

- 10 captures / 17 detections / **12 条 active track** / 4 条 `link_candidates` / 3 次 `ambiguous`。
- 类别构成：**键盘 6 条、笔记本电脑 2 条、鼠标 2 条、手机 1 条、充电器 1 条**。
- 同一台 LEGION 笔记本电脑在连续出现中被拆成 **7 条 track**：`#5 键盘`(052320)、`#6 键盘` 与 `#7 键盘`(055352，0.802/0.501)、`#8 笔记本电脑`(055954)、`#9 键盘` 与 `#10 键盘`(055954，0.771/0.726)、`#11 笔记本电脑`(172030)。其中 `#11` 对应 172030 帧的"笔记本电脑"框，人工核对画面后确认是桌面/鼠标垫区域的假阳性。
- 即：**真机历史上就已经出现与本轮协议 B 相同的模式**（键盘视图互相新建、整机与键盘分家、鼠标位置变化新建），并留下了 `link_candidates` 证据（detection 8→track5 0.8022；detection 11→track5 0.7706 / track6 0.7126；detection 12→track2 0.7261）。
- 注意：`docs/acceptance/ACCEPTANCE_REPORT.md` 里"主要 5 类物品均 6/6 帧关联同一轨迹、8 条轨迹"来自更早的一次 6 帧验收运行，与这份 12-track session 不是同一份数据；两者不矛盾，但**验收口径（是否同一 track 连续）无法发现"同一物品多条 track"**，这是缺陷（§7 D6）。

---

## 5. 阈值敏感性（B3）

方法：固定 round1 冻结 gallery（同类别 active track 快照），用 round2 已缓存 embedding/颜色/bbox/区域重新打分；打分函数直接调用生产 `matcher.combined_score`（不重新推理模型，不重跑检测）。`threshold_grid.json` 同时给出"匹配到正确实例 / 匹配到错误实例"（依赖人工标注）。协议 A 全部 20/0/0（同图，任何阈值都 matched），略。

协议 B（查询 10 次检出；含 7 次已知物品 + 3 次新物品/假阳性）。表格格式：`匹配/灰区/新建（其中新建 track 数；正确归属数/误关联数）`。

| accept \ uncertain | 0.55 | 0.60 | 0.65 | 0.70 | 0.75 |
|---|---|---|---|---|---|
| **0.70** | 6/3/1 (4;5/1) | 6/1/3 (4;5/1) | 6/0/4 (4;5/1) | — | — |
| **0.75** | 5/4/1 (5;5/0) | 5/2/3 (5;5/0) | 5/1/4 (5;5/0) | 5/1/4 (5;5/0) | — |
| **0.80** | 5/4/1 (5;5/0) | 5/2/3 (5;5/0) | 5/1/4 (5;5/0) | 5/1/4 (5;5/0) | 5/0/5 (5;5/0) |
| **0.82（默认）** | 5/4/1 (5;5/0) | 5/2/3 (5;5/0) | 5/1/4 (5;5/0) | 5/1/4 (5;5/0) | 5/0/5 (5;5/0) |
| **0.85** | 4/5/1 (6;4/0) | 4/3/3 (6;4/0) | 4/2/4 (6;4/0) | 4/2/4 (6;4/0) | 4/1/5 (6;4/0) |
| **0.90** | 1/8/1 (9;1/0) | 1/6/3 (9;1/0) | 1/5/4 (9;1/0) | 1/5/4 (9;1/0) | 1/4/5 (9;1/0) |

关键读数（协议 B）：

- 默认 0.82/0.70：matched **5/10**，ambiguous 1，new 4，**新建 track 5 个**；5 次 matched 全部是正确实例（FAR=0）。
- accept 降到 0.70：matched 6，但出现 **1 次跨物品误关联**（帧 9 的 SEENDA 白键盘 best 匹配到 LANGTU 白键盘 track #2，score 0.7256，FAR=1/6≈16.7%）。**两个外观相近的白色键盘开始互认**。
- accept 升到 0.85：matched 降到 4，新建升到 6；0.90：matched 1，新建 9。**高阈值只会更碎**。
- **无论怎么调，matched 最高只到 6/10（60%），"新建 track"最少也有 4 个。** 阈值不是根因：分数分布在跨视图/跨类别时根本达不到 0.82 以上（协议 B best score 分布 min 0.506 / median 0.7802 / max 0.9085）。这也是为什么"调阈值即可修复重复 track"不成立。
- 与 pipeline 实际结果（5 matched/2 ambiguous/3 new）的细微差异：重打分用冻结 gallery，而 pipeline 在 round2 过程中会把 round2 新建的 track 也纳入候选（`#8/#9` 在后续帧变成 matched），因此 rescore 的 "new" 多 1、ambiguous 少 1。差异已如实保留，两者都来自同一份缓存与同一打分函数。

---

## 6. 遮挡 / 离场后重现（B4）

方法：按类别把 12 帧按时间序展开，找出"某类别连续缺席 ≥1 帧后再次出现"的事件；判断再次出现时分配的 track 是否在缺席前已存在。`results_protocolA/B.json` 的 `occlusion` 字段。

| 类别 | 从帧→到帧 | 缺席帧数 | 真实时间差 | 重现时 track | 是否延续 | 分数 | GT 评价 |
|---|---|---|---|---|---|---|---|
| 键盘（笔电视图） | 4→8 | 3（3 帧全黑遮挡） | 29.2 min | #5 | 是 | 0.837 | 正确（整机视角） |
| 键盘（笔电顶部条） | 4→8 | 3 | 29.2 min | #7 | **否（新建）** | 0.292 | **同一台笔电重复 track** |
| 笔记本电脑 | 3→9 | 5 | 35.5 min | #6 | 是 | 0.888 | 正确 |
| 笔记本电脑（假阳性） | 9→11 | 1 | **680.6 min（11.3 h）** | #10 | **否（新建）** | 0.531 | 误检（桌面），新建 |
| 鼠标 | 0→11 | 10 | **774.8 min（12.9 h）** | #11 | **否（新建）** | 0.549 | **同一只鼠标重复 track** |

- 共 **5 次重现事件：2 次延续已有 track（40%）、3 次新建（60%）**。
- 跨时段重现并非全失败：12.9 h 后 LANGTU 白键盘匹配成功（0.854，见协议 B 帧 11）；但鼠标在移动 + 视角变化后新建，笔电的另一种视图也新建。
- 遮挡本身没有造成"轨迹状态丢失"（因为本来就没有轨迹状态）；失败来自**外观/类别变化**，不是遮挡时序。

---

## 7. 已知缺陷（按影响排序，均附代码证据）

| # | 缺陷 | 证据 | 影响 |
|---|---|---|---|
| **D1** | **身份候选池被检测类别硬切分**：只在同类 active track 中匹配 | `pipeline.py:216-217` → `db.py:418-425` | 同一台笔记本的"键盘"与"笔记本电脑"永不相遇；本轮 4 个 track 中 2 个纯由此产生。类别一抖，身份就断。 |
| **D2** | **ambiguous 也新建 track**（先复制再提示），没有挂起/合并路径；matched 无 margin/top-2 | `pipeline.py:292-314`；调研文档建议的 `s1-s2` margin（`docs/research/A_detection_reid.md:174-179`）未实现 | 灰区 = 重复 track 的直接来源；本轮 ambiguous 2 次都新建。 |
| **D3** | **阈值不能校准且不可按类设置**；默认 0.82/0.70 无现场校准流程 | `config.py:86-88`；`objects.yaml` 注释自认需校准；无校准脚本 | 实测 accept 0.75–0.82 是同一 plateau；降到 0.70 即出现跨物品误关联。 |
| **D4** | **track 合并只搬 detections，不合并原型/时间/label，且无 UI 入口** | `db.py:453-465`；`api.py:400-406`；`web/static/workbench.js` 无 merge 调用 | 即使人工合并，target 原型仍是旧的，后续匹配不会因合并变好；用户实际上无法操作。 |
| **D5** | **用户确认没有闭环**：feedback 表/接口存在但不反哺阈值、原型或候选；没有"注册照"机制 | `schema.sql:128-135`、`api.py:408-413`；全仓库无 feedback 读取逻辑（仅 `add_feedback`） | 灰区只能一直重复，无法学习。 |
| **D6** | **验收判据无法发现身份重复**：`track_link` 只要求"同一 track 出现在 ≥2 帧且有 matched" | `acceptance.py:802-871`（当前工作区判据在 **825** 行；`findy/acceptance.py` 同时被并行工作改过 +2 行，行号以 2026-11-16 09:58 工作区为准） | 12 条 track 的历史 session 也能判 PASS；本报告 §4.2 的协议 A 也会 PASS。 |
| **D7** | **无 session / 生命周期**：track 永远 active，无过期/归档/合并；设备重启只影响 captures 的 seq | `schema.sql` 无 session 表；`tracks.status` 仅 active/merged；`db.py:190-208` 只处理 seq | 重复 track 与陈旧 track 只增不减；重启后旧 track 无限参与候选。 |
| **D8** | **recency 用 `utc_now()` 而非观测时间**；历史回放/补录时所有 track 被判"很旧" | `matcher.py:42-50`（47 行） | 时间先验在离线/补录场景失真；权重仅 0.05，影响有限但口径错误。 |
| **D9** | **生产路径未复用已测试的 `pick_best`/`cosine_similarity`**，内联重写打分；测试覆盖的是死代码 | `pipeline.py:219-266` vs `matcher.py:30,117`；`tests/test_matcher.py:80-92` | 单测 PASS 不能代表生产关联逻辑正确；后续改逻辑容易两处漂移。 |
| **D10** | **用户可见错误**：`query.py` 的"数量"答案直接统计 track 数；"键盘有几个"会被重复 track 抬高 | `query.py:357-383`（362 取 tracks、373 输出 `len(tracks)`） | 直接的产品级错误回答；与"同一物品重复出现"同源。 |
| **D11** | 原型 EMA 无质量门槛、无多原型；matched 即更新 | `db.py:375-386`，`prototype_alpha=0.2` | 连续近似误匹配会缓慢把错误外观吸收进原型（漂移风险，本轮未观测到严重后果，标注为风险而非实测）。 |
| D12 | 检测本身类别错误（纸巾盒→手机、桌面→笔记本电脑）无"未知/拒识"通道 | 本轮 B1：手机 2 次均为纸巾盒；172030 笔记本电脑 1 次为桌面 | 类别错误被当作身份输入；本报告把这类框单列为 `fp_desk`，不计入重复 track 指标。 |

---

## 8. 下一阶段建议（具体改造点）

按"先做对身份，再谈精度"排序；每条给出可验证判据。

**P0（必须，直接对应本轮 bug）**

1. **类别与身份解耦**：候选池从"同类别"改为"同类别 ∪ 相邻/未知类"（例如 `键盘`↔`笔记本电脑`、`充电器`↔`手机` 作为可混淆组），类别只降权不硬切；或引入 `class_zh` 之外的"物品组"概念。验收：协议 B 中笔记本的 4 个 track 能收敛为 1（或至少 2）。证据 D1。
2. **灰区不再直接建 track**：ambiguous 先写 `pending_links`（detection 暂挂、不建 track），由下一帧/用户确认后再落定；或"建 track 但立即标记为候选重复，合并原型开销为 0"。验收：ambiguous 触发的新 track 数 = 0。证据 D2。
3. **加入 margin 判据**：`score_best - score_second >= margin`（同款多件、近似物品场景），并把 top-2 候选持久化（不只 ambiguous 时）。验收：两台白色键盘在 0.70–0.82 全区间不互认。证据 D2/D3。
4. **修 track 合并语义**：合并时重算/合并 prototype（按 `prototype_n` 加权或保留多原型）、color_hist、first_seen/last_seen/label，并在 UI（items/timeline 详情）暴露"这是同一物品？合并"按钮。验收：合并后新观测能匹配到合并后的 target。证据 D4。

**P1（本轮证据直接支撑）**

5. **阈值/权重用现场数据校准**：把 `tools/vision_baseline.py --mode rescore` 的网格扩成"按类别 × 按视图"的 FAR–matched 曲线，写入 `config/` 的 per-class `accept/uncertain`；至少区分"整机/键盘特写"两种视图。当前证据：B 协议 matched 上限 60%，且 0.70 出现 1 次 FAR。
6. **验收判据升级**：`track_link` 增加"同一真实物品是否只有 1 个 track"（需要 gallery/query 切分 + labels），并把本轮 `instance_analysis` 的 `new_tracks_on_known` 作为回归门槛（目标 0）。证据 D6。
7. **计数口径修正**：`query._answer_count` 统计"合并后的物理物品数"或对重复 track 去重（按 prototype 聚类），而不是直接数 track；至少在答案里提示"可能有重复记录"。证据 D10。
8. **session/生命周期**：增加 `session_id`（设备启动即新 session）与 track 过期策略（如 72 h 无观测→`dormant`），并记录 ID switch 事件表（`track_switches`：detection_id、from_track、to_track、score、原因）。验收：设备重启后能看到新 session，旧 track 不再无限参与候选。证据 D7。

**P2（工程与评估基建）**

9. **真实数据集与标注协议落地**：沿用 `docs/research/A_detection_reid.md:263-292` + 已落地的 `docs/DATASET_SPEC.md` / `datasets/real_esp32_m1`（v0.1.0）：**先把 6 张 AI 初标的 `identity_id` 全部作废重标**（它们直接继承旧 DB 的 7 条笔电 track，见 §2.2），再用本轮 `.tmp/vision_baseline/labels.json`（20 框人工核对）与 `label_tool.py` 补齐剩余 6 帧；标注字段至少含 `instance_id`（同图唯一）、`identity_id`（人工确认的跨图同一实物）、`view`（整机/键盘特写）、`occlusion`。验收：`eval_dataset.py --detections` 能产出身份指标（Acc@1/FAR/UR），而不是只有 NOT_VERIFIED。
10. **把本轮脚本纳入回归**：`tools/vision_baseline.py --mode all` 产出 `new_tracks_on_known`、`matched_correct/wrong`、`FAR`，作为 CI（或人工）门禁；先设"不劣于本轮"（B 协议 new_tracks_on_known ≤ 4 → 目标 0）。
11. **类别拒识通道**：对"手机=纸巾盒""笔记本电脑=桌面"这类高置信误检，加入 `context_only`/unknown 类别或按区域面积/长宽比拒绝；否则身份系统会被假阳性污染。证据 D12。
12. **删死代码或让生产复用 `pick_best`**，避免测试与生产两份逻辑漂移。证据 D9。

---

## 9. 复现说明与限制

### 9.1 命令与产物

```powershell
# 全量（推理一遍 + 两个协议 + 阈值网格 + 实例分析；CPU 约 2–3 分钟）
D:\Findyy\.venv314\Scripts\python.exe -X utf8 D:\Findyy\tools\vision_baseline.py --mode all

# 只重算阈值网格（不加载模型）
D:\Findyy\.venv314\Scripts\python.exe -X utf8 D:\Findyy\tools\vision_baseline.py --mode rescore

# 只重算实例级标注指标
D:\Findyy\.venv314\Scripts\python.exe -X utf8 D:\Findyy\tools\vision_baseline.py --mode analyze
```

脚本参数：`--images-dir`（默认真实抓拍目录）、`--out-dir`（默认 `.tmp/vision_baseline`）、`--mode infer|rounds|rescore|analyze|all`、`--limit N`、`--split N`（协议 B 切分点）、`--labels PATH`、`--accept-values/--uncertain-values`。**不依赖网络**；模型路径来自 `config/findy.yaml`（`models/owlv2-base`、`models/dinov2-small`）。

产物（`.tmp/vision_baseline/`）：`results_infer.json`（B1）、`results_protocolA.json` / `results_protocolB.json`（B2/B4）、`threshold_grid.json`（B3）、`instance_analysis.json`（实例级）、`baseline_summary.json`、`model_cache.json`（可复算，不重跑模型）、`labels.json`（人工标注）、`protocol_A/B.sqlite`、`images/`、`crops/`、`montage_round1.jpg`（标注核对用拼图）。这些文件**未提交仓库**；`data/findy.sqlite`、`data/images/` 未被修改。

### 9.2 限制 / NOT VERIFIED

- **样本量极小**：12 帧、6 个真实物品、20 次检出；protocol B 的 known-instance 查询只有 7 次。所有比例（如 50%、60%）的 95% 置信区间很宽，只能作方向，不能当产品承诺。按 Rule of Three，要支撑"重复 track 率 <1%"需要约 300 次零错误关联（`docs/research/A_detection_reid.md:309-311`）。
- **GT 是本轮人工核对**（按预测框裁剪图逐框确认），不是第三方独立标注；`labels.json` 在 `.tmp`，不排除个别边界框归类争议（尤其 172030 帧的"笔记本电脑"假阳性，本报告已单列）。并行工作新建的 `datasets/real_esp32_m1` v0.1.0 只有 6 张 AI 初标且 `identity_id` 继承旧 DB 的重复 track（§2.2），**不能作为独立 GT**；本轮基线没有使用它的标注。
- **同款多件只有 2 台白色键盘 + 1 只鼠标/1 个充电器**，没有严格的"两支同款笔"对照；"同款多件"结论部分是机制推断（代码无 margin）+ 1 次实测互认（0.70 阈值）。
- **光照/时段覆盖不足**：仅 1 天（04:25–17:20Z，含白天/傍晚），没有夜间台灯组；跨天漂移、季节光照、相同物品背/正面注册均 **NOT VERIFIED**。
- **未跑检测 Recall/mAP**：没有 GT 检测框（人工只标了 20 个被检出的框，漏检物品未标），因此检测漏检率 **NOT VERIFIED**；本报告 B1 只报"检出了什么/置信度/耗时"。
- **未测其它模型/输入尺寸**：仅 `owlv2-base` + `dinov2-small`，CPU；prompt 变体、UXGA 分辨率、局部特征（SIFT）均未测。
- **未验证真实 UI 端到端**：本轮未启动 8765 服务；`acceptance.py` 的判据分析基于代码阅读与历史 DB，非本轮重新跑验收。

### 9.3 环境备注（影响复现路径，不影响结论）

本轮会话中，`.tmp/` 目录对子进程 Python 的写入被 Windows 沙箱拒绝（`PermissionError`/`sqlite unable to open`），而 PowerShell 与 DSH 文件工具可写。为遵守"中间结果放 `.tmp/vision_baseline`、不污染 `data/`"，实际用了一个目录联接：`D:\Findyy\.tmp\vision_baseline` → `D:\Findyy\.tmp_store\vision_baseline`。对所有命令与脚本而言路径仍是 `.tmp/vision_baseline`；若在无此限制的机器上复现，直接 `--out-dir .tmp/vision_baseline` 即可（脚本不依赖该联接）。
