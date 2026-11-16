# Findy 数据集评估报告

- 数据集: `real_esp32_m1`
- 生成时间（UTC）: 2026-11-16T01:48:42Z
- 数据完整性: **VERIFIED**（manifest/splits/cardinality 与磁盘原始图像及标注一致）
- 检测指标: **NOT_VERIFIED**
  - 原因: 未提供 --detections；仅完成无模型数据统计与泄漏检查

## 1. 数据集统计（无模型可验证）

- 图像: 12 张（已标注 6，未标注 6，标注覆盖率 50.0%）
- 实例: 15 个，覆盖 5 类
- burst: 7 个；identity: 12 个（其中多次观测 2 个）

| split | 图像 | 已标注 | 实例 |
|---|---:|---:|---:|
| train | 7 | 4 | 11 |
| val | 3 | 1 | 1 |
| test | 2 | 1 | 3 |

| 类别 | 实例数 | 图像数 |
|---|---:|---:|
| 充电器 | 1 | 1 |
| 手机 | 2 | 2 |
| 笔记本电脑 | 2 | 2 |
| 键盘 | 8 | 6 |
| 鼠标 | 2 | 2 |

### 条件覆盖

| 维度 | 已记录（非 unknown） | 分布 |
|---|---:|---|
| lighting | 0/12 | {'unknown': 12} |
| occlusion | 0/12 | {'unknown': 12} |
| distance | 0/12 | {'unknown': 12} |

## 2. 防泄漏检查

- 标准划分（burst 分组）: **OK**；跨 split 的 burst 数: 0
- 同一 identity 跨 split 数量（提示性）: 0
- temporal re-ID 划分: **OK**；同一身份 gallery/query 重叠 0，未来泄漏 0；全局角色交集（信息性，不计泄漏）1

## 3. 可评估性

- 检测: **NOT_VERIFIED** — 未提供 --detections 外部检测结果；未计算检测指标
- 已人工验证图像: 0/6（verified=false 的初标不能当人工 ground truth）
- 跨时段 re-ID: OK（gallery 2 张 / query 2 张）

## 4. 检测指标

**NOT VERIFIED** — 未提供 --detections；仅完成无模型数据统计与泄漏检查。本报告不编造任何指标数字。
