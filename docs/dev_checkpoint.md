# Findy 研发检查点（DEV CHECKPOINT）

> 用途：上下文压缩、API 高峰暂停、异常退出或阶段切换时恢复研发。每次更新必须写清“下一步具体命令”。

- 最近更新时间：2026-11-16 10:07（Asia/Shanghai，**高峰时段已暂停**）
- 当前阶段：**阶段 0 完成**；**阶段 1 数据集基建完成**（人工 GT 未完成）；**阶段 2 身份关联 v2 核心已实现**（协议 B 复测待非高峰补跑）；阶段 3 阻塞（设备未上电）；阶段 4 云端骨架完成；阶段 5 审计完成
- 当前分支：`dev/esp32-mainline`（未 push、未合并 main）
- 最近提交：
  - `dd37b4a` feat(identity): 物品身份记忆 v2（margin/挂起/类别组/合并/pending API/事件，145 tests）
  - `5da26ce` docs: 阶段 0 基线报告/路线图/检查点
  - `52c8750` feat(eval): 真实抓拍视觉/身份基线
  - `920bc48` feat(cloud): 最小可运行云端服务
  - `000683d` feat(dataset): 数据集/划分/评估/标注基建
  - `04bc222` fix(acceptance): 设备状态契约（captures/stats）+ 回归测试

## 1. 当前任务

| 任务 | 状态 | 负责人/说明 |
|---|---|---|
| T0-1 仓库/Git 基线核查 | ✅ 完成 | `docs/BASELINE_AUDIT.md` §1 |
| T0-2 `.gitignore` + 调研资料取消跟踪 | ✅ 完成（**历史仍在 origin/main，待用户授权清理**） | §7 |
| T0-3 真实技术现状报告 | ✅ 完成 | `docs/BASELINE_AUDIT.md` |
| T0-4 ESP32 固件真实能力审计 | ✅ 完成 | `docs/audit/firmware_baseline.md`（PASS13/FAIL1→已修/NV9） |
| T0-5 云端现状核实 + 最小云端骨架 | ✅ 完成（骨架 41 测试通过；真实设备未接入） | `docs/audit/cloud_baseline.md`、`cloud/` |
| T0-6 网页四页职责审计与 IA 方案 | ✅ 完成（方案未实施） | `docs/audit/web_pages.md` |
| T0-7 视觉/身份基线量化 | ✅ 完成 | `docs/audit/vision_baseline.md` §4 |
| T1-1 数据集规范/清单/划分/评估/标注工具 | ✅ 完成（27 测试） | `docs/DATASET_SPEC.md`、`datasets/` |
| T1-2 真实 GT 标注 | ⏳ 未完成（6/12 张 AI 初标，0 张人工 verified） | 需用标注工具人工复核 |
| T2-1 身份关联 v2 核心 | ✅ 完成（`dd37b4a`，145 tests） | margin/灰区挂起/类别组/merge/pending API/track_events |
| T2-2 身份关联 v2 回归复测 | ⏳ 未完成（高峰暂停） | 需非高峰跑 `tools/vision_baseline.py --mode all`，据实记录 new_tracks_on_known |
| T2-3 回归门槛（new_tracks_on_known=0） | ⏳ 待复测后设定 | 基线 4（协议 B，旧实现） |
| T2-4 验收判据 D6 升级 | ⏳ 部分（已加碎片化警告，未改 PASS 判据） | 需要 GT 才能改判据 |
| T3-1 固件可靠性 | ⛔ 阻塞（需真实设备在线） | 固件仓库 `D:\Findy-Firmware` 无 remote |

## 2. 已完成任务（本轮）

