# 身份 v3：灰区挂起观测的强证据自动落定（实现与真实抓拍复测）

- 日期：2026-11-16（Asia/Shanghai，非高峰窗口）
- 代码：`findy/pipeline.py`（`_corroborate_pending`）、`findy/db.py`（`pending_links_for_track`）、`findy/config.py` + `config/findy.yaml`（`auto_corroborate` / `auto_corroborate_min_score`）
- 测试：`tests/test_identity_v3.py` 5 项；全量 `pytest tests` = **170 passed**
- 数据/协议：同 `docs/audit/identity_v2_results.md`（12 张真实 ESP32 抓拍，协议 B = 前 6 帧建库、后 6 帧真实重现）

## 1. 解决什么问题

身份 v2 把不确定观测挂起（`pending_links`），但用户不确认就会一直挂起。v3 增加一条**保守的自动落定**路径：

> 当后续观测以“高置信”再次匹配到同一物品时，说明该物品仍然存在且可被稳定识别，于是自动确认该物品名下**同类**的灰区挂起观测，并把该视图并入原型（多视图记忆的雏形）。

约束（避免“强行匹配”）：
- 仅当本次 `score >= max(accept_threshold, auto_corroborate_min_score)`（默认 ≥0.90）才触发；
- 仅确认 `pending.best_track_id == 本次匹配的 track` 且**类别相同**的挂起观测；
- 每帧最多确认 2 条，写 `track_events(kind=link_confirmed, method=auto_corroborated)` 审计；
- 可用 `matching.auto_corroborate=false` 完全关闭；跨类别不自动确认（防类别抖动错误合并）。

## 2. 测试证据（合成可控向量，不依赖模型）

| 测试 | 结果 |
|---|---|
| 第 1 帧新建、第 2 帧灰区挂起、第 3 帧强匹配 → 挂起被自动确认、观测归入原物品、sightings=3、事件 method=auto_corroborated | PASS |
| `auto_corroborate=false` → 不确认，挂起保留等用户 | PASS |
| `auto_corroborate_min_score=1.01` → 分数不够高不确认 | PASS |
| 跨类别挂起 → 不自动确认（仍 pending） | PASS |
| `pending_links_for_track` 正确返回/不存在时为空 | PASS |

## 3. 真实抓拍复测（12 帧，协议 A/B）

复测命令：`python tools/vision_baseline.py --mode all`（结果 `.tmp/vision_baseline/`）。

| 指标 | 身份 v2 | 身份 v3 |
|---|---:|---:|
| 协议 B matched | 2 | **2** |
| 协议 B ambiguous | 4 | **4** |
| 协议 B new | 4 | **4** |
| 协议 B new_tracks_on_known | 2 | **2** |
| 协议 B 自动确认（auto_corroborated）事件 | 0 | **0** |
| 协议 A 自动确认事件 | 0 | **1** |

**结论（诚实）**：
- v3 在协议 A（同一批帧再跑一遍）触发了 1 次自动确认，但在**协议 B（真实重现）没有任何自动确认**，所有指标与 v2 相同。
- 原因：协议 B 中后续观测对同一 track 的分数没有同时达到“matched + ≥0.90”；笔记本的键盘视图等仍落在灰区/新物品。**保守设计没有带来本轮可见收益**，也**没有造成指标回退**。
- 因此不能宣称“灰区自动落定改善了身份关联”。当前价值是：机制存在、可审计、可关闭，并在更强的多视图数据上具备生效条件。

## 4. 局限与下一步

1. 需要在**更多真实 session、多角度/多光照**上验证自动确认是否触发、正确率如何（当前只有 12 帧、单桌面）。
2. 自动确认无法撤销“错误合并”（无拆分接口）；下一步应补 `track_events` 撤销/拆分或“用户可在物品库中拆分”。
3. 仍需 session/生命周期、`track_switches`、按类别 margin 校准。
4. 根本问题仍是实例特征不足（同类/跨视图外观差异大）；应推进 ROI/多视图注册/更强 re-ID 特征与人工 GT。

## 5. 复现

```powershell
cd D:\Findyy
.\.venv314\Scripts\python.exe -m pytest tests/test_identity_v3.py -q   # 5 passed
.\.venv314\Scripts\python.exe -m pytest tests -q                       # 170 passed
.\.venv314\Scripts\python.exe -X utf8 tools\vision_baseline.py --mode all
# 查看自动确认：query .tmp/vision_baseline/protocol_{A,B}.sqlite 的 track_events
# （本机 .tmp 为 .tmp_store 的目录联接；无此限制时直接写 .tmp/）
```
