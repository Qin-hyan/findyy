# 抓拍质量门控（阶段 2 · 问题 A 第一步）实现与真实数据验证

- 日期：2026-11-16（Asia/Shanghai，非高峰窗口）
- 代码：`findy/imaging.py`（评估）、`findy/pipeline.py`（门控与记录）、`findy/api.py`（展示）、`tools/image_quality_report.py`（批量报告）
- 数据：12 张真实 ESP32-S3-EYE 抓拍（`data/acceptance_workbench/real_20261029_122456/images/2026/10/29/`）
- 测试：`pytest tests` → **152 passed**（含新增 `tests/test_quality.py` 7 项）
- 关联证据：`docs/audit/firmware_baseline.md` §3（同批图像：3 张 Laplacian≈43、2 张过曝 5.67%/7.45%）

## 1. 实现内容

| 能力 | 实现 |
|---|---|
| 质量评估 | `assess_image_quality(image)`：亮度均值、过曝像素占比（Y≥250）、欠曝占比（Y≤5）、4 邻域 Laplacian 方差、饱和度、分辨率 |
| 质量 flags | `overexposed` / `underexposed` / `too_dark` / `too_bright` / `blurry` / `low_resolution` / `covered_or_black_frame` |
| 门控策略 | **只跳过明确不可用的帧**（疑似完全遮挡/黑帧 = 低清晰度 + 低亮度，或分辨率不足）；过曝/模糊/偏暗**只提示**，仍执行检测，避免误杀 |
| 记录与展示 | `captures.quality_json` 持久化；`POST /api/capture`、`GET /api/captures/{id}` 返回 `quality`；`warnings` 给用户可读提示；跳过的帧 `status=low_quality` 且 `detect_ms=0` |
| 批量报告 | `python tools/image_quality_report.py --dir <目录> [--json-out ...]` 输出逐张表格与统计 |

阈值默认值（可在 `config/findy.yaml` 的 `quality:` 覆盖）：Laplacian<100 记模糊；过曝>5%；欠曝>30%；亮度<40/＞220 记异常；分辨率短边<240 记不可用；Laplacian<60 且亮度<80 记「疑似完全遮挡/黑帧」并跳过推理。

## 2. 真实 12 张抓拍验证（实测）

```powershell
.\.venv314\Scripts\python.exe tools\image_quality_report.py --dir data\acceptance_workbench\real_20261029_122456\images
```

| 汇总项 | 实测 |
|---|---|
| 总帧数 | 12 |
| 判定可用 | 9 |
| 判定不可用（跳过推理） | **3** |
| 过曝 | **2** |
| 模糊 | 3 |
| 疑似完全遮挡/黑帧 | **3** |

这 3 张不可用帧正是 `firmware_baseline.md §3.5` 中 DB 检测数为 0 的 `054721/054735/054746`，说明门控判定与既有检测结果一致，不是凭空阈值。若未来真机采集到同类黑帧，将**跳过约 5 秒的 OWLv2 推理**并如实标记 `low_quality`，不再把"没检测到"当成"没有物品"。

## 3. 行为语义（诚实口径）

- 跳过检测 ≠ 画面没有物品：capture 状态为 `low_quality`，`quality` 写明原因，`warnings` 明确提示。
- 过曝/模糊但未不可用的帧：照常检测，`quality.flags` 与 warnings 提示风险；检测结果仍可进入身份关联（例如历史过曝帧 #3 仍检出 1 个目标）。
- 质量指标是**采集质量**，不是检测精度，也不是身份关联结果。
- 质量通过不代表识别正确；质量不可用也不代表物品消失（阶段 2 的"遮挡推断"仍需事件日志支持）。

## 4. 未完成 / 下一步

1. **自动重拍**：当前只跳过；需要设备/服务端联动重试（固件侧或采集服务多次抓拍取最佳），并避免对移动物品误重拍。
2. **ROI 裁剪/分块/多尺度检测**：尚未实现；本门控是前置步骤，不解决小目标漏检。
3. **超分辨率对照实验**：未做（必须比较原图/ROI/增强 + 耗时，禁止无证据宣称有效）。
4. **按场景校准阈值**：当前阈值来自 2026-10-29 单一批次；夜间/强光需要新 session 数据后校准。
5. **网页展示**：`/observe` 等页面尚未展示 quality 与低质量提示（API 已提供）。
6. **真实设备端到端**：质量门控只在本地服务端；真机本轮未上电，NOT VERIFIED。

## 5. 复现与测试

```powershell
cd D:\Findyy
.\.venv314\Scripts\python.exe -m pytest tests -q          # 152 passed
.\.venv314\Scripts\python.exe tools\image_quality_report.py --dir data\acceptance_workbench\real_20261029_122456\images
```
