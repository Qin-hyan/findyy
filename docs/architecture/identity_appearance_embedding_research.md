# Findy 身份与实例外观向量 研究设计（R4 预研）

| 项目 | 内容 |
|---|---|
| 文档类型 | 研究设计（**不实施**、不改业务代码、不装依赖、不启服务）；2026-11-27 |
| 范围 | v8 身份打分审计 → 失败模式量化 → 轻量实例外观向量 → 存储/召回/融合/遮挡/位置 → 实验设计与 R4 顺序 |
| 正式链路 | `findy/refactor/`（capture → vision → observations → identity → memory） |
| 目标硬件 | Raspberry Pi 5 8GB + AI Kit（Hailo-8L 13 TOPS，M.2 2242）；**第一版不上 NPU** |
| 硬红线 | 不恢复 DINOv2/OWLv2；不改 `observations` 表；Object 只能由用户创建；不给未实测的"能达到 X%"，未实测标 `NOT VERIFIED`/`估算`，缺数据标 `AWAITING USER INPUT` |

**证据标记**：`【代码】`=本轮读过仓库代码并给行号；`【实测值】`=仓库文件/配置可直接读到；`【外部】`=官方文档/论文（附 URL）；`【估算】`=本设计的计算，需实测确认；`【推断】`=无直接证据的判断。

---

## 0. 结论摘要（TL;DR）

1. **v8 是"零外观证据"的身份系统**：六项加权 `0.35 文本 + 0.25 颜色 + 0.15 区域 + 0.10 同相机 + 0.10 bbox IoU + 0.05 时间`（`findy/refactor/identity.py:152-159`）；`observations` 表无向量列（`findy/schema.sql:544-571`）；`findy/refactor/` 全目录 grep `embedding|cosine` **0 命中**（本轮实测）。
2. **同款同色两件的外观区分力恒等于 0**：若 `category/description/color_hist/region/camera` 全同，则 `s(o,X) − s(o,Y) = 0.10·ΔIoU + 0.05·Δtime`——身份差异只能从 **0.15 的位置/时间先验**泄漏，而这两项不是身份证据。
3. **一个已量化的硬缺陷：物品换区域后分数上限 0.75 < auto_link 0.82**（`0.35+0.25+0.10+0.05`），因此**搬家后的物品在 v8 中 100% 不可能自动恢复身份**，只能落候选（0.75 ≥ 0.62）。该结论只用权重表即可验证，不依赖实验。
4. **轻量向量的定位不是"替代打分"，而是补上缺失的实例证据 + 把 O(Object×Obs) 的两两比较降级为 kNN 召回**。现状 `evaluate_observation` 对每个 ACTIVE Object 遍历 ≤500 条历史观测做 `json.dumps` 级比较（`identity.py:199-211`、`:113`）。
5. **选型推荐：MobileNetV3-Small（ONNX, 224², 576-d penultimate）作为第一版基线**——2.54 M 参数、官方口径 9.8 MB、`onnxruntime` **已在依赖里**（`requirements.txt:18`）⇒ 零新依赖。EfficientNet-Lite0 精度更高但体积/耗时翻倍；MobileViT-XXS 的 transformer op 在 ARM 上风险高；OpenCV 传统描述子只作兜底。
6. **诚实结论：ImageNet 预训练特征不足以区分同款**（类级特征会把双胞胎余弦拉到 0.85–0.95，`【推断】`必须实测）。故分两段：**R4 做"类/色门控 + 时间局部 kNN 召回 + 只出候选"**（可解释、零风险），**度量学习（ArcFace/Triplet）留到 R5 且必须先有真实双胞胎数据**。
7. **NPU 第一版不做是对的**：8/8L 软栈已与 Hailo-10H/15 分叉，最后一套是 HailoRT 4.24.0 / DFC 3.34.0（`【外部】`Hailo 社区），DFC 仅 x86 Linux，HEF 与版本强绑定；而 embedding 负载仅 0.06 GFLOPs/张，NPU 收益小于集成成本。
8. **切换纪律**：新分数在第 6.3 节标定并产出 calibration report 前，**只允许 shadow 写入与只读展示，不得替换线上 `evaluate_observation` 决策**。

---

## 1. 现状审计

### 1.1 v8 正式链路

`findy/refactor/pipeline.py:45` `process_capture` 串起五阶段；`findy/refactor/runtime.py:15-32` 是组合根 `V8Runtime`。

| 阶段 | 入口 | 关键事实 | 证据 |
|---|---|---|---|
| capture | `V8CaptureEngine.capture` | 先过隐私门；未过则 `privacy_failed` 不入库 | `findy/refactor/capture.py:55`、`:86`、`:112` |
| prepare | `prepare_for_vision` | 隐私复核 + 可选 FSRCNN 超分 + **对超分图再验隐私** | `capture.py:215`、`:230`、`:246` |
| vision | `analyze_vision` | 只调云端 VLM；prompt 明令禁止模型判断"是否同一物品"；最多 15 detection | `findy/refactor/vision.py:96`、`:27`、`:29`、`:196` |
| observations | `create_many` | bbox 8% margin 裁图、15 维颜色直方图、写 crop JPEG(q=90)、**无任何向量** | `findy/refactor/observations.py:38`、`:60`、`:63`、`:67`、`:75-81` |
| identity | `evaluate_observation` | 六项加权 + 候选落库 + 可选 auto-link | `findy/refactor/identity.py:193`、`:115` |
| memory | `refresh_object` | 仅相邻两次"位置已知"观测 region 不同时写 `object_moves`，无位置表 | `findy/refactor/memory.py:24`、`:34-40`、`:44` |

**打分分项实现**（决定第 2 节所有量化结论）：

| 分项 | 实现 | 数值行为 | 证据 |
|---|---|---|---|
| text | token 集合交集 / min(集合大小)，纯字符串，不用视觉模型 | 同 category + 同 description ⇒ **1.0** | `identity.py:28-41`、`:118-124` |
| color | 15 维直方图 L1：`1 − 0.5·Σ|a−b|` | 同款同色 ⇒ **≈1.0** | `identity.py:44-63` |
| region | id 或 name 相同 ⇒ 1.0；任一方缺失 ⇒ 0.5；**都不同 ⇒ 0.0** | 跨区域直接 0 | `identity.py:144-149` |
| same_camera | 相同 ⇒ 1.0，否则 0.0 | 单机位恒 1.0 | `identity.py:150-151` |
| bbox_iou | 归一化 bbox IoU | 移动后 → 0 | `identity.py:74-82`、`:140` |
| time | ≤1h⇒1.0 / ≤1d⇒0.8 / ≤7d⇒0.6 / else 0.3；缺失⇒0.5 | 小时级恒 1.0 | `identity.py:85-102` |

**候选生成与状态机**：候选池 = 全部 `ACTIVE` Object（`identity.py:199`，上限 2000）；同帧互斥靠"目标已存在同 `capture_id` 观测则跳过"（`identity.py:203-208`）；分数 ≥ `v2_candidate_threshold=0.62` 才落 `identity_candidates`，最多 3 条（`identity.py:213`、`:219-233`；`findy/config.py:181`、`:184`）；margin **在阈值过滤前**由全部 scored 的 top1−top2 计算（`identity.py:214-216`）；auto-link 为五重与门：`v2_auto_link_existing` ∧ top1 ≥ 0.82 ∧ (margin 为 None 或 ≥ 0.08) ∧ `recognition_status=="recognized"` ∧ 目标 ACTIVE（`identity.py:240-247`；`config.py:182-183`、`:185`）；`recognition_status` 仅在 `confidence ≥ 0.45` 且 VLM 未标 unknown/uncertain 时为 `recognized`（`observations.py:71-74`）。Observation 生命周期 `unresolved → candidate → linked/confirmed/rejected`（`schema.sql:561-562`），**Object 只能由 `claim`/`create_object_from_observation` 创建**（`identity.py:278`、`:335`、`:4-8`）。历史回溯用同一打分，额外要求"文本或 IoU 有实质证据"（`identity.py:470`、`:494-500`），回溯 auto-link 还要求同相机（`identity.py:523-528`）。

### 1.2 旧链路（已降级，事实保留）

| 项 | 事实 | 证据 |
|---|---|---|
| 外观模型 | DINOv2 ViT-S/14，CLS token + L2 | `findy/embedder.py:35`、`:104`、`:107-109` |
| 权重 | `embedding 0.70 / color 0.15 / zone 0.10 / recency 0.05` + `spatial_bonus 0.15` | `findy/config.py:239-243`、`findy/matcher.py:78-106` |
| 三态判定 | matched ≥0.82 / ambiguous ∈[0.70,0.82) / new <0.70；小目标（面积 ≤2% 且 score ≥0.50）new→ambiguous | `config.py:248-253`、`matcher.py:109-164` |
| 强外观重识别 | embedding ≥0.94 且 score ≥0.72 且 margin 足 ⇒ 强制 matched | `config.py:274-275`、`findy/pipeline.py:472-483` |
| 候选池 | 同类 ∪ 可混淆类别组（键盘/笔记本、手机/充电器） | `pipeline.py:382-386`、`config.py:259-261` |
| 同帧互斥 | `used_track_ids` 贪心占用（非最优分配） | `pipeline.py:363`、`:390-391`、`:496` |
| 多视角 | `track_views` 多角度向量取 max | `schema.sql:206-218`、`pipeline.py:405-421`、`:750` |
| 位置维护/回溯 | `set_track_last_observation` 用 CASE 守卫"只有更晚才推进"；`_score_detection` = 0.82·visual + 0.13·color + 0.05·zone 且同帧跳过 | `findy/db.py:362-390`、`findy/identity.py:340-359`、`:391-394` |
| 权重体积（实测） | `models/dinov2-small/model.safetensors` **88,249,960 B**；`models/owlv2-base/model.safetensors` **619,918,824 B** | `【实测值】`磁盘列举 |
| 当前状态 | `requirements.txt` 已删 torch/transformers；`embedder_mode: optional` | `requirements.txt:1-3`、`config.py:172`、`config/findy.yaml:46` |

