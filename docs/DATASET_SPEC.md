# Findy 数据集规范与评估基础设施（DATASET_SPEC）

> 状态：**v0.1.0 已落地**（2026-11-16）。本文件是数据集的事实来源：规范、目录、划分、标注流程、
> 当前真实进度、评估方法与下一步。所有数字均来自仓库内可复跑脚本与真实 ESP32 抓拍，不臆造。

## 0. 先看结论（诚实版）

- **此前仓库没有数据集基础设施**：已核实 `datasets/` 不存在，没有规范物品数据集、没有标注文件、
  没有 train/val/test 划分、没有评估脚本。本轮从零建立。
- **真实数据现状**：`real_esp32_m1` 共 **12 张** 800×600 真实 ESP32-S3-EYE M1 抓拍（任务描述写 11 张，
  实测磁盘为 12 张，以实际磁盘为准）。其中 **6 张有 AI 辅助初标**（`annotator=ai_assisted`, `verified=false`，
  共 15 个实例），**6 张未标注**；**0 张经人工复核**。因此当前**没有人工 ground truth**。
- **评估现状**：无模型的数据统计、防泄漏检查、完整性检查已真实跑通并通过（`integrity=VERIFIED`）；
  检测指标因没有外部检测结果而明确为 **NOT_VERIFIED**，不编造数字。检测指标实现本身用构造数据做了
  确定数值测试（mAP@0.5=0.75 等，见第 9 节）。
- **DEMO_SIMULATED 与真实数据严格分离**：`data/demo_frames/*.jpg` 的 6 张 640×480 图是 COCO 公开书桌图 +
  像素变化合成，仅可做管道冒烟，**不进入本数据集 manifest，不作为真实评估证据**。

## 1. 目标与范围

- 为 Findy 物品检测 / 跨时段 re-ID 提供可重复、可审计的数据集：原始图不可变、标注可演进、划分防泄漏。
- 为评估提供不依赖模型的数据集统计与可选的检测指标入口（`--detections`）。
- 为人工修正 AI 初标提供本地标注工具（不依赖前端构建、不上传外部）。

不在本轮范围：真实模型精度结论、人工全量标注、更多会话/场景采集（见第 12 节风险与下一步）。

## 2. 目录与版本

```
datasets/
  README.md
  schema/manifest.schema.json
  schema/label.schema.json
  real_esp32_m1/                 # dataset v0.1.0, schema 1.0
    source_meta.json             # 人工维护：session_id/source/license_status/conditions
    labels/<image_id>.json       # 标注（6 个 AI 辅助初标）
    manifest.jsonl               # 脚本生成
    splits.json                  # 脚本生成
    cardinality.json             # 脚本生成
    eval/report.json|report.md   # 脚本生成
```

原始图像（本地、被 `.gitignore` 的 `/data/datasets/` 忽略，**不提交 git**）：

```
data/datasets/real_esp32_m1/raw/2026/10/29/*.jpg
```

数据集版本 `v0.1.0`；schema 版本 `1.0`。原始图像字节不可变（manifest 记录 sha256）；
标注每次保存 `label_version` 递增；清单由脚本重建，不允许手改。

## 3. 三个 ID：类别 / 实例 / 身份（必须区分）

| 概念 | 字段 | 含义 | 示例 | 约束 |
|---|---|---|---|---|
| 类别 | `class_zh` / `class_en` | 物品语义类别，来自 `config/objects.yaml` | `键盘` / `keyboard` | 必须在词表中且不是 `context_only` 类别 |
| 实例 | `instance_id` | 画面中的**某个物理实例**；同图内唯一 | `keyboard_track_02` | `^[a-z][a-z0-9]*(?:_[a-z0-9]+){1,7}$` |
| 身份 | `identity_id` | **跨时段同一实物**的稳定 ID；temporal re-ID 依据 | `identity_track_02` | 同上格式；允许跨图重复 |

