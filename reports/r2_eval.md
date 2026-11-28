# R2 离线回放评测报告

- 数据集：`D:\Findyy\tests\fixtures\ground_truth`
- 帧率假设：5.0 fps · 片段数：10 · 总帧数：3221
- 生成时间：2026-11-28T19:24:44+0800

## 场景级（强证据）

| 指标 | 值 |
|---|---|
| 正例场景数（S1–S8） | 8 |
| 命中 | 8 |
| 漏检 | 0 |
| **场景召回** | **1.0** |
| 反例场景数（S9/S10） | 2 |
| **误报场景数** | **2** |

## 事件级（弱证据：仅 S1 有 GT 时间）

- 带时间戳的 GT 事件：1，匹配：1
- 时延中位：-0.45 s，最大：-0.45 s

## 逐片段

| 场景 | 名称 | 期望 | 帧数 | 检出事件 | 变化帧占比 | 处理耗时(s) |
|---|---|---|---|---|---|---|
| s1 | 物品移动 | positive | 2637 | 187 | 0.6731 | 108.1 |
| s10 | 光照变化（反例） | negative | 85 | 8 | 0.8471 | 3.4 |
| s2 | 物品拿起 | positive | 90 | 5 | 0.5 | 3.7 |
| s3 | 物品进入 | positive | 72 | 3 | 0.4861 | 2.9 |
| s4 | 物品离开 | positive | 60 | 2 | 0.3667 | 2.4 |
| s5 | 物品遮挡 | positive | 44 | 3 | 0.7955 | 1.7 |
| s6 | 物品重新出现 | positive | 46 | 4 | 0.8261 | 1.9 |
| s7 | 密集抽离 | positive | 70 | 6 | 0.7714 | 2.9 |
| s8 | 相似互换 | positive | 46 | 4 | 0.7826 | 1.8 |
| s9 | 无关运动（反例） | negative | 71 | 7 | 0.9577 | 2.7 |

## 反例误报明细

- s10（光照变化（反例））：8 个事件
  - t=1.8s type=mixed trigger=absolute_diff conf=0.5
  - t=3.6s type=mixed trigger=absolute_diff conf=0.5
  - t=5.4s type=object_change trigger=ssim_local conf=0.5
- s9（无关运动（反例））：7 个事件
  - t=2.0s type=mixed trigger=absolute_diff conf=0.5
  - t=3.8s type=mixed trigger=absolute_diff conf=0.536
  - t=5.6s type=mixed trigger=absolute_diff conf=0.531

## 口径与局限

- 仅 S1 有 GT 事件时间戳；其余场景只有场景级标签，故时延指标仅对 S1 有意义
- 帧序列时间戳由帧序号/帧率推算，未做相机时钟对齐
- 本报告是离线回放结果，不等于树莓派实时性能