- 阶段 0 全部核查项；产出 4 份审计 + 1 份汇总 + 路线图 + 本检查点。
- 数据集基础设施真实落地（12 张真实图、manifest/splits/cardinality、防泄漏、temporal re-ID、评估、标注工具）。
- 云端最小可运行服务（设备认证/绑定/授权/上报/档案/时间线/删除/幂等，41 测试）。
- 真实视觉基线：协议 B 重复出现 10 检出 → matched 5 / ambiguous 2 / new 3，新建 5 track；笔记本 4 track/1 实物；阈值调整无法修复。
- 契约缺陷 F1 修复并加回归测试。
- **身份关联 v2（`dd37b4a`）**：灰区不再建 track、top-2 margin、类别组解耦、merge 合并原型、pending 确认/拒绝 API、track_events、疑似重复轨迹提示、数量查询口径修正；新增 10 项测试。
- 全量 `pytest tests -q` = **145 passed**。

## 3. 未完成任务

1. **身份 v2 回归复测（最高优先）**：非高峰时段跑 `tools/vision_baseline.py --mode all`，记录协议 B `round2_counts / round2_new_track_count / new_tracks_on_known`，与旧基线（新建 5、new_tracks_on_known 4）对比；据实写入 `docs/audit/identity_v2_results.md`。
2. **人工 GT 标注**（6 张 AI 初标待复核 + 6 张待补标）。
3. **身份 v2 剩余**：`track_switches` 事件（ID switch 记录）、session/生命周期、match_margin 按类别校准。
4. **验收判据 D6**：有 GT 后把“同一真实物品只有 1 个 track”加入验收/回归门槛。
5. **视觉问题 A**：质量门控、ROI/分块/多尺度、低置信处理、超分辨率对照实验。
6. **网页 P0 真实化**（来源横幅/删假控件/错误态/去重）。
7. **云端真实链路**：ESP32 上报客户端 → 云端 → 网页。
8. **固件可靠性**：Wi-Fi 退避、相机自恢复、并发锁、boot_id、真机长稳。

## 4. 测试结果（最近一次）

| 范围 | 命令 | 结果 |
|---|---|---|
| 全量 Python | `.\.venv314\Scripts\python.exe -m pytest tests -q` | **145 passed**（13.9s，含身份 v2 10 项） |
| 云端 | `.\.venv314\Scripts\python.exe -m pytest cloud/tests -q` | **41 passed** |
| 数据集 | `pytest tests/test_dataset_manifest.py tests/test_dataset_eval.py -q` | **27 passed** |
| 数据集完整性 | `python tools/dataset_manifest.py --check` | OK（与磁盘一致） |
| 数据集评估 | `python tools/eval_dataset.py --check` | `integrity=VERIFIED detection=NOT_VERIFIED` |
| 视觉基线（旧实现） | `python tools/vision_baseline.py --mode all` | 12 帧 / 20 检出；协议 B 新建 5 track |
| 视觉基线（身份 v2 首次复测，**未完成**） | `python tools/vision_baseline.py --mode all` | 协议 B 已跑到：gallery 5 / matched 2 / ambiguous 4 / new 4 / 新建 4 / pending 4；**rescore+analyze 因高峰暂停被中断，new_tracks_on_known 未产出** |
| 真实设备 | —— | **NOT VERIFIED（本轮无设备上电）** |

## 5. 当前阻塞

| 阻塞 | 说明 | 解除条件 |
|---|---|---|
| **API 高峰时段（用户要求）** | 8:00–12:00、14:00–18:00 不工作 | 非高峰时段恢复（已建一次性恢复任务） |
| 真实 ESP32 不在手/未上电 | F2–F5、N1–N9、固件改造验收都无法做 | 用户确认设备上电并给出 IP，或允许会话内探测 |
| 无人工 GT | 精度/re-ID 指标只能 NOT_VERIFIED | 用 `tools/label_tool.py` 人工标注/复核 |
| 调研历史已在 origin/main | 远端仍有 8 份资料历史版本 | 用户明确授权 rewrite + force push |
| 固件仓库无 remote | 固件改造无法备份/协作 | 用户决定是否建远端/如何管理 |

## 6. 已知缺陷（本轮发现，按优先级）

