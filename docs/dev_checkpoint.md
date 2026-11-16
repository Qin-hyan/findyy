# Findy 研发检查点（DEV CHECKPOINT）

> 用途：上下文压缩、API 高峰暂停、异常退出或阶段切换时恢复研发。每次更新必须写清“下一步具体命令”。

- 最近更新时间：2026-11-16 10:00（Asia/Shanghai）
- 当前阶段：**阶段 0 已完成**；**阶段 1 进行中**（数据集基建完成、真实人工标注未完成）；阶段 2 设计已就绪（视觉基线有量化证据）
- 当前分支：`dev/esp32-mainline`（基于 `a4ee6d4`，未 push、未合并 main）
- 最近提交：
  - `52c8750` feat(eval): 真实抓拍视觉/身份基线
  - `920bc48` feat(cloud): 最小可运行云端服务
  - `000683d` feat(dataset): 数据集/划分/评估/标注基建
  - `04bc222` fix(acceptance): 设备状态契约（captures/stats）+ 回归测试
  - 之后：`docs: stage-0 baseline`（本报告/路线图/检查点/固件+网页审计）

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
| T2-1 身份关联 v2 | ⏳ 下一轮 P0 | 设计已由 `vision_baseline.md` §8 给出 |
| T2-2 回归门槛（new_tracks_on_known=0） | ⏳ 下一轮 P0 | 当前基线 4（协议 B） |
| T3-1 固件可靠性 | ⛔ 阻塞（需真实设备在线） | 固件仓库 `D:\Findy-Firmware` 无 remote |

## 2. 已完成任务（本轮）

- 阶段 0 全部核查项；产出 4 份审计 + 1 份汇总 + 路线图 + 本检查点。
- 数据集基础设施真实落地（12 张真实图、manifest/splits/cardinality、防泄漏、temporal re-ID、评估、标注工具）。
- 云端最小可运行服务（设备认证/绑定/授权/上报/档案/时间线/删除/幂等，41 测试）。
- 真实视觉基线：协议 B 重复出现 10 检出 → matched 5 / ambiguous 2 / new 3，新建 5 track；笔记本 4 track/1 实物；阈值调整无法修复。
- 契约缺陷 F1 修复并加回归测试；全量 `pytest tests -q` = **135 passed**。

## 3. 未完成任务

1. **人工 GT 标注**（6 张 AI 初标待复核 + 6 张待补标）。
2. **身份关联 v2**：类别/身份解耦、ambiguous 挂起、top-2 margin、merge 重算原型、session/生命周期、track_switches。
3. **验收判据升级**：D6（同一真实物品只有 1 个 track）。
4. **视觉问题 A**：质量门控、ROI/分块/多尺度、低置信处理、超分辨率对照实验。
5. **网页 P0 真实化**（来源横幅/删假控件/错误态/去重）。
6. **云端真实链路**：ESP32 上报客户端 → 云端 → 网页。
7. **固件可靠性**：Wi-Fi 退避、相机自恢复、并发锁、boot_id、真机长稳。

## 4. 测试结果（最近一次）

| 范围 | 命令 | 结果 |
|---|---|---|
| 全量 Python | `.\.venv314\Scripts\python.exe -m pytest tests -q` | **135 passed**（11.5s） |
| 云端 | `.\.venv314\Scripts\python.exe -m pytest cloud/tests -q` | **41 passed** |
| 数据集 | `pytest tests/test_dataset_manifest.py tests/test_dataset_eval.py -q` | **27 passed** |
| 数据集完整性 | `python tools/dataset_manifest.py --check` | OK（与磁盘一致） |
| 数据集评估 | `python tools/eval_dataset.py --check` | `integrity=VERIFIED detection=NOT_VERIFIED` |
| 视觉基线 | `python tools/vision_baseline.py --mode all` | 12 帧 / 20 检出；协议 B 新建 5 track |
| 真实设备 | —— | **NOT VERIFIED（本轮无设备上电）** |

## 5. 当前阻塞

| 阻塞 | 说明 | 解除条件 |
|---|---|---|
| 真实 ESP32 不在手/未上电 | F2–F5、N1–N9、固件改造验收都无法做 | 用户确认设备上电并给出 IP，或允许会话内探测 |
| 无人工 GT | 精度/re-ID 指标只能 NOT_VERIFIED | 用 `tools/label_tool.py` 人工标注/复核 |
| 调研历史已在 origin/main | 远端仍有 8 份资料历史版本 | 用户明确授权 rewrite + force push |
| 固件仓库无 remote | 固件改造无法备份/协作 | 用户决定是否建远端/如何管理 |

## 6. 已知缺陷（本轮发现，按优先级）

- **D1** 身份候选池被检测类别硬切分（键盘↔笔记本永不相遇）。
- **D2** ambiguous 也新建 track，无 margin。
- **D3** 阈值全局、不可校准（调阈值不能修复碎片化）。
- **D4** merge 不合并原型且无 UI 入口。
- **D5** feedback 无闭环。
- **D6** 验收判据无法发现同一物品多 track（虚假 PASS 风险）。
- **D7** 无 session/生命周期。
- **D8** recency 用 `utc_now()` 而非观测时间。
- **D9** 生产未复用 `pick_best`（测试覆盖死代码）。
- **D10** 查询“数量”直接数 track。
- F2–F5 固件/画质缺陷见 `firmware_baseline.md`。
- 网页假数据/重复问题见 `web_pages.md` §0。

## 7. 下一步具体执行（下一轮开始即做）

```powershell
# 0) 环境确认
cd <repo>
git status -sb
git log --oneline -6
.\.venv314\Scripts\python.exe -m pytest tests -q   # 期望 135 passed

# 1) 身份关联 v2（P0）：新增/修改 findy/ 代码 + 测试
#    - findy/matcher.py：margin 判据（top1-top2）、按类别组候选
#    - findy/pipeline.py：ambiguous 不建 track，写 pending_links；matched 记 top-2
#    - findy/db.py：pending_links 表、merge 合并原型/时间、track_switches 事件、session_id
#    - findy/schema.sql：user_version 递增迁移
#    - tests/test_identity_v2.py：覆盖类别解耦、ambiguous 挂起、merge 后能匹配、margin、session
# 2) 回归证据：
.\.venv314\Scripts\python.exe -X utf8 tools\vision_baseline.py --mode all
#    目标：协议 B new_tracks_on_known 从 4 → 0（允许小幅波动时报告真实数字，不造假）
# 3) 真实标注（需人工/用户配合）：
.\.venv314\Scripts\python.exe tools\label_tool.py    # http://127.0.0.1:8777
#    复核 6 张 ai_assisted 标为 verified，补标剩余 6 张；然后：
.\.venv314\Scripts\python.exe tools\dataset_manifest.py
.\.venv314\Scripts\python.exe tools\eval_dataset.py --detections <真实检测结果.json>
# 4) 网页 P0（按 docs/audit/web_pages.md §8.2 检查清单）：
#    来源横幅、删除假控件、错误态、去重、items 来源/合并入口
```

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
