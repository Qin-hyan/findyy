# R2 本地变化检测：实现说明与实机冒烟结果

> 建立时间：2026-11-28 02:20
> 代码：`findy/edge/change_detection.py`（约 780 行）
> 测试：`tests/test_change_detection.py`（14 例，全部合成帧）
> 状态：**实现完成、单测通过、Pi 实机无静态误报；准确率未验证（GT 数据集仍 BLOCKED）**

---

## 1. 实现范围（对照 R0 设计文档 §9）

| R0 设计要求 | 实现情况 |
|---|---|
| 多尺度下采样 | ✅ 分析用 480×270（可配），区域回投原图坐标 |
| 分块自适应阈值 | ✅ 16×9 分块；逐块 median/MAD → z 分数；**灰度地板**抑制平坦区噪声 |
| SSIM | ✅ `cv2.quality.QualitySSIM`（contrib），缺失时退化为结构代理 |
| pHash | ✅ DCT 低频 8×8 → 64bit；汉明距离/64 |
| 帧差 + 形态学 + 轮廓 | ✅ absdiff → 开运算(3×3) → 闭运算(7×7) → 轮廓 → 面积过滤 → 合并（margin 9px）|
| 相机抖动补偿 | ✅ `cv2.phaseCorrelate`；<8px 用 warpAffine 对齐；>8px 判 `camera_moved` 并刷新参考帧 |
| 光照判别 | ✅ 背景像素上拟合 `cur≈g·prev+b` + 梯度方向直方图余弦相似度 + 覆盖率 |
| 综合评分 | ✅ 5 项加权（区域强度/面积/持续性/全局变化/结构变化），权重可配 |
| 小区域保护 | ✅ 硬门控 G1：任一区域 z 超阈**或**全局 SSIM 低于局部阈值 → 候选（全局相似度不能否决） |
| 参考帧管理 | ✅ `ReferenceFrameManager`：事件后更新 / 周期刷新 / 光照刷新 / 相机移动重置 / 背景中位数（20 帧） |
| 事件状态机 | ✅ `EventStateMachine`：SUSPECT→CONFIRMING→CONFIRMED→冷却；持续性（命中次数+时间跨度）|
| 事件合并 | ✅ 区域 IoU ≥0.2 或中心距 ≤0.08 合并；多区域 → `mixed` |
| 去重 | ✅ `dedupe_key = sha256(camera|type|质心量化0.02|参考帧phash)[:16]` |
| 冷却 | ✅ 同 dedupe_key 冷却 30s；强变化（score 高）可突破 |
| 动态区域（线缆/键盘） | ✅ 分块占空比统计，超阈值块 z 阈值放大 3× |
| 黑帧/遮挡 | ✅ 亮度低于 `min_brightness` 直接 `too_dark`（实机发现的必要修复）|

**明确未做**（留给后续阶段）：
- 变化 → 采集落库 → `change_events` 表的接线（R3）；
- before/after 关键帧选择与双图 VLM（R3）；
- 上传调度/预算/限流（R3）；
- 标定（R2 验收阶段，需 GT）。

## 2. 关键参数（设计初值，**未标定**）

| 参数 | 值 | 说明 |
|---|---|---|
| `analysis_width/height` | 480×270 | 分析分辨率 |
| `tile_cols/rows` | 16×9 | 分块粒度 |
| `tile_z_threshold` | 6.0 | 分块异常阈值 |
| `tile_abs_floor` | 3.0 灰度 | 平坦区噪声地板（实机加的） |
| `min_brightness` | 8.0 | 黑帧早退（实机加的） |
| `ssim_silence` | 0.97 | 静默门 |
| `ssim_local_candidate` | 0.90 | 局部结构阈值 |
| `phash_silence` | 0.03（≈2/64） | 同场景判据 |
| `min_area_ratio` | 0.0002 | 1280×720 ≈ 138px |
| `camera_shift_max_px` | 8.0 | 抖动/移动分界 |
| `illumination_explained_ratio` | 0.80 | 光照解释度 |
| `persist_hits` / `persist_span_s` | 2 / 1.5s | 持续性确认 |
| `merge_region_iou` / `merge_center_distance` | 0.2 / 0.08 | 区域合并 |
| `cooldown_s` | 30 | 去重冷却 |
| `dynamic_duty_threshold` | 0.30 | 动态区判据 |

> 参数全部集中在 `ChangeDetectionConfig`，并通过 `describe_config()` 暴露
> `{"calibrated": false}`，避免被误当成"已调好"。

## 3. 单测覆盖（14 例，合成帧）

| 用例 | 断言 |
|---|---|
| 首帧建立参考 | reason=`reference_init` |
| 相同帧静默 | 连续 3 帧无变化 |
| 小亮块 / 小暗块出现 | `has_change=True`，产出区域（验证小区域保护） |
| 全局变亮（开灯） | `illumination_explained=True` 且不产生变化 |
| 大幅平移 | 判 `camera_moved` 或不产生变化 |
| ±1 灰度噪声 | 不触发 |
| 黑帧 | `too_dark` 早退 |
| 平坦区 1 灰度抖动 | z 全 0；6 灰度才 >0 |
| 状态机持续性 | 第 3 次命中才出事件 |
| 冷却去重 | 冷却期内弱变化不重复出事件 |
| 静默重置 | 无变化后回到 STABLE |
| 区域合并 | 近邻合并、远距离不合并 |

## 4. Pi 实机冒烟（同 R1 报告 §11.4）

- 40 帧真实 USB 相机画面（静态、暗场景）
- 修复前：2 次 `tile_z` 误报；修复后：**0 误报**
- `analyze()` 中位 **24.9ms**（max 30.2ms）
- 状态机保持 STABLE，0 事件

## 5. 已知局限

| 局限 | 影响 | 后续 |
|---|---|---|
| 未用真实复杂桌面标定 | 阈值可能偏保守/偏激进 | R2 验收阶段标定 |
| 分块统计用 Python 循环（144 块 × 3 遍） | 是 24.9ms 的主要来源 | 可向量化到 <10ms（不急） |
| 无「消失/揭示」语义分类 | 事件类型目前只有 object_change/mixed | R3 结合背景模型补 |
| 未处理多摄像头 | 单机位 | 双摄修复后再议 |
| 未与业务链接线 | 检测结果尚未落 `change_events` | R3 |

## 6. 下一步（R3）

1. `ChangeDetector` → `change_events` 落库（suspected→confirmed）；
2. before/after 关键帧选择（参考帧 + 稳定后帧）+ 隐私处理；
3. 双图 VLM 接入（复用现有 `image_bytes_b`/`VLM_PAIR_PROMPT`）；
4. 上传调度：授权、限速、预算、幂等、重试；
5. 端到端：事件 → 上传 → vision_results → observations → identity。