- 实例用于“这张图里有几个该物体”；身份用于“不同时刻看到的还是不是同一个东西”。
- 当前 AI 初标中，`identity_track_XX` 来自 Findy 验收数据库的 track 关联（AI 关联，**未人工确认**）。
- 不要把 bbox 索引、裁剪图路径或文件名当实例/身份 ID。

## 4. 图像记录（manifest.jsonl）

每张原始图一行，schema 见 `datasets/schema/manifest.schema.json`。字段：

| 字段 | 说明 |
|---|---|
| `image_id` | 稳定 ID，默认文件名 stem；标注文件名 `<image_id>.json` |
| `rel_path` | 相对原始图像根目录的路径（只允许相对路径） |
| `sha256` / `bytes` / `width` / `height` | 原始字节哈希、大小、尺寸 |
| `captured_at` / `captured_at_source` | 采集时间（UTC ISO8601）与来源（filename/file_mtime） |
| `source` | `esp32` / `replay` / `upload` / `unknown` |
| `session_id` | 采集 session（一次上电/一段连续抓拍）；burst 只在 session 内聚合 |
| `license_status` | `local_only`（当前全部）或 `user_approved` |
| `conditions` | `lighting` / `occlusion` / `distance`，允许 `unknown`（当前全部 unknown，未臆造） |
| `burst_id` | 同一 session 内相邻抓拍间隔 ≤90s 的连续帧组；split 最小不可拆分单元 |
| `split` | `train` / `val` / `test` |
| `labeled` / `label_file` / `label_sha256` | 是否有标注、标注相对路径与标注文件哈希 |
| `label_version` / `annotator` / `verified` | 标注版本、标注者、是否人工复核 |
| `instance_count` / `class_counts` | 标注实例数 / 每类实例数 |

## 5. 标注记录（labels/<image_id>.json）

schema 见 `datasets/schema/label.schema.json`。除 `image_id` 与 `image_sha256` 外还包含
`width`/`height`/`captured_at`/`label_version`/`annotator`/`verified`/`conditions`/`instances`/`notes`。
每个实例包含 `class_zh`/`class_en`/`instance_id`/`identity_id`/`bbox_px`（`[x1,y1,x2,y2]` 像素，严格
`0<=x1<x2<=width`、`0<=y1<y2<=height`）/`occlusion`/`truncated`/`score`/`source`。

- 标注必须引用存在的图像，且 `image_sha256` 与磁盘一致；图像改了就说明标注过期，校验会失败。
- 标注只允许相对 dataset 的路径，禁止绝对路径（含 Windows 盘符/UNC）与图像内容字段；校验失败退出非 0。
- `verified=false` 只能当 AI 辅助初标，**不能**当人工确认 ground truth。

## 6. 隐私与数据治理（红线）

1. 原始图像、用户桌面画面、私人图片一律**不提交 git、不上传外部服务**；当前 12 张全部 `local_only`。
2. 仓库只提交文本清单/标注/划分/评估报告；原始图像留在 `data/datasets/`（已 gitignore）。
3. manifest/标注禁止绝对路径与图像内容；`--check` 与构建过程都会拒绝。
4. 本地标注工具只读本地文件，默认 `127.0.0.1:8777`，无外联。
5. 报告/文档中的 `demo_frames` 必须标 `DEMO_SIMULATED`，不得与真实数据混算。

## 7. 划分策略

### 7.1 标准划分（检测/分类）

- 同一 `session_id` 内按采集时间排序，相邻间隔 ≤ **90s** 的连续抓拍聚为一个 **burst**。
- 以 burst 为稳定哈希单位：`sha256("findy-dataset-v1|"+burst_id)` 对 100 取模，`<70` train、`<85` val、其余 test。
- 小样本兜底：burst 数 ≥3 且某 split 为空时，按 burst_id 排序确定性补齐（只影响小样本，仍保证同 burst 不跨 split）。
- **硬约束**：同一 burst 的所有图像必须在同一 split（相邻帧不跨 split）；评估工具会报错/告警。
- 同一 identity 跨 split 属于物体级泄漏，评估报告里作为提示统计；跨时段 re-ID 请使用 temporal 划分。