**约束确认**：`tests/test_v8_architecture.py:371-385` 用 AST 禁止 `findy/refactor/*.py` 导入 `findy.detector / findy.embedder / findy.pipeline`。该测试禁的是**旧模块**而非 `onnxruntime` 本身 ⇒ 在 refactor 内新增 ONNX 外观引擎不违反现有红线，但应补一条等强度测试（11.4）。

### 1.3 现状链路图

```mermaid
graph TD
    subgraph V8["v8 正式链路 findy/refactor"]
        C1["capture.py:55 隐私门"] --> P1["prepare_for_vision:215 隐私复核+超分+复核"]
        P1 --> V1["vision.py:96 analyze_vision 云端 VLM -> vision_results:662"]
        V1 --> O1["observations.py:38 create_many bbox 裁图 + 15 维颜色直方图 + crop q=90"]
        O1 --> OB[("observations:544 无任何向量列")]
        OB --> I1["identity.py:193 evaluate_observation"]
        I1 --> SC["identity.py:115 _score 0.35T+0.25C+0.15R+0.10K+0.10I+0.05Tm"]
        SC --> CD[("identity_candidates:577")]
        SC --> AU{"auto_link 五重与门 identity.py:240-247"}
        AU -->|"满足"| LK["observations.object_uid 写入"]
        AU -->|"不满足"| CD
        LK --> M1["memory.py:24 仅 region 变化才写 object_moves"]
    end
    subgraph LEG["旧链路 findy/ 已降级"]
        E1["embedder.py:35 DINOv2 88.2MB + torch"] --> M2["matcher.py:78 0.70 外观+0.15 色+0.10 区域+0.05 时间"]
        M2 --> T1[("tracks / detections / track_views")]
    end
```

### 1.4 结构性/性能问题（本轮新发现）

| 问题 | 量化 | 证据 |
|---|---|---|
| 两两比较复杂度 | 每 observation 对 `min(N_ACTIVE,2000)` 个 Object × 每 Object ≤500 观测；100 个 Object 即 **5 万次 `_score`**，每次内部 `json.dumps(appearance)` | `identity.py:199`、`:202`、`:113`、`:122`、`:135` |
| N+1 查询 | `list_objects` 对每个 Object 再跑 3 条 SQL ⇒ 200 个 Object = **600 SQL/页** | `store.py:56-74`、`:76-93`（`:78`、`:83`、`:92`） |
| margin 语义漏洞 | 只有 ≥2 候选才有 margin；**同款另一件尚未建档时 margin=None，auto-link 直接放行** | `identity.py:214-216`、`:244` |
| 位置能力缺失 | 无 `last_seen_position/estimated_position/position_confidence`；位置只是"最近一条观测的 region_name" | `memory.py:99-110`；三字段在**代码与 schema 中 0 命中**（仅既有审计文档提及） |

### 1.5 三个缺失字段与既有"预测不得覆盖事实"红线

- 三字段**在本仓代码与 schema 中均不存在**（本轮 grep 仅命中 `docs/architecture/findy_pi5_desktop_migration_audit.md`）⇒ 涉及它们的现网行为一律 `NOT VERIFIED`（不存在即无行为）。同类红线先例：`ai_habit_inferences` 有 `is_prediction` 列并注明"绝不写入 last_observation / last_seen_location"（`docs/architecture/findy_pi5_desktop_migration_audit.md:414` 引用 `findy/lifecycle.py:381-391`）⇒ 第 8 节沿用同一原则。

---

## 2. 失败模式分析（公式量化）

### 2.1 先把上限算清楚（纯权重推导，与实现无关）

| 场景 | 文本 | 颜色 | 区域 | 相机 | IoU | 时间 | 合计 | 与 0.82 |
|---|---|---|---|---|---|---|---|---|
| 同区域、同款同色、未移动 | 1.0 | 1.0 | 1.0 | 1.0 | 0 | 1.0 | **0.90** | 过线 |
| 同区域但 bbox 交叠（堆叠） | 1.0 | 1.0 | 1.0 | 1.0 | 0.3 | 1.0 | **0.93** | 过线（更危险） |
| **跨区域 + 移动（IoU=0）** | 1.0 | 1.0 | **0** | 1.0 | **0** | 1.0 | **0.75** | **永不达标** |
| 跨区域但 region 未知（0.5） | 1.0 | 1.0 | 0.5 | 1.0 | 0 | 1.0 | **0.825** | 刚好压线 |
| 时间 >7 天（0.3），其余满分未移动 | 1.0 | 1.0 | 1.0 | 1.0 | 0 | 0.3 | **0.865** | 过线 |

**结论 A**：`region=0 且 IoU=0` 时上限 0.75，因此"物品被移到另一个区域"**等价于身份彻底断裂**。这是当前最确定、可复现的失败，不需要数据集即可判定。

### 2.2 同款同色两件：区分力恒为 0

设 X、Y 的 `category/description/color_hist/region/camera` 全同，则对任意观测 o：

```
s(o,X) − s(o,Y) = 0.10·(IoU(o,X) − IoU(o,Y)) + 0.05·(Tm(o,X) − Tm(o,Y))
```

外观项（0.35+0.25=0.60）与区域/相机项（0.15+0.10=0.25）差值**恒为 0**；唯一差量来自 IoU 与时间，合计上限 **0.15**，而这两项是"东西还在原处/刚看过"的时空先验，不是"这是哪一件"的身份证据。

- 若 Y 未建档：候选只剩 X ⇒ `margin=None` ⇒ `0.90 ≥ 0.82` ⇒ **auto-link 直接误挂**（`identity.py:244` 的 `margin is None` 放行）。
- 若 X、Y 都建档：两者同为 0.90，`margin=0 < 0.08` ⇒ 只出候选，**每次重现都要用户点一次**。

**结论 B**：错挂只发生在"另一件还没建档"这条路径上，且一旦发生即长期固化（后续每次都是 0.90、同样的文本/颜色/区域）。这是必须引入实例级外观向量的根本理由。

### 2.3 遮挡后重现：被"文本抖动"单点击穿

`text` 权重 0.35，文本来自 VLM 每次自由生成。反解 auto-link 阈值：`0.90 − 0.35(1−x) < 0.82 ⇒ x < 0.771`。
即**文本相似度只要掉到 0.77 以下，即使颜色/区域/相机/时间全满分也过不了 0.82**；而 token 相似度对中文描述极敏感（`identity.py:28-41` 用 2-gram 补齐），"白色无线鼠标"→"白色鼠标"就会显著掉分。叠加遮挡导致 `identification_status=uncertain` → `recognition_status=unknown`（`observations.py:71-74`），auto-link 又被第四条件直接否决（`identity.py:245`）。⇒ **遮挡重现几乎只能走"候选 + 用户确认"**。

### 2.4 物品移动（结论 A 的工程后果）

| 现象 | 机制 | 后果 |
|---|---|---|
| 换区域 | region 0.0、IoU 0.0 ⇒ 上限 0.75 | 永不 auto-link |
| 同区域挪位置 | region 1.0、IoU≈0 ⇒ 0.90 | 仍能 auto-link（位置先验掩盖移动） |
| 移动后原位被别物占位 | IoU 可能非 0 但指向错误位置 | 0.10 的 IoU **加分给错误假设** |

⇒ v8 的移动处理是"**同区域靠运气、跨区域必断**"，且 IoU 项在移动场景下是反向证据。

### 2.5 小物品与密集堆叠

**小物品**：触发链 = bbox 小 ⇒ VLM 置信度低 ⇒ `confidence < 0.45` ⇒ `recognition_status="unknown"`（`observations.py:71-74`）⇒ auto-link 条件 4 失败（`identity.py:245`）⇒ **天生不可能自动归户**。颜色项对小 crop 反而更稳（`imaging.py:187-243`），但 IoU 对小框是噪声（几像素抖动即 IoU→0）；更极端的是 `crop_with_margin(min_side=12)`（`imaging.py:160-179`）短边 <12 px 直接返回 None ⇒ **根本不产生 observation**（`observations.py:60-62`）。
**密集堆叠**：相邻两件 bbox 交叠时，双胞胎场景的 margin 被 `0.10·ΔIoU` 污染，可给出 0.03–0.05 的**伪 margin**，刚好接近 0.08 阈值 ⇒ "有时能过、有时不能过"；同时单机位下区域项对**所有候选恒为 1.0**，等于 0.15 常数偏置——对区分零贡献却把所有人的分数一起抬高。

### 2.6 失败模式汇总

| 失败模式 | 触发条件 | 量化依据 | 现状结果 | 根因 |
|---|---|---|---|---|
| 同款错挂 | 另一件未建档 | 0.90 vs 0.82，margin=None | 永久错挂 | 无实例外观证据 |
| 同款并列 | 两件都建档 | margin=0 < 0.08 | 永远问用户 | 同上 |
| 跨区域移动断档 | region 变化 | 上限 0.75 | 只能候选 | 把位置当身份证据 |
| 遮挡重现断档 | 文本抖动 + unknown | x<0.771 即失败 | 只能候选 | 0.35 权重押在 LLM 文本 |
| 小物品不归户 | conf<0.45 | 条件 4 否决 | 只能候选 | 无外观兜底 |
| 堆叠伪 margin | IoU 交叠 | ΔIoU·0.10 ≈ 0.03–0.05 | 时好时坏 | IoU 混入身份分 |

