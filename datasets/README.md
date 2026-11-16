# Findy 数据集（datasets/）

本目录是 Findy 的**版本化物品数据集与评估基础设施**。仓库只提交文本（清单/标注/划分/评估脚本/文档）；
原始图像按隐私要求只保存在本地 `data/datasets/`（被 `.gitignore` 的 `/data/datasets/` 忽略），**永不提交 git**。

> 当前只包含一个真实数据集 `real_esp32_m1`（ESP32-S3-EYE M1 真机抓拍）。
> 截止 2026-11-16：12 张真实图像，6 张有 **AI 辅助初标**（`verified=false`），6 张未标注，
> **0 张人工确认**。详细进度、规范与评估证据见 [`docs/DATASET_SPEC.md`](../docs/DATASET_SPEC.md)。

## 目录结构

```
datasets/
  README.md                       # 本文件
  schema/
    manifest.schema.json          # manifest.jsonl 单条记录 schema
    label.schema.json             # labels/<image_id>.json schema
  real_esp32_m1/                  # 数据集 v0.1.0
    cardinality.json              # 脚本生成：图像/类别/实例/条件/划分计数
    manifest.jsonl                # 脚本生成：每张图一行（sha256/尺寸/时间/条件/标注摘要）
    splits.json                   # 脚本生成：standard + temporal_reid 划分
    source_meta.json              # 人工维护：session/来源/授权/现场条件默认值
    labels/<image_id>.json        # 标注（当前 6 个 AI 辅助初标）
    eval/report.json|report.md    # 脚本生成：评估报告（当前 detection=NOT_VERIFIED）
```

原始图像位置（本地、不进 git）：`data/datasets/real_esp32_m1/raw/2026/10/29/*.jpg`。

## 数据集版本与不可变性

- 数据集版本：`v0.1.0`（`source_meta.json` 的 `dataset_version`）；schema 版本：`1.0`。
- 原始图像**不可变**：manifest 里记录每张图的 `sha256`；`--check` 会重算并与已提交清单对比。
  重新复制/替换原始图会触发漂移，必须人工确认后重建清单。
- 标注**版本递增**：每次通过标注工具保存，`label_version += 1`；`verified` 只有在人工复核后才能为 `true`。
- AI 辅助初标必须 `annotator="ai_assisted"`、`verified=false`，并在 `notes` 写明“待人工复核”。

## 常用命令

```powershell
# 原始图像落地 + 从验收数据库导出少量 AI 辅助初标（原始图像留在 data/datasets/，不进 git）
.\.venv314\Scripts\python.exe tools\build_dataset.py

# 生成 manifest.jsonl / splits.json / cardinality.json
.\.venv314\Scripts\python.exe tools\dataset_manifest.py

# 校验磁盘原始图/标注/清单是否漂移（0=一致，1=漂移，2=错误）
.\.venv314\Scripts\python.exe tools\dataset_manifest.py --check

# 无模型统计 + 防泄漏检查 + 完整性检查（输出 datasets/real_esp32_m1/eval/）
.\.venv314\Scripts\python.exe tools\eval_dataset.py --check

# 本地标注工具（浏览器打开 http://127.0.0.1:8777），只读本地图像，不上传外部
.\.venv314\Scripts\python.exe tools\label_tool.py

# 测试
.\.venv314\Scripts\python.exe -m pytest tests/test_dataset_manifest.py tests/test_dataset_eval.py -q
```

## 如何新增数据

1. 把原始图像放进 `data/datasets/<dataset_id>/raw/`（保持原始字节；命名含采集时间最佳）。
2. 在 `datasets/<dataset_id>/source_meta.json` 写 `defaults`（source/session_id/license_status/conditions）
   与可选的按图覆盖；禁止绝对路径。
3. 用 `label_tool.py` 标注，或用 `build_dataset.py` 导出 AI 辅助初标（必须 verified=false）。
4. 跑 `tools/dataset_manifest.py` 生成清单；再跑 `--check` 确认。
5. 提交前检查：`git status` 不含 `data/datasets/`、不提交任何原始图像/IP/私人信息。

## 隐私红线

- 原始图像、用户桌面画面、私人图片**一律不提交 git、不上传外部服务**；当前全部 `license_status=local_only`。
- 仓库内只提交文本清单/标注/划分/评估报告；标注文件只允许相对 dataset 的路径，禁止绝对路径与图像内容。
- 评估/标注工具只读本地文件，不访问外网。
- `data/demo_frames/` 的 6 张图是 **DEMO_SIMULATED**（COCO 公开书桌图 + 像素变化合成），
  只用于管道冒烟，不是真实评估证据，也不进入本数据集 manifest。