当前真实数据：7 个 burst → train 7 图 / val 3 图 / test 2 图（val/test 各只有 1 张有 AI 初标，样本极小）。

### 7.2 temporal re-ID 划分（gallery / query）

- 对每个 `identity_id`，按 `captured_at` 排序；前 `ceil(n/2)` 次观测进 `gallery`，其余进 `query`。
- `n<2` 的身份标记 `INSUFFICIENT_OBSERVATIONS`，不强行编造 gallery/query。
- 泄漏判定按身份：同一身份的 gallery/query 不得重叠，且 gallery 时间必须早于 query；
  同一张图可以是 A 身份 gallery、B 身份 query（全局角色交集是正常现象，不算泄漏）。

当前真实数据：2 个身份有多次观测。`identity_track_01`（手机）gallery=04:25 图 → query=05:08 图；
`identity_track_02`（键盘）gallery=04:25、05:08 图 → query=17:20 图。gallery 2 张 / query 2 张。

## 8. 当前真实数据集进度（v0.1.0）

真实抓拍来源：`data/acceptance_workbench/real_20261029_122456/images/2026/10/29/*.jpg`（同一桌面不同时刻）。
`tools/build_dataset.py` 已把 **12 张**逐字节复制到 `data/datasets/real_esp32_m1/raw/2026/10/29/`，
复制后 sha256 与源文件一致；原始目录不进 git。AI 初标来自该验收数据库中的 OWLv2 检测结果
（capture_id 1,2,3,7,8,10），逐实例保留模型分数、`verified=false`。

| # | image_id | 采集时间 UTC | split | 标注 | 实例 | 类别 |
|---|---|---|---|---:|---:|---|
| 1 | `20261029T042541Z_e5a16551` | 04:25:41 | train | ai_assisted | 3 | 手机 / 键盘 / 鼠标 |
| 2 | `20261029T050838Z_52d46b68` | 05:08:38 | train | ai_assisted | 3 | 充电器 / 手机 / 键盘 |
| 3 | `20261029T052320Z_c5796f32` | 05:23:20 | val | ai_assisted | 1 | 键盘 |
| 4 | `20261029T052427Z_ca934bd4` | 05:24:27 | val | 未标注 | 0 | — |
| 5 | `20261029T052442Z_40427e9e` | 05:24:42 | val | 未标注 | 0 | — |
| 6 | `20261029T054721Z_e71d9acc` | 05:47:21 | train | 未标注 | 0 | — |
| 7 | `20261029T054735Z_3a54f51b` | 05:47:35 | train | 未标注 | 0 | — |
| 8 | `20261029T054746Z_d50f2c32` | 05:47:46 | train | 未标注 | 0 | — |
| 9 | `20261029T055352Z_9018d44b` | 05:53:52 | train | ai_assisted | 2 | 键盘 ×2 |
| 10 | `20261029T055954Z_39c1ba5c` | 05:59:54 | test | ai_assisted | 3 | 笔记本电脑 / 键盘 ×2 |
| 11 | `20261029T060034Z_2b023c7f` | 06:00:34 | test | 未标注 | 0 | — |
| 12 | `20261029T172030Z_93f8fe2f` | 17:20:30 | train | ai_assisted | 3 | 笔记本电脑 / 键盘 / 鼠标 |

汇总（`cardinality.json` 实测）：

- 图像 12 = 已标注 6 + 未标注 6（标注覆盖率 50%）；实例 15；`verified` 图像 **0**、未验证实例 15。
- 类别：键盘 8、手机 2、鼠标 2、笔记本电脑 2、充电器 1；出现图像数：键盘 6、其余各 2/2/2/1。
- 条件：lighting/occlusion/distance 全部 `unknown` 12/12（未记录现场条件，不伪造）。
- 来源 esp32 12；`license_status=local_only` 12；session `esp32m1_20261029_122456` 1 个。
- burst 7（多图 burst 3 个，单 burst 最多 3 张）；split：train 7 图/4 标注/11 实例，val 3/1/1，test 2/1/3。
- identity 12 个，其中 2 个有多次观测；temporal gallery 2 / query 2。
- 结论：这是一份**真实但很小、只有 AI 初标**的数据集；可以支撑管道与评估基础设施验证，
  **不能**支撑“模型在真实场景的精度”结论。