- **D1** 身份候选池被检测类别硬切分 → **v2 已修**（类别组解耦）。
- **D2** ambiguous 也新建 track，无 margin → **v2 已修**（挂起 + margin）。
- **D3** 阈值全局、不可校准（调阈值不能修复碎片化）→ **部分**（margin/类别因子已配置化；按类别校准未做）。
- **D4** merge 不合并原型且无 UI 入口 → **后端已修**（原型/颜色/时间合并）；UI 入口未做。
- **D5** feedback 无闭环 → **部分**（pending 确认/拒绝已闭环到原型；feedback 表仍未反哺）。
- **D6** 验收判据无法发现同一物品多 track → **已加碎片化警告**，判据升级待 GT。
- **D7** 无 session/生命周期 → 未修。
- **D8** recency 用 `utc_now()` 而非观测时间 → 未修。
- **D9** 生产未复用 `pick_best`（测试覆盖死代码）→ 未修（v2 逻辑内联在 pipeline）。
- **D10** 查询“数量”直接数 track → **v2 已修**（轨迹数 + 外观去重推断 + 挂起数）。
- F2–F5 固件/画质缺陷见 `firmware_baseline.md`。
- 网页假数据/重复问题见 `web_pages.md` §0。

## 7. 下一步具体执行（非高峰恢复后即做）

```powershell
# 0) 环境确认
cd <repo>
git status -sb
git log --oneline -8
.\.venv314\Scripts\python.exe -m pytest tests -q   # 期望 145 passed

# 1) 身份 v2 回归复测（P0，最高优先）：
.\.venv314\Scripts\python.exe -X utf8 tools\vision_baseline.py --mode all
#    读取 .tmp/vision_baseline/results_protocolB.json 的 round2_counts/new_track_count
#    与 instance_analysis.json 的 new_tracks_on_known；据实写入
#    docs/audit/identity_v2_results.md（旧基线：新建 5、new_tracks_on_known 4；不造假）
# 2) 若 new_tracks_on_known 未达 0：继续按 docs/audit/vision_baseline.md §8 P0 改造
#    （top-2 margin 调参、按类别校准、session/生命周期、track_switches）
# 3) 真实标注（需人工/用户配合）：
.\.venv314\Scripts\python.exe tools\label_tool.py    # http://127.0.0.1:8777
# 4) 网页 P0（按 docs/audit/web_pages.md §8.2 检查清单）：
#    来源横幅、删除假控件、错误态、去重、items 来源/合并入口
```

## 7.1 高峰时段暂停/恢复机制（用户 2026-11-16 要求）

- **不工作时段（Asia/Shanghai）**：08:00–12:00、14:00–18:00；其余时间继续研发。
- 现在（10:07）处于高峰，已按规则暂停：停止后台高成本任务、提交代码（`dd37b4a`）、更新本检查点。
- 已创建**一次性**恢复任务（非循环）：12:05、18:05 各一次，交付到本会话；恢复时先读本文件，不要重新开始。
- 12:05 恢复后，须在 13:50 前再次保存检查点并停止（14:00 进入高峰）；18:05 之后同理在次日 07:50 前暂停，并创建新的非高峰恢复任务。
- API 调度能力已实际验证：`schedule_create` / `schedule_list` / `schedule_edit` 可用（支持一次性 COUNT=1、暂停/恢复需重设 rrule）。若投递失败，以本检查点手动恢复。

## 8. 恢复方式（压缩/中断后）

1. 读本文件 + `docs/BASELINE_AUDIT.md` + `docs/long_term_roadmap.md`。
2. `git log --oneline -8` 确认在 `dev/esp32-mainline`；`git status` 确认无意外改动。
3. 看 `docs/audit/*.md` 对应章节，不要重复已完成审计。
4. 从 §7 第 1 步继续；遵循“PASS/FAIL/NOT VERIFIED/DEMO_SIMULATED”语义，禁止虚假 PASS。
5. 未经用户明确允许：不 push、不合并 main、不恢复树莓派研发。

## 9. 隐私与分支红线（当前仍有效）

- 不提交 `data/`、`models/`、用户图像、数据集原始文件、Wi-Fi 凭据、`.tmp*`。
- 调研资料已从索引移除但历史仍在远端；不做破坏性操作除非用户授权。
- 真机图像与 IP/MAC 只留在本机，不上传外部服务。