---

## 3. 轻量实例外观向量方案

### 3.1 候选模型对比

| 模型 | 参数量 | 输入 | ImageNet top-1 | ONNX fp32 | INT8 | Pi5 CPU 单张（**估算/需实测**） | 许可 | 证据 |
|---|---|---|---|---|---|---|---|---|
| **MobileNetV3-Small** | 2,542,856 | 224² | 67.668% | **9.8 MB**（官方口径） | ≈2.6–3.0 MB | **10–25 ms** | BSD-3 | `【外部】`[torchvision](https://docs.pytorch.org/vision/master/models/generated/torchvision.models.mobilenet_v3_small.html) |
| EfficientNet-Lite0 | 4.7 M | 224² | 75.1%（INT8 74.4%） | ≈18.8 MB（=4.7M×4B 估算） | ≈4.7 MB | 25–50 ms | Apache-2.0 | `【外部】`[TF TPU Lite README](https://raw.githubusercontent.com/tensorflow/tpu/master/models/official/efficientnet/lite/README.md)（Pixel4 4 线程 FP32 12 ms / INT8 6.5 ms） |
| MobileViT-XXS | 1.3 M | 256² | 69.0% | ≈5.2 MB | ≈1.4 MB | **40–100 ms（高风险）** | MIT（timm） | `【外部】`[ICCVW 2023 表](https://openaccess.thecvf.com//content/ICCVW2023/RCV/papers/Zheng_Lightweight_Vision_Transformer_with_Spatial_and_Channel_Enhanced_Self-Attention_ICCVW_2023_paper.pdf)（1.3 M / 0.4 GFLOPs / 69.0%） |
| OpenCV 颜色+ORB | 0 | 任意 | 不适用 | 0（代码） | 0 | **1–3 ms** | BSD | `【代码】`颜色已在用：`findy/imaging.py:187` |
| ~~DINOv2 ViT-S/14~~ | 21 M | 224–518 | 线性探针强 | **88.2 MB（实测）** + torch | — | 500 ms+ | Apache-2.0 | `【实测值】` `models/dinov2-small/model.safetensors` = 88,249,960 B；**用户已决定不恢复** |
| ~~OWLv2-base~~ | ~150 M | — | — | **619.9 MB（实测）** | — | 秒级 | Apache-2.0 | `【实测值】` `models/owlv2-base/model.safetensors` = 619,918,824 B；**排除** |

| 方案 | 优点 | 缺点 | 风险 | 验证方式 |
|---|---|---|---|---|
| ① MobileNetV3-S | 9.8 MB / 0.06 GFLOPs / **onnxruntime 已在依赖**；ARM 无奇异算子；576-d 池化特征适合余弦 | ImageNet 是类级特征，双胞胎区分力弱；67.7% top-1 对细粒度杂物语义有限 | 把"类级相似"当"实例相似"⇒ 分数虚高却无区分力，直接替换 0.35 文本权重会造新误挂 | 与 Lite0 同一批真实 crop 比 `Recall@3` 与 TwinDisc@1；**先证明它在 twin 上不可用，再决定是否上度量学习** |
| ② EfficientNet-Lite0 | 75.1%，仅高 7.4 pt 但仍移动级；官方 FP32/INT8 齐全 | MAdds 407 M ≈ 6.8× MNV3-S；体积约 2× | 15 crop × 50 ms = 0.75 s/帧，挤占 `identity_ms` 预算（`findy/db.py:1012` 有此槽位） | 测 batch=8 吞吐（非单张延迟）；<15 张/秒则淘汰 |
| ③ MobileViT-XXS | 1.3 M / 0.4 GFLOPs 最轻；混合架构有全局感受野 | `unfold`/attention 在 ORT-ARM 上常无优化内核；timm 与论文实现有差异 | 耗时不可预测（可能慢 3–10×）；NPU 路径 op 支持更差 | 先导出 + ORT CPU 实测；单张 >60 ms 直接淘汰 |
| ④ OpenCV 颜色+ORB | 零模型零依赖（opencv 已在 `requirements.txt:16`）；1–3 ms；完全可解释；颜色直方图已在生产链路（`observations.py:63`） | **无实例区分力**（同款同色 L1≈0，`identity.py:55-63` 已是实证）；ORB 对无纹理/圆柱/反光失效，40–200 px crop 关键点极少 | 误以为"加 ORB 就解决同款"而做出错误切换决策 | 只在纹理丰富子集（书/包装盒/键盘）看匹配内点分布；定位为**降级兜底**（模型加载失败时退回现有 color+text，行为不变） |

### 3.2 候选方案对比流程

```mermaid
graph TD
    A["输入: 每帧 <=15 个 VLM bbox crop observations.py:60-68"] --> B{"crop 短边 >= 32px 且 onnxruntime 可用?"}
    B -->|"否"| B1["降级: quality=low 不写向量<br/>或 OpenCV 颜色+ORB + appearance_degraded"]
    B -->|"是"| D["MobileNetV3-Small ONNX 224x224<br/>ImageNet mean/std -> 576-d 池化"]
    D --> E["L2 归一化 -> float16 BLOB observation_embeddings"]
    E --> F{"用途"}
    F -->|"候选召回"| G["时间局部 kNN 第 5 节"]
    F -->|"融合打分"| H["余弦映射 a in 0..1 第 6 节"]
    F -->|"长期档案"| I["object_prototypes 每 Object <=8 视图"]
    D -.->|"对比实验臂"| J["Lite0 / MobileViT-XXS 同批 crop 比 Recall@3 + TwinDisc@1"]
```

### 3.3 训练/微调策略：ImageNet 特征 vs 度量学习

| 路线 | 做法 | 优点 | 缺点 | 风险 | 验证方式 |
|---|---|---|---|---|---|
| **A. 零样本 ImageNet 余弦**（R4 采用） | penultimate 特征 + L2 余弦 | 零训练零标注、可立即 shadow、可解释、可回退 | **同款区分力弱**；类内方差大（光照/角度） | 分数分布不对齐"是否同一件"，阈值难定 | 画两类距离分布：同身份对 vs 同款不同件对；重叠 >60% 则 A 不可用于自动决策 |
| B. Triplet/对比学习（R5 候选） | 三元组 + margin loss | 直接优化"是不是同一件"，无需分类头 | 需要大量同款不同件对（恰是最难采的数据）；要引 torch | 过拟合少数物品；模型漂移 | 按天切 split 看 TwinDisc@1；提升 >15 pt 才上线 |
| C. ArcFace/CosFace（R5 候选） | 每实例当一类 + 角度 margin | 显式推远同款不同件；大库稳定 | 类数=实例数，新增实例需重训/增量；生命周期复杂 | 类别不平衡；删物品后类失效 | 留出法：70% 实例训练，30% 未见实例做开集识别 |
| D. CLIP 类图文特征 | — | 语义强 | 与"同一件实物"目标不对齐；体积大 | 违反轻量约束 | 不评估，排除 |

**推荐与理由**：

1. **R4 只做 A**。(a) 无任何真实双胞胎数据（`docs/DATASET_SPEC.md:6-13`：12 张真实抓拍、6 张 AI 初标、0 张人工复核）；(b) 度量学习在没有 hardest negative 时**只会学到类级特征**，与 A 等价却引入 torch（违背"不恢复重依赖"）；(c) A 的产物（向量表 + kNN）是 B/C 的必要基础设施。
2. **A 的定位写死**：只用于 ① 颜色/类别之外的第三路证据（低权重）、② 候选召回（召回不要求精确）、③ 同款"疑似并列"检测；**不单独决定 auto-link**。
3. **B/C 启动门槛（硬条件）**：只有"同身份对 / 同款不同件对"距离分布**已实测且 AUC ≥ 0.85** 才启动微调。防止"先训模型再找问题"。

### 3.4 输入裁剪策略

| 策略 | 定义 | 优点 | 缺点 | 风险 | 验证方式 |
|---|---|---|---|---|---|
| S1 bbox+8% margin（现状） | 复用 `crop_with_margin`（`imaging.py:160`） | 零改动；与 UI 展示图一致 | 背景占比不稳；小物品背景主导 | 颜色直方图被背景污染 | 与 S2/S3 比 Recall@3 |
| **S2 紧裁 + pad 正方形**（推荐） | 紧 bbox → `ImageOps.pad` 到 1:1 → resize 224 | 消除长宽比畸变；224² 不拉伸 | 细长物品（数据线）仍畸变 | 边缘物品 pad 到画面外 | 同上 |
| S3/S4 整图+mask 与双通道 | 整图输入只留 bbox 内像素；或 S1+S3 双通道 | 保留上下文 | 224² 下 bbox 只剩几十像素 ⇒ **小物品信息被稀释**；双通道 2× 算力/存储 | 隐私区域在整图里；复杂度 | 仅对照臂，预计小物品更差 |

**推荐 S2 为主、S1 为兼容**：224 固定输入下非正方形 resize 会改变几何比例；但 S1 的 8% margin 对颜色特征是必要的（避免裁到物体边缘）。实现 = `crop_with_margin(0.08)` → pad 正方形 → resize 224。**不用 S3 做主力**：桌面场景 bbox 常只占画面 2–5%，224² 下有效像素 <50×50，与"小物品"直接冲突。

### 3.5 INT8 量化与精度影响

| 项 | 结论 | 依据 |
|---|---|---|
| 量化方式 | 先只做 **weights-only dynamic quantization**（`quantize_dynamic`） | 无需校准集，落地最快 |
| 体积 | 9.8 MB → ≈2.6–3.0 MB（**估算**） | 参数量×1 B + 少量 fp32 bias |
| 速度 | ARM CPU 通常 1.5–2.5×（**估算**） | Pixel4 参考：Lite0 FP32 12 ms → INT8 6.5 ms（`【外部】`TF Lite README） |
| 精度 | 分类 top-1 通常掉 0.5–1.5 pt（`【推断】`）；**对余弦的影响必须实测** | 余弦是相对量，量化噪声可能表现为"全体分数轻微收缩"而非乱序 |
| 关键验收 | 同批 crop 的 **top-1 邻居一致率 ≥95%** 与 **TwinDisc 变化 ≤1 pt** | 只看分类精度会漏掉排序级退化 |
| 静态量化 | 仅当动态量化单张 >40 ms 才考虑；校准集需真实桌面 crop 500–1000 张 | 需用户提供数据 ⇒ `AWAITING USER INPUT` |

**风险**：INT8 可能让双胞胎余弦分布进一步收窄、导致 margin 失效。**验证**：标定阶段同时跑 FP32/INT8，比较 6.2 节阈值最优点漂移；>0.03 则不改量化。

### 3.6 NPU（Hailo-8L）可行性、限制与版本约束

**硬件事实**：Raspberry Pi AI Kit = M.2 HAT+ 预装 Hailo-8L 13 TOPS（M.2 2242 外形），2024-06 发布，$70（`【外部】`[Raspberry Pi AI Kit 发布稿](https://evo.net.ua/ru/raspberry-pi-ai-kit/)）。8L 与 Hailo-8 的差别在 TOPS 与片上内存（具体片上内存本轮未取得官方数字 → `NOT VERIFIED`）。

| 约束 | 事实 | 证据 |
|---|---|---|
| 8/8L 最后一套软栈 | **HailoRT 4.24.0 / DFC 3.34.0 / Model Zoo 2.19.0** | `【外部】`[Hailo 社区官方回复](https://community.hailo.ai/t/download-problem/19749/8) |
| 新软栈不再支持 8L | DFC 5.4.0 只接受 `hailo10h`；对 `hailo8/hailo8l` 报错并要求回退 DFC 3.x | `【外部】`[pi-ai-trainer 记录](https://github.com/ShaunPrice/raspberry-pi-ai-trainer/blob/main/docs/hailo-sdk-setup.md) |
| HEF 只能 x86 Linux 编译 | DFC 仅 x86，无法在 Pi5（ARM）编译 ⇒ "x86 编译 → 拷 .hef" | `【外部】`[hailo-yolo-guide](https://github.com/seapanda0/hailo-yolo-guide) |
| HEF ↔ HailoRT 强绑定 | 官方不保证跨版本兼容，建议 DFC 与 HailoRT 匹配 | `【外部】`[Hailo 社区](https://community.hailo.ai/t/hailo-apps-update/19820/11) |
| Python 版本 | DFC 旧版要求 3.8–3.10；本仓库 venv 为 **3.11.7 / 3.14.3** ⇒ **必须用官方 Docker**，不能装进项目 venv | `【实测值】` `.venv/pyvenv.cfg`、`.venv314/pyvenv.cfg` |

**可行性判断**：224² / 0.06 GFLOPs 对 13 TOPS 属"极度轻载"（`【估算】`千帧/秒级）；**真正的瓶颈是 CPU↔NPU 传输、Python 调用开销与 HEF 批处理限制，不是算力**。因此：第一版不做 NPU 是正确决策（用户已定）；若未来做，路径是 DFC 3.34.0 Docker(x86) 编译 `mobilenetv3_small_224` → 单 HEF → `pyhailort` batch=1 循环，**验收指标是"每帧 15 crop 的 embedding 总耗时 <150 ms"而非峰值 TOPS**。风险：8L 软栈冻结在 4.24/3.34，Pi OS 升级可能导致驱动不兼容（`【推断】`），且 10H 之后的新卡与 8L 二进制不通用 ⇒ NPU 只能写成"可选加速层"，**CPU 路径必须永远可用**。

---

## 4. 存储与版本管理

### 4.1 新表设计（不改 `observations`）

**硬约束**：`observations` 一列都不能改（`schema.sql:544-571`），且 `Database._ensure_column` 只允许 `tracks/captures/detections` 三张表（`findy/db.py:147-153`，其它表直接 `raise ValueError`）。给 `objects` 加列**必须**改白名单 ⇒ 本设计**完全避开 ALTER**，用独立表承载新字段。

```sql
-- v9：只新增表/索引，不动既有表（append 到 schema.sql）
CREATE TABLE IF NOT EXISTS embedding_models (
  model_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, onnx_sha256 TEXT NOT NULL,
  backend TEXT NOT NULL, input_width INTEGER NOT NULL, input_height INTEGER NOT NULL,
  dim INTEGER NOT NULL, normalize TEXT NOT NULL DEFAULT 'l2', dtype TEXT NOT NULL DEFAULT 'float16',
  preprocessing_json TEXT, license TEXT, created_at_utc TEXT NOT NULL, retired_at_utc TEXT,
  status TEXT NOT NULL DEFAULT 'shadow');        -- shadow | active | retired
CREATE TABLE IF NOT EXISTS observation_embeddings (
  id INTEGER PRIMARY KEY,
  observation_uid TEXT NOT NULL REFERENCES observations(observation_uid) ON DELETE CASCADE,
  model_id TEXT NOT NULL REFERENCES embedding_models(model_id),
  crop_kind TEXT NOT NULL DEFAULT 'bbox_pad',    -- bbox_pad | bbox_margin | full_masked
  vector BLOB NOT NULL,                          -- float16 LE, dim*2 字节
  dim INTEGER NOT NULL, norm REAL NOT NULL, quality REAL NOT NULL DEFAULT 1.0,
  created_at_utc TEXT NOT NULL, UNIQUE (observation_uid, model_id, crop_kind));
CREATE INDEX IF NOT EXISTS idx_obs_emb_model_time ON observation_embeddings(model_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_obs_emb_obs ON observation_embeddings(observation_uid);
CREATE TABLE IF NOT EXISTS object_prototypes (   -- 长期档案, <=8 视图/Object
  id INTEGER PRIMARY KEY,
  object_uid TEXT NOT NULL REFERENCES objects(object_uid) ON DELETE CASCADE,
  model_id TEXT NOT NULL REFERENCES embedding_models(model_id),
  vector BLOB NOT NULL, dim INTEGER NOT NULL,
  source_observation_uid TEXT REFERENCES observations(observation_uid) ON DELETE SET NULL,
  weight REAL NOT NULL DEFAULT 1.0, created_at_utc TEXT NOT NULL,
  UNIQUE (object_uid, model_id, source_observation_uid));
CREATE INDEX IF NOT EXISTS idx_obj_proto_object ON object_prototypes(object_uid, model_id);
CREATE TABLE IF NOT EXISTS object_last_seen (    -- 真实观察位置, 单调, 永不回退
  object_uid TEXT PRIMARY KEY REFERENCES objects(object_uid) ON DELETE CASCADE,
  observation_uid TEXT NOT NULL REFERENCES observations(observation_uid) ON DELETE CASCADE,
  observed_at_utc TEXT NOT NULL,
  region_id INTEGER REFERENCES regions(id) ON DELETE SET NULL, region_name TEXT,
  bbox_norm TEXT, camera_id INTEGER REFERENCES cameras(id) ON DELETE SET NULL,
  confidence REAL NOT NULL DEFAULT 0, evidence_json TEXT, updated_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS position_estimates (  -- 预测层, 独立, 可过期, 绝不写回上表
  id INTEGER PRIMARY KEY,
  object_uid TEXT NOT NULL REFERENCES objects(object_uid) ON DELETE CASCADE,
  basis TEXT NOT NULL,                           -- decayed_last_seen | region_prior | none
  region_id INTEGER REFERENCES regions(id) ON DELETE SET NULL, region_name TEXT,
  bbox_norm TEXT, confidence REAL NOT NULL,       -- position_confidence
  valid_from_utc TEXT NOT NULL, expired_at_utc TEXT, created_at_utc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_pos_est_object ON position_estimates(object_uid, id DESC);
CREATE TABLE IF NOT EXISTS object_visibility (   -- 第 7 节状态机持久化
  object_uid TEXT PRIMARY KEY REFERENCES objects(object_uid) ON DELETE CASCADE,
  state TEXT NOT NULL DEFAULT 'unknown',         -- visible | occluded | not_observed | unknown
  since_utc TEXT NOT NULL, last_visible_utc TEXT,
  missed_opportunities INTEGER NOT NULL DEFAULT 0,
  decayed_confidence REAL NOT NULL DEFAULT 1.0, updated_at_utc TEXT NOT NULL);
```

`findy/db.py:145` 的 `PRAGMA user_version = 8` 需在实现时改 9，并保持幂等（`schema.sql` 全 `IF NOT EXISTS`；`findy/db.py:61-65` 直接 `executescript`）。**只追加、不改既有表** ⇒ 老库升级零风险，回滚只需不读新表。

### 4.2 索引与查询模式

| 查询 | 索引 | 理由 |
|---|---|---|
| 时间局部召回（第 5 节） | `observation_embeddings(model_id, id DESC)` + 既有 `idx_observations_time`（`schema.sql:575`） | 先按模型+时间窗取 id 段，再 join 拿时间/区域/类别 |
| 单 observation / Object 原型 / 位置读 | `UNIQUE(observation_uid, model_id, crop_kind)`、`object_prototypes(object_uid, model_id)`、`object_last_seen` PK、`position_estimates(object_uid, id DESC)` | 天然覆盖 / 每 Object 少量行 / 单行 / 取最新未过期 |

**不给 `vector` 建索引**：SQLite 无向量索引，本项目 N 小；`sqlite-vec` 属新依赖 ⇒ 明确排除。

### 4.3 BLOB 大小与增长估算

单条向量（dim=576）：float32 = 2304 B；**float16（推荐存储）= 1152 B**（误差 <1e-3 为 `【推断】`，需实测）；行开销 ≈80–120 B。

| 场景（`【估算】`：白天 12 h、60 s/帧） | obs/帧 | obs/天 | obs/年 | 向量/年 fp16 |
|---|---|---|---|---|
| 稀疏桌面 | 2 | 1,440 | 0.53 M | 0.6 GB |
| 典型桌面 | 5 | 3,600 | 1.31 M | **1.5 GB** |
| 密集桌面 | 15 | 10,800 | 3.94 M | 4.5 GB |

⇒ **全量保留不可行**，分两级：**L1 长期** `object_prototypes`（每 Object ≤8 视图 = 200×8 = 1,600 条，≈1.9 MB）；**L2 滚动** `observation_embeddings`（30 天窗 + **行数上限 100 k**，≈115 MB + 开销 ≈130 MB，FIFO 淘汰）。

淘汰沿用仓库既有 FIFO 思路（`findy/position_memory.py:176-210` 的 `enforce_quota`），**只删 L2 不动 L1**。对比：crop JPEG q=90 单张约 15–25 KB（`【估算】`），是向量的 **13–22 倍** ⇒ **"存向量、降图片保留期"是净收益**，可作为存储优化建议。

### 4.4 模型升级策略

| 策略 | 做法 | 适用 | 风险 |
|---|---|---|---|
| **双写（过渡推荐）** | 新模型以 `status='shadow'` 写入（`model_id` 不同 ⇒ UNIQUE 不冲突） | 灰度验证期 | 存储 ×2（短期可接受） |
| 重算 | 从历史 crop 重推理回填 | 老观测补向量 | crop 已被 FIFO 删除时不可重算 ⇒ 永久无向量 |
| 兼容读/退役 | 打分只用**一个** `status='active'` 模型，跨模型向量绝不混算；旧模型 `status='retired'` + 时间戳只读保留 | 永远/审计 | 无 / 存储不回收（量小可接受） |

**铁律**：`cosine(模型A向量, 模型B向量)` **无意义** ⇒ `model_id` 必须是必填参数、禁止默认值，并在 SQL 层强制 `WHERE model_id=?`。

---

## 5. 时间局部 kNN

### 5.1 两段式召回（SQL 预筛 → numpy 暴力 kNN）

**段 1（SQL 预筛，便宜可解释）**：

```sql
SELECT e.observation_uid, e.vector, e.dim, o.object_uid, o.observed_at_utc, o.region_id, o.category
FROM observation_embeddings e JOIN observations o ON o.observation_uid=e.observation_uid
WHERE e.model_id=? AND o.object_uid IS NOT NULL AND o.observed_at_utc>=?   -- 时间窗 7 天
  AND (o.region_id IN (...) OR o.region_id IS NULL)                        -- 区域预筛, 可关
ORDER BY o.observed_at_utc DESC LIMIT 5000;
```

**段 2（numpy）**：`np.frombuffer` 解包 → `(n,dim)` float32 → `M @ q`（已 L2 归一化，点积即余弦）→ `np.argpartition` 取 top-K → 按 `object_uid` 聚合（max 或 top-3 均值）→ 候选 Object 排序 + margin。

**不用 ANN（faiss/hnswlib）**：n≤5000 时暴力矩阵乘 <5 ms（`【估算】`），ANN 引入新依赖与索引维护成本，小 N 下召回无优势 ⇒ **明确排除新依赖**。

### 5.2 kNN 召回流程

```mermaid
graph TD
    Q["新 observation o identity.py:193"] --> G{"observation_embeddings 有行?"}
    G -->|"否"| F1["回退: 现有 6 项打分 identity.py:115 行为不变"]
    G -->|"是"| T["段1 SQL 预筛 model_id + 7天窗 + region/类别 LIMIT 5000"]
    T -->|"0 行"| F1
    T --> M["段2 numpy: M 5000x576 @ q -> argpartition top-32"]
    M --> A["按 object_uid 聚合 max 或 top-3 均值"]
    A --> R["候选排序 + margin = s1 - s2"]
    R --> D{"决策融合 第 6 节"}
    D -->|"高分且 margin 足且无 twin 风险"| AUTO["建议 auto_link, shadow 期只记录"]
    D -->|"灰区"| CAND["写 identity_candidates, evidence 带 embedding 分项"]
    D -->|"低于下限"| UNR["unresolved"]
```

### 5.3 数据量与耗时估算（`【估算】`，需 Pi5 实测替换）

| n（预筛后） | dim | MAC/查询 | 矩阵乘（Pi5 估 3–8 GFLOP/s） | BLOB 解包 | 合计 |
|---|---|---|---|---|---|
| 500 | 576 | 0.29 M | 0.1–0.2 ms | 0.5–2 ms | **≈2–5 ms** |
| 5,000 | 576 | 2.88 M | 0.7–2 ms | 5–15 ms | **≈8–20 ms** |
| 50,000 | 576 | 28.8 M | 7–20 ms | 50–150 ms | ≈60–180 ms（超预算） |
| 200,000（全库） | 576 | 115 M | 30–70 ms | 200–600 ms + **460 MB 内存** | **不可行** |

内存：5,000×576×4 B = **11.5 MB**（临时）；全库 200 k 需 460 MB ⇒ 必须预筛。**每帧成本**：15 obs × 20 ms = 300 ms ⇒ 优化为把 15 个 query 堆成 `(15,576)` 做一次 `M @ Q.T`（43 M MAC ≈15–40 ms，比 15 次单查快 5–10×），并让同帧共享预筛结果。**验收门槛**：`identity_ms`（`findy/db.py:1012` 已有该槽位）中 embedding+kNN 部分 P95 ≤120 ms/帧（15 crop）；超了先降 K 或缩时间窗，不砍功能。

### 5.4 与 Hungarian 的关系（何时才需要）

现状事实：v8 逐个 observation 独立决策，同帧靠 `capture_id` 跳过做互斥（`identity.py:203-208`、`pipeline.py:129-131`）；旧链路 `used_track_ids` 是**贪心占用**而非最优分配（`pipeline.py:363`、`:496`）；全仓 grep `linear_sum_assignment|hungarian|scipy|kalman` = **0 命中**，`requirements.txt` 无 scipy（`requirements.txt:1-18`）。

**结论：Hungarian 暂缓，启动条件可测量**：① 定义竞争冲突率 `C = 同帧 ≥2 个未归属 observation 且 top-K 候选有交集的帧数 / 总帧数`；② 当标定数据 `C ≥ 20%` **且** 贪心导致的一对一违规率 `≥3%` 时才引入（实现用 ≤120 行 Kuhn-Munkres，或 scipy 作**可选**依赖，不新增必装依赖）；③ 在此之前引入属过度设计——单机位低频抓拍（`pipeline.py:419-421` 每 15 s 最多提交一帧）下同帧多物体竞争是小概率场景。

**Kalman 同样暂缓**：仓库是低频提交（`pipeline.py:385-445` 的 burst 只在内存高频抓帧，`commit_gap` 默认 15 s 才落一帧），**没有连续轨迹可供滤波**；且桌面物品是"事件式移动"（放/取），不是匀速运动。

---

## 6. 融合评分

### 6.1 公式草案（R4 shadow 版）

```
a  = clip((cos − c_lo) / (c_hi − c_lo), 0, 1)      # 外观映射, c_lo/c_hi 待标定
t  = 现有 token 相似度                              # identity.py:37
c  = 现有 15 维颜色相似度                            # identity.py:55
sp = max(iou, 0.6·region_same, 0.3·region_diff)     # 修掉"跨区域=0"的一刀切
dt = time_similarity                                # identity.py:85
vis= 1.0 visible / 0.85 partial / 0.5 occluded      # 第 7 节状态
s_raw = 0.40·a + 0.15·t + 0.15·c + 0.20·sp + 0.10·dt
s     = s_raw × vis_mul
```

| 失败模式 | 现状 | 新公式的修法 |
|---|---|---|
| 跨区域移动断档（上限 0.75） | region=0、IoU=0 | `sp` 保底 0.3 ⇒ 上限提到 `0.40+0.15+0.15+0.06+0.10 = 0.86` |
| 文本权重押注过高 | 0.35 | 降到 0.15 ⇒ 需 `x<0.44` 才失败（原 `x<0.771`） |
| 无实例外观 | 无 | `a` 占 0.40，是新增最大单项 |
| 小物品 unknown 被硬否决 | 条件 4 一票否决 | 用 `quality` 降权替代一票否决（仍不允许小物品单独触发 auto-link） |
| 双胞胎零区分 | margin 仅双候选时生效 | 新增 **twin guard**（6.2） |

### 6.2 阈值与 margin

| 参数 | 草案 | 说明 | 现状 |
|---|---|---|---|
| `emb_candidate_threshold` | 0.55 | 进候选下限 | 0.62（`config.py:181`） |
| `emb_auto_link_threshold` | 0.80 | 自动归户阈值 | 0.82（`config.py:182`） |
| `emb_match_margin` / `emb_max_candidates` | 0.06 / 3 | top1−top2 间距 / 候选上限 | 0.08 / 3（`config.py:183-184`） |
| `c_lo / c_hi` / `twin_margin_penalty` | 0.45 / 0.95 / 0.10 | 余弦→[0,1] 映射区间；判定"同款并列"后抬高 margin 需求 | 新增，必须标定 |

**Twin guard（关键新增，直接针对 2.2 结论 B）**：若某 `category` 在历史 `captures` 中曾出现"同一 capture 内 ≥2 个同 category bbox"（用 `observations` 按 `capture_id + category` 分组即可判定，**零新数据**），则标记 `twin_prone=True`，此后该 category **一律不 auto-link，只出候选**。这是用廉价结构信号替代昂贵实例识别：产品上用户点一次即可，工程上把最危险的错误路径直接封死。

**反向保护**：`auto_link` 仍需"目标 ACTIVE ∧ recognized ∧ 非同帧 ∧ 非 twin_prone ∧ margin 达标"五条件（沿用 `identity.py:240-247` 结构，只替换打分）。

### 6.3 标定方法（未标定前不得替换线上逻辑）

**数据集**：复用既有规范（`docs/DATASET_SPEC.md`），它已定义本任务需要的两个 ID：`instance_id`（同图内唯一实例）与 `identity_id`（跨时段同一实物）（`docs/DATASET_SPEC.md:52-59`）。但当前只有 12 张真实抓拍、0 张人工复核（`DATASET_SPEC.md:6-13`）⇒ **AWAITING USER INPUT**：需 (a) 2–3 个工作日真实桌面抓拍（≥6 h/天，含真实遮挡与移动），(b) ≥2 组"同款同色双胞胎"摆放脚本（何时放 A、何时放 B），(c) 人工确认的 `identity_id` 标注（或授权我用 `tools/label_tool.py` AI 初标 + 人工抽检）。

| 指标 | 定义 | 目标（草案，实测后定） |
|---|---|---|
| TwinDisc@1 | 双胞胎 query 正确归到同一 `identity_id` 的比例 | ≥0.90，或全部进"待确认"（0 误挂） |
| ReID@1 | 遮挡/移动后重现的 top-1 正确率 | ≥0.80 |
| Recall@3 | 正确 Object 进入候选前 3 的比例 | ≥0.95 |
| IDSW rate | 身份翻转次数 / 重现次数 | ≤0.05 |
| FalseMergeRate | 不同 `identity_id` 被合并比例 | ≤0.005（硬上限） |
| AmbiguousRate | 落灰区需用户确认的比例 | ≤0.25 |

**扫参流程（固定顺序，禁跳步）**：① split **按天切分**（train=day1–2, test=day3）杜绝同物品泄漏，复用 `tools/eval_dataset.py:151` 的 `check_leakage` 与 `:185-204` 的 temporal gallery/query 防未来泄漏；② **单变量**：固定草案权重，只扫 `c_lo/c_hi` 与 `emb_match_margin`，看 TwinDisc/FalseMerge 的 P-R 曲线；③ **权重**：以 `FalseMergeRate ≤0.005` 为**约束**最大化 `Recall@3`，粗网格 3^5=243 组（CPU 可跑）；④ **阈值**：权重固定后扫 `auto_link_threshold`，使 `IDSW ≤0.05` 且 `AmbiguousRate ≤0.25`；⑤ **鲁棒性**：FP32 vs INT8、MNV3-S vs Lite0 各跑一遍，检查最优点漂移 >0.03 则该组合不上线；⑥ **产出** `docs/benchmarks/identity_calibration_<date>.md`（参数表 + 曲线 + 失败样本清单 + 复跑命令）；⑦ **验收口径**：报告必须由 `tools/eval_reid.py`（待新增）生成，原始预测文件入库可复跑，**不接受手写数字**。

### 6.4 未标定前的纪律（硬性）

| 阶段 | 允许 | 禁止 |
|---|---|---|
| R4.0–R4.2 | 写表、算向量、shadow 记录 kNN 结果到 `identity_candidates.evidence_json.embedding_shadow` | 改动 `identity_status` 的写入逻辑 |
| R4.3 | 离线标定、出报告 | 用标定中间结果直接影响线上阈值 |
| R4.4 | 配置开关 `appearance.enabled=True` 且报告通过评审后切换决策函数 | 无开关硬编码、A/B 直接全量 |

实现形式：`evaluate_observation` 新增分支，`mode == "shadow"` 时算新分但**不使用**，`mode == "active"` 才替换 `s`；默认必须是 `shadow`（与 `config.py:172` 的 `embedder_mode="optional"` 一致的保守风格）。

---

## 7. 遮挡与重识别

### 7.1 可见性状态机

| 状态 | 判定条件 | 可否作为"消失"证据 |
|---|---|---|
| `visible` | 本帧有该 Object 的 observation，且 `identification_status=identified`、`confidence ≥0.45` | 是（反证） |
| `occluded` | 有 observation 但 `identification_status ∈ {unknown, uncertain}`，或 `uncertainty_reason` 命中遮挡词（挡/遮/露出/部分），或该 Object 上次 `bbox_norm` 与其它 Object bbox IoU ≥0.2 | **否**（明确是"被挡"） |
| `not_observed` | 本帧是**有效观察机会**（`observation_opportunities.valid=1`，`schema.sql:222`），但该 Object 无 observation 且无 bbox 覆盖其上次位置 | 是，但需连续 N 次 |
| `unknown` | 本帧不是有效机会（离线/隐私门未过/VLM 失败/低质量） | **否** |

**迁移规则**：`unknown → visible`（首次归属成功）／`visible → occluded`（uncertain/被遮挡/被其它 bbox 覆盖）／`occluded → visible`（再次命中，恢复置信度）／`visible|occluded → not_observed`（有效机会未见）／`not_observed → not_observed`（missed++ 且衰减）／`not_observed → visible`（重现且匹配，部分恢复）／任一态 `→ unknown`（采集或 VLM 不可用，**不衰减**）。实现为 `object_visibility.state` 的显式迁移表（7 条边，禁止隐式默认值），可从 `identity_events` 重放校验。

### 7.2 消失-重现的置信度衰减与恢复

**衰减**（只在 `not_observed` 且 `valid` 时推进）：`confidence ← confidence · exp(−Δt_miss / τ_miss)`，`τ_miss = 7 天`（草案，需标定）；`missed_opportunities += 1`。
**恢复**（重现且匹配）：`confidence ← min(1.0, confidence + 0.30)`；`missed_opportunities ← 0`。

| 条件 | 动作 |
|---|---|
| `Δt ≤ 1 h` 且分数达标 | 正常 auto-link |
| `1 h < Δt ≤ 7 d` | 正常 auto-link，evidence 记衰减后 confidence |
| `7 d < Δt ≤ 30 d` | **降级为候选**（分数达标也不 auto-link） |
| `Δt > 30 d` 或 `decayed_confidence < 0.3` | 只出候选 + UI 标"很久未见，请确认" |

**为什么这样切**：v8 的 time 项在 >7 d 时已降到 0.6（`identity.py:100-102`），本就在压分；把"长期未见"显式降级为人工确认，是用产品交互换算法不确定性，符合 `docs/research/A_detection_reid.md:24-25` 的"注册照 + 用户确认"思路。

### 7.3 为什么 v8 结构上不会"遮挡→新建 Object"，以及残留风险

- **结构已封死**：Object 只能由 `create_object_from_observation` / `claim_existing` 创建（`identity.py:278`、`:335`），VLM/打分**没有任何路径**创建 Object（`identity.py:4-8` 明写）。故"遮挡期间误判消失并新建 Object"在 v8 **不可能发生**，最坏情况是 observation 停在 `unresolved`。
- **残留风险 1（旧链路）**：`findy/pipeline.py:514-533` 在 `status=="new"` 时直接 `create_track`，旧链路**会**自动建 Object；而 `architecture.legacy_api_enabled` 默认 **`True`**（`findy/config.py:197`）⇒ 风险仍在。→ 建议 R4 把它改 `False`，列为独立风险项（本轮不实施）。
- **残留风险 2（候选堆积 / `not_observed` 误判）**：① 遮挡重现若永远只出候选，`identity_candidates` 会膨胀（`schema.sql:577`，无 TTL）⇒ 需"候选 TTL"（如 30 天 `superseded`）与 UI 聚合；② `valid` 依赖采集成功 + 时间可信 + 非 replay（`findy/db.py:217-232` 的回填逻辑），若采集成功但 VLM 云端失败，`valid` 仍为 1 ⇒ 会误判"没看到"。**必须修**：把 `valid` 扩展为同时要求 VLM 成功（新增 `vision_ok` 条件），否则遮挡判定不可信。

---

## 8. 空间与历史位置

### 8.1 三个字段的定义

| 字段 | 承载表 | 定义 | 更新来源 | 单调性 |
|---|---|---|---|---|
| `last_seen_position` | `object_last_seen`（真实观察层） | 最近一次**真实观察到**的位置：`observation_uid + observed_at_utc + region_id/name + bbox_norm + camera_id` | 仅当 `observations.object_uid` 被写入/确认 | **严格单调前进**，回溯/补录永不倒退 |
| `estimated_position` | `position_estimates`（预测层，独立表） | 算法推算的"现在大概在哪"，含 `basis` | 定时或读时惰性重算 | 可自由更新/过期，**永不写回上表** |
| `position_confidence` | `position_estimates.confidence`；对象级另有 `object_visibility.decayed_confidence` | 0–1，位置可信度 = f(证据数, 距今天数, 区域先验, 遮挡状态) | 随上面两者联动 | 随证据衰减 |

### 8.2 更新规则（预测永不覆盖真实观察）

**规则 1（真实观察写入，单调）**：复用既有守卫思想——`findy/db.py:362-390` `set_track_last_observation` 用 `CASE WHEN last_seen_utc IS NULL OR ? > last_seen_utc` 保证"只有更晚才推进，回溯不倒退"。`object_last_seen` 的 upsert 必须带同一守卫：

```sql
ON CONFLICT(object_uid) DO UPDATE SET observation_uid=excluded.observation_uid,
  observed_at_utc=excluded.observed_at_utc, region_id=excluded.region_id, region_name=excluded.region_name,
  bbox_norm=excluded.bbox_norm, camera_id=excluded.camera_id, confidence=excluded.confidence,
  evidence_json=excluded.evidence_json, updated_at_utc=excluded.updated_at_utc
WHERE object_last_seen.observed_at_utc IS NULL OR excluded.observed_at_utc > object_last_seen.observed_at_utc;
```

**规则 2（预测只写自己的表）**：`position_estimates` 的写入函数签名与 SQL **不得出现 `object_last_seen`**；两个不同 repository 方法（`record_observed_position()` vs `upsert_estimate()`）+ 一条源码/AST 测试：`positions` 模块里 `position_estimates` 的 INSERT 不得引用 `object_last_seen`（同 `tests/test_v8_architecture.py:371` 风格）。
**规则 3（basis 必须可解释）**：`decayed_last_seen`（取真实位置，置信度按 7.2 衰减）/ `region_prior`（历史最高频区域，可复用 `findy/position_memory.py:230-281` 的 `region_counts` 思路，置信度上限 0.5）/ `none`（无证据 ⇒ 显式 `unknown`，**不编位置**，与 `findy/refactor/memory.py:1-6` "never invent desk left" 纪律一致）。
**规则 4（读接口）**：API 必须返回 `source: "observed" | "estimated"` 与 `as_of_utc`，前端不得把 estimated 说成"刚看到"。挂在既有 `/api/v2/objects/{uid}/last-seen`（`findy/refactor/api.py:629`）扩展字段，不新增端点。

### 8.3 与 `object_moves` 的关系

`object_moves` 现在只在"相邻两次位置已知观测 region 不同"时生成（`memory.py:34-40`、`:44-73`），是**事件**；`object_last_seen` 是**状态**；`position_estimates` 是**预测**——三者职责不重叠，`object_moves` 既有行为**不需改**。一致性改进：让 `object_moves` 同时把 `from/to_bbox_norm` 写进 `evidence_json`（`memory.py:62-70` 已写 from_bbox/to_bbox，`schema.sql:648-660` 无需改表），供后续 IoU 级移动判定。

---

## 9. 风险与兼容性

| 风险 | 触发条件 | 概率 | 影响 | 缓解 | 验证 |
|---|---|---|---|---|---|
| **ID-switch / 误合并** | 双胞胎 + twin guard 未命中；外观虚高 + margin 不足 | 中 | 高 | twin guard 一票否决；>7 d 降级候选；`identity_events` 全量审计；**永不自动合并两个 Object**（`identity.py:629` `merge_objects` 仅用户调用） | 回放统计 IDSW；FalseMergeRate ≤0.005 硬门槛 |
| **模型漂移** | 换权重/量化/预处理 | 中 | 中（分数平移致阈值失效） | `onnx_sha256` + `status` 状态机；切换必须重标定；双写过渡 | top-1 邻居一致率 ≥95% |
| **隐私（crop 含人/屏幕）** | VLM bbox 落在人/手机上 | 低-中 | 高（合规） | crop 来自**已过隐私门的图**（`pipeline.py:123-127` 用 `prepared["image"]`）；仍建议 bbox 与 `privacy_json.regions` 相交时**不写向量**、只留颜色 | 隐私回归测试 + 抽检 200 张 crop |
| **存储增长** | L2 无上限 | 高（必然） | 中 | 100 k 行 + 30 天窗 FIFO；L1 仅 8 视图/Object | 周度 `usage_bytes` 监控（参考 `position_memory.py:106`） |
| **性能回退** | 15 crop × 推理 | 中 | 中 | batch 推理 + 同帧共享矩阵；`identity_ms` P95 ≤120 ms | 固定 15 crop 合成输入压测 |
| **依赖回潮** | 有人为"提精度"加 torch/DINOv2 | 中 | 中（违背用户决定） | 新增 AST 测试：`findy/refactor/**` 不得 import torch/transformers/timm；`requirements.txt` 不得追加 | pytest 门禁 |
| **兼容旧库** | 老库无新表 | 高 | 低 | 全 `CREATE TABLE IF NOT EXISTS`；代码"表不存在则功能关闭" | 真实老库副本跑 `init_schema` 幂等 |

---

## 10. 实验设计

### 10.1 需要的数据（AWAITING USER INPUT）

| 数据 | 用途 | 规模 | 状态 |
|---|---|---|---|
| 真实复杂桌面多时段抓拍 | 训练/标定/测试主干 | 2–3 天 × ≥6 h，间隔 ≤60 s | **AWAITING USER INPUT** |
| 同款同色双胞胎摆放脚本 | 构造 hardest negative | ≥2 组，每组 ≥30 次交替 | **AWAITING USER INPUT** |
| 遮挡事件脚本 | 遮挡/重现标定 | ≥10 次（不同遮挡物、时长 1 min–2 h） | **AWAITING USER INPUT** |
| 移动事件脚本 | 跨区域/同区域移动 | ≥10 次（跨区域 ≥5 次） | **AWAITING USER INPUT** |
| `identity_id` 人工标注 | 全部指标的前提 | 与抓拍同规模 | **AWAITING USER INPUT**（可用 `tools/label_tool.py` AI 初标 + 人工抽检） |
| 沿用既有数据集规范 | 保证可复跑 | `docs/DATASET_SPEC.md`（`instance_id`/`identity_id` 已定义） | 已就绪 |

现有真实数据不足：`datasets/real_esp32_m1` 为 12 张抓拍、6 张 AI 辅助初标、**0 张人工复核**（`docs/DATASET_SPEC.md:9-13`），只能做**管道冒烟**，不能出任何精度结论——实验报告必须显式声明。指标见 6.3（TwinDisc@1 / ReID@1 / Recall@3 / IDSW / FalseMergeRate / AmbiguousRate），另加 `embed_ms_per_crop` 与 `identity_ms_per_capture`（15 crop）两个工程指标（P50/P95）。

### 10.2 消融实验矩阵

| # | 变量 | 臂 | 目的 |
|---|---|---|---|
| A1 | 外观分项 | 无 / 有 | 证明外观是否真带来 TwinDisc 提升 |
| A2 | 文本权重 | 0.35（现状）/ 0.15 / 0.05 | 验证 2.3 的"文本单点击穿" |
| A3 | 空间项 | region 硬 0 / `sp` 保底 0.3 | 验证 2.4 的跨区域断档是否修复 |
| A4 | 模型 | MNV3-S / Lite0 / MobileViT-XXS / ORB | 选型依据 |
| A5 | 量化 × 裁剪 | FP32+INT8 / S1 margin+S2 pad-square | 3.5 节邻居一致率 ≥95%；3.4 节推荐依据 |
| A6 | twin guard | 开 / 关 | 证明它把 FalseMerge 压到 0 |
| A7 | kNN 预筛 × 状态机 | 1d/7d/30d 窗；状态机开/关 | Recall@3 与耗时曲线；`not_observed` 是否比"未见即消失"更准 |

每组至少跑 3 次看跨天稳定性，报均值±极差；**不做显著性检验**（样本量不足，避免伪科学）。

### 10.3 "不做什么"（明确暂缓条件）

| 项 | 暂缓理由 | 启动条件（可测量） |
|---|---|---|
| **Hungarian** | 低频抓拍、同帧竞争罕见；贪心 + 同帧互斥已够 | 竞争冲突率 C ≥20% 且一对一违规率 ≥3%（5.4） |
| **Kalman/轨迹滤波** | 15 s/帧，无连续轨迹 | 采集改为 ≥1 FPS 连续提交且需要"移动中"预测 |
| **度量学习** | 无真实双胞胎；无 hardest negative 只能学类级 | 同身份/不同件距离分布 AUC ≥0.85（3.3） |
| **NPU 部署** | 8L 软栈冻结、DFC 需 x86 Docker、收益 < 集成成本 | CPU 路径实测 `identity_ms` P95 >300 ms |
| **ANN 索引 / 视频多帧跟踪** | n≤5000 暴力更快且零依赖；当前是"抓拍 + 单帧理解" | 预筛后 n 稳定 >50,000；采集端能提供 ≥5 FPS 且时间同步 |

---

## 11. 最小侵入式改造清单（只写计划，不实施）

### 11.1 新增文件

| 文件 | 职责 | 关键约束 |
|---|---|---|
| `findy/refactor/appearance.py` | ONNX 引擎：加载/预处理/批量推理/L2 归一化/降级（模型缺失返回 None 不抛错）、`model_id` 必填 | **不得** import `findy.embedder/detector/pipeline`（保持 `tests/test_v8_architecture.py:371-385` 通过）；`onnxruntime` 惰性 import |
| `findy/refactor/similarity.py` | 纯函数：余弦、`a` 映射、numpy kNN、融合打分、twin guard | 无 IO 无 DB，便于单测与离线标定复用 |
| `findy/refactor/visibility.py` | 可见性状态机 + 衰减/恢复 | 纯函数 + store 调用层；状态可从事件重放 |
| `findy/refactor/positions.py` | `object_last_seen` 单调写入、`position_estimates` 预测 | 两 repository 方法物理隔离；预测方法不得触碰 observed 表 |
| `findy/schema.sql` 追加段 | 4.1 节 6 张表 + 索引 | 全 `IF NOT EXISTS`；不 ALTER 既有表 |
| `scripts/backfill_embeddings.py` | 从历史 crop（`crops_dir/v8_<capture>/dNN.jpg`，`observations.py:50`、`:67`）回填向量 | 幂等、断点续跑、限速 |
| `tools/eval_reid.py` | 复用 `tools/eval_dataset.py` 的加载/防泄漏（`:151`、`:390`），新增 ReID/Twin/IDSW 指标 | 输出 JSON+MD，禁止手写数字 |
| `tests/test_appearance_embedding.py` 等 4 个 | 引擎降级/dim 归一化/model_id 隔离；kNN 与暴力参考一致 + 性能护栏；"预测永不覆盖真实观察"；四态迁移表 | stub 引擎不依赖真 ONNX；AST 级 + 行为级 |

### 11.2 需要修改的文件（最小改动）

| 文件 | 改动点 | 锚点 | 风险 |
|---|---|---|---|
| `findy/config.py` | 新增 `AppearanceConfig`（enabled/mode/模型路径/dim/阈值）并挂到 `Config` | 在 `:220` `EmbedderConfig` 后新增；根 dataclass 在 `:349` 附近 | 低（只加字段，默认关） |
| `findy/db.py` | `PRAGMA user_version = 8` → 9 | `:145` | 中（需幂等测试） |
| `findy/refactor/observations.py` | `create_many` 里 crop 落盘后写向量；**try/except 包裹，异常绝不影响 observation 创建** | `:67` 之后 | 低 |
| `findy/refactor/identity.py` | `_score` 增加 embedding 分项（受 `mode` 控制）；`evaluate_observation` 加 kNN 召回与 twin guard；候选 evidence 写 `embedding_shadow` | `:115`、`:193`、`:221-232` | **中高**（身份核心，必须 shadow 默认） |
| `findy/refactor/store.py` | 新增 embedding/prototype/position/visibility 读写方法 | 追加；`_candidate_view` `:414` 附近 | 低 |
| `findy/refactor/memory.py` | `refresh_object` 顺带调 `positions.record_observed_position`（用已有 observations，无需新数据） | `:24-42` | 低 |
| `findy/refactor/pipeline.py` | 无强制改动；若加位置刷新，在 linked 分支后补一行 | `:132-133` | 低 |
| `findy/refactor/api.py` | `/objects/{uid}/last-seen` 扩展 `source/as_of/confidence`；新增只读 `/observations/{uid}/embedding` | `:629`、`:261` | 低 |
| `findy/refactor/runtime.py` | 装配 appearance 引擎单例（避免每帧重载模型） | `:15-32` | 低 |
| `config/findy.yaml` | 新增 `appearance:` 段（`enabled: false`、`mode: shadow`） | 参照 `:44-47` embedder 段风格 | 低 |
| `tests/test_v8_architecture.py` | **不改现有用例**；追加"refactor 不得 import torch/transformers/timm"用例 | 追加在 `:385` 后 | 低 |

### 11.3 明确不碰（红线）

- `findy/config.py:180-186` 的现有 v8 权重/阈值在 shadow 期不改；新模式走独立配置键，避免"改配置忘记回滚"。
- `observations` 表（`schema.sql:544-571`）零改动；`findy/embedder.py`/`detector.py`/`pipeline.py` 旧链路零改动，也不反向依赖。
- 不引入 torch/transformers/timm/faiss/scipy/sqlite-vec 作为必装依赖。
- 不执行 git 写操作、不安装依赖、不启动服务（本文件为纯设计）。

### 11.4 测试计划

| 层级 | 用例 | 断言 |
|---|---|---|
| 单测 | `similarity.cosine/knn` vs numpy 参考 | 1e-6 内一致 |
| 单测 | 融合打分边界 × twin guard | `region=0 & iou=0` 时新公式 ≥0.80（修掉 0.75 上限）；`twin_prone=True` 的 category 永不返回 auto_link |
| 单测 | 可见性状态机 | 遮挡不迁移到 `not_observed`；`valid=0` 不衰减 |
| 单测 | 位置单调 / 预测隔离 | 旧时间戳 upsert 被忽略；预测写入后 `object_last_seen` 字节级不变 |
| 集成 | **shadow 等价性** | `mode=off` 时 `evaluate_observation` 输出候选集合与改动前**逐字节一致**（固定 SQLite 夹具） |
| 集成 | schema 幂等 | `user_version=8` 老库连续两次 `init_schema` 无变更无异常 |
| 集成 | 降级 | 删 ONNX 后 observation 仍创建成功、打分回退 6 项、事件记 `appearance_degraded` |
| 性能护栏 | 合成 5000×576 | kNN P95 <30 ms（开发机）；Pi5 目标 <100 ms |
| 架构护栏 | AST | refactor 无 torch/transformers/timm/legacy import；positions 预测路径不写 observed 表 |
| E2E | replay 冒烟 | `demo_frames` 跑通 capture→observation→shadow kNN→候选，输出标 `SIMULATED`（遵守"回放必须标注"红线） |

---

## 12. 建议的 R4 阶段实施顺序

**原则：先补表 → 再算向量 → 再改召回 → 再标定 → 最后切换。** 每步可回滚，前一步验收未过不得进入下一步。

| 阶段 | 内容 | 产出 | 验收门槛 | 回滚 |
|---|---|---|---|---|
| **R4.0 补表** | 4.1 节 6 张表 + 索引；`user_version=9`；`AppearanceConfig`（默认关） | 迁移 PR + schema 幂等测试 | 老库升级幂等；现有测试零回归 | 不读新表即回到 v8 |
| **R4.1 算向量** | `appearance.py` + observations 挂钩 + `backfill_embeddings.py`；**只写表不参与决策** | 向量覆盖率报告（crop 仍在磁盘的历史观测能补多少） | 向量行数 ≈ 可回填 crop 数；无模型时不阻塞采集 | 关开关；行保留不影响读路径 |
| **R4.2 改召回** | `similarity.py` kNN + shadow 分写 `evidence_json.embedding_shadow`；UI 只读展示 | shadow 对照报告（新旧候选集合差异、耗时分布） | 候选差异率 <5% 或全部可解释；`identity_ms` P95 ≤120 ms | 删 shadow 读取，行为不变 |
| **R4.3 标定** | 真实数据采集（需用户）+ `eval_reid.py` + 网格扫参 + calibration report | `docs/benchmarks/identity_calibration_<date>.md` | FalseMerge ≤0.005 约束下 Recall@3 ≥0.95；报告可复跑 | 无（纯离线） |
| **R4.4 切换** | 配置 `mode=active` + 阈值取自标定报告；按 category 灰度 | 线上指标看板（IDSW/Ambiguous/候选数） | TwinDisc ≥0.90 或 100% 进待确认；IDSW ≤0.05 | 一键回 `mode=shadow` |
| **R4.5 可选** | NPU / 度量学习 / Hungarian —— **仅在 10.3 启动条件被测量数据满足时立项** | 立项评审 | 见 10.3 | — |

```mermaid
gantt
    title R4 顺序与依赖（相对顺序，非日期）
    dateFormat X
    axisFormat %s
    section 表与向量
    R4.0 补表与配置 :a1, 0, 2
    R4.1 算向量与回填 :a2, after a1, 3
    section 召回与标定
    R4.2 kNN 召回 shadow :a3, after a2, 3
    R4.3 采集与标定 :a4, after a3, 5
    section 切换与可选
    R4.4 灰度切换 :a5, after a4, 2
    R4.5 可选立项 :a6, after a5, 2
```

**唯一需要用户参与的环节**是 R4.3 的真实数据采集（摆位、双胞胎交替、遮挡脚本）⇒ 按 `AGENTS.md` 作息规则安排在 08:00–00:30，并提前用提问确认时间窗；其余步骤（补表、算向量、kNN、离线标定脚本）均可无人值守完成。

---

## 附录：NOT VERIFIED / AWAITING USER INPUT

**NOT VERIFIED**

1. Pi5 CPU 上各模型真实单张耗时（本文全为 `【估算】`，含 Pixel4 参考值外推）——需 `tools/measure_perf.py` 真机跑。
2. MobileNetV3-Small penultimate 特征在"桌面杂物同款双胞胎"上的余弦分布与可分性——需真实数据。
3. INT8 动态量化对余弦**排序**的影响；float16 存储对余弦的误差上界（<1e-3 为推断）。
4. Hailo-8L 片上内存具体数值与"MNV3-S HEF 是否无 CPU spill"；旧链路 `findy/pipeline.py` 在真实数据上的当前误挂率（已降级未跑）。
5. `observation_opportunities.valid` 运行时写入路径是否已含"VLM 成功"条件——只确认了 v6 回填逻辑（`findy/db.py:217-232`），运行时路径未逐行确认。

**AWAITING USER INPUT**

1. 2–3 天真实桌面抓拍序列（含双胞胎、遮挡、移动脚本）。
2. 人工确认的 `identity_id` 标注，或授权 AI 初标 + 人工抽检的比例。
3. 是否允许把 `architecture.legacy_api_enabled` 默认值改为 `False`（当前 `True`，`findy/config.py:197`，是"遮挡后新建 Object"残留风险的唯一来源）。
4. ONNX 权重是否允许本地生成（不联网下载）；若不允许，需用户提供 `mobilenetv3_small.onnx` 到 `models/`。
5. R4.3 采集时间窗（避开 00:30–08:00）。