## 9. 评估方法（tools/eval_dataset.py）

### 9.1 无模型统计与检查

- 数据集统计：图像/标注/实例/类别/条件覆盖/split/burst/identity/标注者/版本。
- 防泄漏：标准划分检查同一 burst 是否跨 split（硬约束）；统计同一 identity 跨 split（提示性）；
  temporal 检查按身份的 gallery/query 重叠与时间顺序。
- 可评估性：标注覆盖、每类实例、verified 数量、条件覆盖、temporal 是否足够。
- 完整性 `--check`：重新扫描本地原始图、重算 sha256/尺寸/标注哈希，与已提交 manifest/splits/cardinality 对比；
  一致=`VERIFIED`、漂移=`DRIFT`（退出码 1）、原始图不在本地=`NOT_VERIFIED`（明确说明原因）。
- **没有标注/没有检测结果时明确 `NOT_VERIFIED`，不输出编造指标。**

### 9.2 外部检测指标（`--detections`）

输入：每个图像一个检测数组，字段 `class`（或 `class_zh`）、`score`、`bbox_px`；支持标准 JSON
（数组 / `{images:[...]}`）与 JSONL。只评估**有标注**的图像；未标注图上的检测被排除并计数；
标注中不存在的类别的检测被忽略并计数；越界检测框裁剪到图像边界，无效框丢弃并计数。

- 匹配：同类、同图、按 score 降序贪心一对一匹配；IoU ≥ 0.5 记为 TP。
- 逐类 AP@0.5：all-point 插值，只在实际达到的 recall 区间积分（漏检不会被“外推”粉饰）；
  `mAP@0.5` = 有 GT 的类的 AP 平均。
- micro P/R：`score>=0.5` 的检测计算 TP/FP/FN。
- 小目标：GT bbox 面积 / 图像面积 < 1% 记为小目标，统计 `score>=0.5 && IoU>=0.5` 的 Recall。

检测指标测试用构造数据验证出**确定数值**：测试中 2 图 4 个 GT 的固定场景得到
`mAP@0.5=0.75`、`micro P/R=1.0/0.75`、小目标 Recall=1.0（见 `tests/test_dataset_eval.py`）。
真实数据集当前没有外部检测结果，因此 `detection=NOT_VERIFIED`。

## 10. 本地标注工具（tools/label_tool.py）

```powershell
.\.venv314\Scripts\python.exe tools\label_tool.py
# 浏览器打开 http://127.0.0.1:8777
```

- 只读本地原始图像（`/api/raw/<image_id>`），不访问外网、不上传。
- 左侧列出 manifest 中图像（已标注/待标注）；画布拖拽画框；右侧选择类别（读 `config/objects.yaml`）、
  填 `instance_id`/`identity_id`、遮挡/光照/距离，可选 `verified`，保存/上一张/下一张。
- 保存写入 `datasets/real_esp32_m1/labels/<image_id>.json`，已有标注回显；每次保存版本递增。
- **自定义类别**：词表没有的类别可在“自定义类别”输入，`custom_class=true`；只用于人工 GT/实例关联，
  不参与自动检测词表与模型指标，除非后续加入 `config/objects.yaml`。
- **实例复用**：右侧“从已有实例选择”列出所有已标注 `instance_id`，选择后自动填类别/实例/身份，
  跨帧无需重复输入；同一物理对象应复用同一 `instance_id`。
