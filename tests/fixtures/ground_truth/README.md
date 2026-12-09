# Findy 真实复杂桌面 Ground Truth 数据集（目录骨架）

> 状态：**BLOCKED / AWAITING USER DATA**
> 当前数据集为空：**0 张照片、0 段视频、0 个事件标注**；`manifest.csv` 只有表头。
> 正式规范见 [`docs/testing/ground_truth_dataset_protocol.md`](../../../docs/testing/ground_truth_dataset_protocol.md)；
> 标注结构见 [`protocol/annotation_schema.json`](protocol/annotation_schema.json)；
> 事件定义见 [`protocol/event_types.md`](protocol/event_types.md)。

本目录是“真实复杂桌面 + 连续视频 + 事件级 Ground Truth”的**骨架与规范**，不是数据集。
在用户提供真实素材并完成标注/仲裁前，不得用生成图、公开图、`data/demo_frames/` 或手填事件来填充它。

## 目录用途

| 路径 | 用途 | 是否入 Git |
|---|---|---|
| `manifest.csv` | 素材清单；每行一个素材/标注文件 | 是（仅文本） |
| `images/<session_id>/` | 基线照片、复杂度照片 | **否**（真实素材禁止入 Git） |
| `videos/<session_id>/` | 连续视频（3–5 分钟/段） | **否**（真实素材禁止入 Git） |
| `annotations/<session_id>.json` | session 级事件/帧标注（纯文本） | 是 |
| `protocol/annotation_schema.json` | 标注 JSON Schema（draft-07） | 是 |
| `protocol/event_types.md` | 8 类事件的中英文定义与易混淆说明 | 是 |
| `README.md` | 本文件 | 是 |

- `images/`、`videos/`、`annotations/`、`protocol/` 四个目录已建好；**当前全部为空**（`protocol/` 只有规范文件，`annotations/` 没有任何 JSON）。
- “空表 = 尚未采集”：`manifest.csv` 只有表头是**预期状态**，不是损坏。不要为了“看起来有数据”而加占位行或假路径。

## 当前状态（为什么是 BLOCKED）

| 项 | 现状 |
|---|---|
| 真实照片 | 0 张 |
| 连续视频 | 0 段 |
| 事件标注 | 0 条 |
| 标注者 | 无（未开始双标/仲裁） |
| 评估脚本 | `tools/eval_ground_truth.py` **计划中，尚未实现** |
| 指标状态 | 全部 `NOT_VERIFIED` |

阻塞原因：用户**尚未提供**真实复杂桌面照片与连续视频。静态照片只能测复杂度/检测/遮挡可见性，
**不能替代连续视频的动态事件验证**（Change Recall/Precision、Duplicate Event Rate、Event Latency、
Occlusion Recovery Accuracy 都必须有连续视频）。需要用户提供的具体清单见规范第 11 节。

## 如何放入素材（用户提供后按此执行）

1. **先取得授权**：确认允许拍摄本人桌面与手部，确认画面中不出现人脸、证件、屏幕内容、快递面单等。
2. **采集**：严格按规范第 2 节（机位、光照、相机参数、3–5 分钟时长、12 步脚本化操作序列）。
   每段视频前先拍 `wide` 基线；同一条件重拍用新的 `tNN`，不要拼接。
3. **存放（隐私优先）**：素材放到 `data/datasets/ground_truth/`（该路径已被 `.gitignore` 的 `/data/` 覆盖）。
   本目录的 `images/`、`videos/` 只是空占位；**当前 `.gitignore` 未覆盖它们**，在更新 `.gitignore` 并确认前，
   禁止把任何真实素材放入 `tests/fixtures/ground_truth/images/` 或 `videos/`。
4. **登记清单**：在 `manifest.csv` 追加行，`file_path` 用仓库相对路径，允许前缀：
   `data/datasets/ground_truth/`（推荐）或 `tests/fixtures/ground_truth/`（仅当已加入 `.gitignore`）。
5. **写标注**：按 `protocol/annotation_schema.json` 写 `annotations/<session_id>.json`；
   照片 session 只填 `frames[]` 且 `events[]` 为空；视频 session 必须有 `events[]`。
6. **质量门控**：前 2 个 session 双人 100% 标注，之后每 session ≥30% 双标；第三人仲裁；
   一致性/错误率门槛见规范第 7 节。未双标/未仲裁不得标 `verified`。
7. **检查**：跑 schema/引用校验（计划中 `tools/eval_ground_truth.py --check`），确认 `git status` 中没有图像/视频。

## 命名速查

- `session_id`：`gt_<scene>_<lighting>_<camera>_<yyyymmdd>_t<NN>`
  例：`gt_desk_dense_night_lamp_imx219_20261201_t01`
- `scene`：`desk_dense` / `desk_cables` / `desk_drawer` / `desk_zone`
- `lighting`：`day` / `night_lamp` / `backlit` / `mixed`
- `camera`：`imx219` / `usb`
- `object_id`：`^[a-z][a-z0-9]*(?:_[a-z0-9]+){1,7}$`，例如 `keys_desk_01`（仅 session 内唯一）

## manifest.csv 字段

表头固定为：

```text
session_id,asset_type,file_path,camera,scene,resolution,fps,duration_s,lighting,captured_at,annotator,annotation_file,status,notes
```

- `asset_type`：`video` / `photo` / `annotation`；`status`：`pending` / `captured` / `annotated` / `verified` / `rejected` / `blocked`。
- 照片的 `duration_s` 填 `0`；无法确认的字段填 `unknown`，不得猜。

## 如何跑评估（计划中）

`tools/eval_ground_truth.py` **尚未实现**，以下命令是目标形态，现在执行会失败：

```powershell
# 计划中：校验清单 + 标注 schema + 引用完整性
.\.venv314\Scripts\python.exe tools\eval_ground_truth.py --check --dataset-root tests\fixtures\ground_truth

# 计划中：离线回放 + 六项指标 + 失败样本分桶
.\.venv314\Scripts\python.exe tools\eval_ground_truth.py --dataset-root tests\fixtures\ground_truth --out datasets\ground_truth\eval
```

评估脚本将复用 `tools/eval_dataset.py` 的 `iou_px` 与贪心一对一匹配思想，并按规范第 8 节实现：
Change Recall、Change Precision、Duplicate Event Rate、Event Latency、Identity Association Accuracy、
Occlusion Recovery Accuracy；参数（`T_match`、`tau_iou`、`T_recover`、`T_nochange`、`C_min`）必须随报告记录。

当前没有数据，指标状态只能是 `NOT_VERIFIED`；不得用构造数据或 demo 帧冒充实测结果。

## 与现有数据集/工具的关系

- `datasets/real_esp32_m1/`：12 张静态抓拍 + AI 初标（0 张人工 `verified`），继续服务单图检测/re-ID，
  **不并入**本数据集、不混算指标。
- `tools/eval_dataset.py` / `tools/dataset_manifest.py`：面向 `manifest.jsonl` 静态图，不处理视频与事件延迟；
  本目录的 `manifest.csv` 是独立 schema，不能直接喂给它们。
- `tools/label_tool.py`：单图 bbox 标注器，不覆盖事件时间轴；本数据集暂不复用。

## 红线

1. 原始照片/视频**不得入 Git、不得上传**；只提交文本清单/标注/规范。
2. 不生成合成图片、不伪造标注、不手填事件；AI 初标必须标 `ai_assisted` 且不能当人工 GT。
3. 删除素材或标注需用户书面批准，并同步更新 `manifest.csv`。
4. 任何报告不得包含真实画面截图；失败分析只在本地看帧。