- 服务端复用与清单相同的严格校验：类别、bbox 越界、ID 格式、sha 一致性等；非法请求返回 400。
- 测试用 TestClient 覆盖：列表/读取/保存往返、版本递增、非法 bbox 拒绝、未知类别拒绝。

## 11. 真实运行证据

环境：`.venv314\Scripts\python.exe`（Python 3.14.3，Pillow/numpy/fastapi/pytest 齐全）。

```text
$ .\.venv314\Scripts\python.exe tools\dataset_manifest.py
[dataset] real_esp32_m1: images=12 labeled=6 unlabeled=6 instances=15 bursts=7
[dataset] splits: train=7, val=3, test=2; temporal_reid=OK
[dataset] 已写入 datasets/real_esp32_m1/manifest.jsonl
[dataset] 已写入 datasets/real_esp32_m1/splits.json
[dataset] 已写入 datasets/real_esp32_m1/cardinality.json

$ .\.venv314\Scripts\python.exe tools\dataset_manifest.py --check
[dataset] real_esp32_m1: images=12 labeled=6 unlabeled=6 instances=15 bursts=7
[dataset] splits: train=7, val=3, test=2; temporal_reid=OK
[check] OK: manifest/splits/cardinality 与磁盘一致（datasets/real_esp32_m1）

$ .\.venv314\Scripts\python.exe tools\eval_dataset.py --check
[eval] images=12 labeled=6 instances=15 integrity=VERIFIED detection=NOT_VERIFIED
[eval] 报告: datasets/real_esp32_m1/eval/report.json / datasets/real_esp32_m1/eval/report.md
```

`eval/report.md` 实测摘要：完整性 VERIFIED；标准划分 burst 跨 split 0；temporal 同身份重叠 0/未来泄漏 0；
检测 NOT_VERIFIED（无检测结果）；已人工验证 0/6；条件非 unknown 0/12。

```text
$ .\.venv314\Scripts\python.exe -m pytest tests/test_dataset_manifest.py tests/test_dataset_eval.py -q
...........................                                              [100%]
27 passed, 124 warnings in ~2s
```

标注工具真实启动验证（临时进程，已停止）：`GET /` 200、`GET /api/images` 200（total=12 labeled=6 pending=6）、
`GET /api/label/20261029T042541Z_e5a16551` 200（3 实例、verified=false、annotator=ai_assisted）、
`GET /api/raw/...` 200（image/jpeg，42980 bytes）。

## 12. 未完成项 / 风险 / 下一步

**未完成 / 风险**

1. **0 张人工 verified 标注**：15 个实例全部来自 OWLv2 检测（ai_assisted），只能当初标；
   当前不能宣称任何“真实精度”。
2. 数据集极小且单一场景：12 张、同一桌面、单一 session、白天为主；val/test 各只有 1 张有初标，
   检测指标即使补上检测结果也不具备统计意义。
3. 条件字段全部 unknown（没有现场光照/遮挡/距离记录）；无法做条件分层评估。
4. 真实数据尚未接入外部检测结果，`detection=NOT_VERIFIED`；指标实现目前只有合成测试验证。
5. 12 张 vs 任务描述 11 张的差异已记录；以磁盘为准。
6. 同一 session 的 identity 跨标准 split 目前为 0，但样本极小，不能据此认为泄漏风险已消除。

**下一步（按优先级）**

1. 用标注工具人工复核 6 张 AI 初标：修正框/类别/实例/身份，勾选 verified，保存后重跑 manifest + eval。
2. 补标剩余 6 张；逐步覆盖 val/test，保证每个 split 有可用人工 GT。
3. 增加新 session（不同时间/光照/遮挡/距离），让 burst 和条件字段有真实分布。
4. 把真实检测器输出按 `--detections` 格式导出，跑一次真实检测指标（明确报告样本量）。
5. 补跨时段 re-ID 指标（mAP/CMC）与更多 identity 观测；当前只有 2 个多观测身份。
6. 把 `pytest tests/test_dataset_*.py` 和 `dataset_manifest.py --check` 接入 CI，防止清单/标注漂移。
