# Findy 研发检查点（DEV CHECKPOINT）

> 用途：上下文压缩、API 高峰暂停、异常退出或阶段切换时恢复研发。每次更新必须写清“下一步具体命令”。

- 最近更新时间：2026-11-17 15:21（Asia/Shanghai；**14:00–18:00 高峰，停止高成本研发**；18:00 后恢复）
- 当前阶段：真机 ESP32 短时链路、10 分钟 soak、Android 真机拍摄/上传/暂停恢复已完成；同条件对照、云端真实链路、GT/VLM 仍待验证
- 当前阶段：**阶段 0 完成**；**阶段 1 数据集基建完成**（人工 GT 未完成）；**阶段 2 身份 v3 + 质量门控 + ROI 实验 + 小目标保护**；**阶段 3 真机 10 分钟 soak/重启 PASS**；**阶段 4 云端骨架 + 元数据同步桥**；**阶段 5 网页 + 记忆 + 日志 + 设置 + 建档 + 备份 + 疑似重复**；**阶段 6 真机短链路 PASS；新增 Android 手机采集端（页面/协议 PASS，真实手机 NOT VERIFIED）**
- 当前分支：`dev/esp32-mainline`（未 push、未合并 main）
- 真机：ESP32-S3-EYE 已上电，`COM10`，固件 `findy-m1-camera`；IP 只本地记录（脱敏 `<device-ip>`）；详见 `docs/audit/real_device_20261117.md`
- 最近提交（新→旧）：
  - `b1922c6` docs: 标注工具自定义类别/实例复用
  - `eba2d48` feat(label): 自定义类别 + 已有实例复用
  - `87a9a74` docs: HONOR HJC-AN90 P0 + 锁屏阻塞
  - `9b8c438` feat(objects): 档案编辑/归档/恢复 + 真机短时联调证据
  - `6347149` docs: 本地备份检查点
  - `c84cc72` docs: 用户建档检查点 + 41/41 浏览器
  - `1e2468d` feat(objects): 用户主动登记物品档案（名称/类别/描述/照片）
  - `6328269` feat(vlm): 多图 pair 任务 + pair benchmark（离线）
  - `6e92138` docs: 检查点窗口/VLM 限制更新
  - `5a4ae88` docs(vlm): 明确多图 pair 任务未实现
  - `c0aaccb` feat(vlm): 国内 VLM Provider Adapter + 离线 benchmark + NOT VERIFIED 报告
  - `4c613d1` feat(web): 首页长期记忆卡片、物品日志、存储设置
  - `f75d7db` feat(memory): 位置学习 FIFO、长期移动事件、用户日志（schema v5）
  - `275383a` docs: 最终检查点（12:05 窗口）
  - `d42843e` feat(web): 查找页默认不再展示全库
  - `66ea473` feat(eval): ROI/2×2 分块实验
  - `66a5cf4` feat(web): 物品详情身份变更记录
  - `c0a91e6` feat(identity): 灰区强证据自动落定（v3）
  - `837a462` feat(web): observe 质量徽标
  - `9e13080` feat(home): 首页“今天”真实摘要
  - `ceee565` feat(web): 来源横幅/去假控件/待确认确认拒绝
  - `ec6f003` feat(cloud): 本地→云端观测同步桥

## 1. 当前任务

| 任务 | 状态 | 说明 |
|---|---|---|
| T0 阶段 0 核查/基线/契约修复 | ✅ 完成 | `docs/BASELINE_AUDIT.md`、`docs/audit/*` |
| T1-1 数据集规范/清单/划分/评估/标注工具 | ✅ 完成（27 测试） | `docs/DATASET_SPEC.md`、`datasets/` |
| T1-2 真实人工 GT 标注 | ⏳ 未完成（6/12 AI 初标，0 张 verified） | 需人工用 `tools/label_tool.py` 复核 |
| T2-1 身份关联 v2 核心 | ✅ 完成（10 新测试） | margin、灰区挂起、类别组、merge、pending API、track_events |
| T2-2 身份 v2 回归复测 | ✅ 完成（真实 12 帧） | `docs/audit/identity_v2_results.md`：new_tracks_on_known 4→2、笔记本 4→2 track；自动匹配 5→2 如实记录 |
| T2-3 回归门槛（new_tracks_on_known=0） | ⏳ 未达 | 当前 2；需要更强实例特征/自动落定，不能调阈值硬刷 |
| T2-4 抓拍质量门控 | ✅ 完成（7 测试） | 真实 12 张：可用 9、不可用 3（与旧 DB 0 检测帧一致）、过曝 2 |
| T2-5 质量门控网页展示 | ✅ 完成（浏览器 25/25） | observe 质量徽标；`docs/evidence/web-p0/observe-quality.png` |
| T2-6 ROI/分块/多尺度/超分对照实验 | 🟡 实验完成，结论待 GT | `docs/audit/roi_multiscale_experiment.md`：整图 20 检出/4.85s vs 2×2 分块 44 检出/18.2s（3.75×），新增含重复视图/假阳性，无 GT 不能宣称召回提升 |
| T3-1 固件可靠性改造 | ⛔ 阻塞（设备未上电） | 固件仓库 `D:\Findy-Firmware` 无 remote |
| T4-0 云端骨架 | ✅ 完成（41 测试） | `cloud/` |
| T4-1 本地→云端观测同步 | ✅ 本机完成（10 测试，含真实 cloud 集成） | `findy/cloud_sync.py`；默认关闭+consent；只传元数据；replay 默认不上云 |
| T4-2 真实 ESP32 上云/网页读云端 | ⏳ 未完成 | 需设备 + 网页接入云端视图 |
| T5-0 网页四页审计与 IA 方案 | ✅ 完成 | `docs/audit/web_pages.md` |
| T5-1 网页 P0 真实化 | ✅ 完成（浏览器 25/25） | 来源横幅、去假控件、来源徽标、错误态、待确认确认/拒绝、首页“今天” |
| T5-2 四页 IA 重构（今天/物品库/查找/日志/设置） | ⏳ 未开始 | 需按 web_pages.md §6 拆页；不能只改样式 |
| T6-1 集成验收 | ⏳ 未开始 | 依赖 2/3/4/5 |

## 2. 已完成任务（本日 10:00–12:22）

1. 身份 v2 真实抓拍回归（`6436e1d`）：`new_tracks_on_known` 4→2、笔记本碎片 4→2、跨物品误匹配 0；同时 matched 5→2（灰区显式挂起），不宣称精度改善。
2. 抓拍质量门控（`4b87f9f`）：Laplacian/过曝/欠曝/亮度/分辨率评估；只跳过明确不可用帧；DB/API/UI 全链路；真实 12 张验证与旧 0 检测帧一致。
3. 本地→云端观测同步桥（`ec6f003`）：默认关闭、显式 consent、只传元数据、replay 不上云、发件箱重试、`/api/status.cloud`、`/api/cloud/flush`；与真实 cloud 服务端到端测试通过。
4. 网页 P0（`ceee565`）：来源横幅、去“全部设备/最近发现/最近优先/自定义时间”假控件、物品来源徽标、observe 错误态、items 待确认确认/拒绝。
5. 首页“今天”（`9e13080`）：`GET /api/summary/today` + 首页真实统计/最新物品/最近事件。
6. observe 质量徽标（`837a462`）；物品详情身份变更记录（`66a5cf4`）；查找页默认不再展示全库（`d42843e`）。
7. 身份 v3 灰区自动落定（`c0a91e6`）：实现+5 测试；真实协议 B 无自动确认（指标不变），协议 A 触发 1 次，如实记录。
8. ROI/2×2 分块对照实验（`66ea473`）：20→44 检出、小目标 0→2、耗时 4.85s→18.2s；无 GT，不宣称召回提升。

## 3. 未完成任务（按优先级）

1. **身份 v2 剩余**：灰区自动/半自动落定（后续更强证据或用户确认后多原型）、session/生命周期、`track_switches`、按类别校准 margin。
2. **视觉问题 A 下一块**：基于人工 GT 判断分块收益；设计 ROI 二次复核触发条件（仅低置信/小区域按需分块），超分辨率单独做过对照实验。
3. **人工 GT**：复核 6 张 AI 初标 + 补标 6 张，跑首次真实检测 P/R/mAP。
4. **网页 IA 重构**（阶段 5 P1）：按任务拆页、去重复列表、系统事件 vs 用户日志、物品建档/上传/日志。
5. **云端真实链路**：ESP32 真机 → 本地 → 云端 → 网页读取；TLS/令牌轮换/授权 UI。
6. **固件可靠性**：Wi-Fi 退避、相机自恢复、并发锁、boot_id、真机长稳（阻塞：设备未上电）。
7. **移动端复验**（390×844）与可访问性。

## 4. 测试结果（最近一次）

| 范围 | 命令 | 结果 |
|---|---|---|
| 全量 Python | `.\.venv314\Scripts\python.exe -m pytest tests -q` | **254 passed**（标注工具自定义类别/实例复用） |
| 手机页面（模拟） | Android 412×915 Chromium | **19/19 PASS**：压缩/客户端质量/上传/来源 android/device_id/设备登记/时钟差/暂停恢复/网页徽标；**真实手机 NOT VERIFIED** |
| 云端独立服务 | `.\.venv314\Scripts\python.exe -m pytest cloud/tests -q` | **45 passed**（新增用户日志 API 4 项） |
| 真实设备（2026-11-17 短时） | ESP32-S3-EYE + OV2640；两次 soak（8 次/20 次）+ 硬复位 + 小目标保护 | **PASS（短时）**：soak 8/8、20/20，seq 单调，中位 1.02/1.32s；重启自启动/联网、seq 归零；第 5 次抓拍 4 matched/2 pending/1 new（保护生效）；长稳 30–60min/断网/云端 NOT VERIFIED |
| 浏览器（隔离实例 8770） | `D:\Anaconda3\python.exe .tmp\webcheck.py ...` | **51/51 PASS**（新增物品日志页/删除） |
| 旧库迁移 | `.tmp\migration_test.py`（data/findy.sqlite 副本） | user_version 2→5；新增 7 表、tracks 7 列；旧数据 10/49/6 保留；`MIGRATION OK` |
| 位置样本大小 | `python tools/measure_memory_sizes.py --db data/findy.sqlite` | 单样本中位 7,039B、均值 7,821B；256MB≈34,320 样本≈172 天@200/天 |
| VLM dry-run | `python -m findy.vlm.benchmark --dry-run` | 0 请求、cost=null、4 家 DISABLED、全部 NOT_VERIFIED |

## 5. 当前阻塞

| 阻塞 | 说明 | 解除条件 |
|---|---|---|
| **API 高峰时段（用户要求）** | 08:00–12:00、14:00–18:00 不工作 | 非高峰窗口恢复；当前窗口到 13:50 前须暂停 |
| 真实 ESP32 不在手/未上电 | 阶段 2/3/4 真机验收无法做 | 用户确认设备上电并给出 IP |
| 无人工 GT | 检测/身份精度只能 NOT_VERIFIED | 用 `tools/label_tool.py` 人工标注/复核 |
| 调研历史已在 origin/main | 远端仍有 8 份资料历史版本 | 用户授权 rewrite + force push |
| 固件仓库无 remote | 固件改造无法备份/协作 | 用户决定远端管理方式 |

## 6. 已知缺陷（仍未修复）

- D3 阈值全局、未按类别/视图校准（v2 只加了 margin/类别组）。
- D5 feedback 表未反哺（pending 确认/拒绝已闭环到原型，但 feedback 表仍未用于学习）。
- D7 无 session/生命周期；track 永远 active，重复/陈旧 track 只增不减。
- D8 recency 用 `utc_now()` 而非观测时间。
- D9 生产路径未复用 `pick_best`（内联逻辑），测试覆盖死代码。
- D6 验收判据未升级（只加了碎片化警告，未改 PASS 判据；需要 GT）。
- 视觉问题 A：2×2 分块对照实验已做（20→44 检出、3.75× 耗时、无 GT），ROI 二次复核与超分对照未做。
- 固件 F2–F5（画质/重连/相机恢复/鉴权 TLS）未改。
- 网页四页 IA 未重构（列表重复仍在）。

## 7. 下一步具体执行（18:05 恢复后）

```powershell
# 0) 环境/状态确认
cd D:\Findyy
git status -sb
git log --oneline -12
.\.venv314\Scripts\python.exe -m pytest tests -q        # 期望 170 passed
.\.venv314\Scripts\python.exe -m pytest cloud/tests -q  # 期望 41 passed

# 1) 人工 GT（最高优先，解锁精度结论）：
.\.venv314\Scripts\python.exe tools\label_tool.py       # 127.0.0.1:8777，复核 6 张初标 + 补标
# 然后用真实检测结果跑真实 P/R/mAP（整图 vs 分块对照）：
.\.venv314\Scripts\python.exe tools\eval_dataset.py --detections <真实检测结果.json>

# 2) 视觉问题 A 继续（P0）：按 GT 决定是否采用 ROI/分块；ROI 二次复核触发条件
# 3) 身份 v3 之后：session/生命周期、track_switches、按类别 margin 校准（P1）
# 4) 网页 IA 重构（P1）：按 docs/audit/web_pages.md §6 拆页并去重
# 5) 云端真实链路：设备在线后 ESP32→本地→云端→网页
```

## 7.1 高峰时段暂停/恢复机制（用户 2026-11-16 要求）

- **不工作时段（Asia/Shanghai）**：08:00–12:00、14:00–18:00；其余时间继续研发。
- 当前 2026-11-17 00:10 处于非高峰，可继续；**08:00 前**必须保存检查点、提交代码、暂停本轮（不要把高成本任务拖进 08:00–12:00）。
- 18:05 的一次性恢复任务（已过期/已投递）不再依赖；后续如需自动恢复，只能在明确判断高峰将至时创建**一次性**任务，禁止循环/重叠；调度能力实测 `schedule_create/list/edit` 可用，`update_goal pause/resume` 只在直接人类回合可用。

## 8. 恢复方式（压缩/中断后）

1. 读本文件 + `docs/BASELINE_AUDIT.md` + `docs/long_term_roadmap.md`；不要重复已完成审计。
2. `git log --oneline -12` 确认在 `dev/esp32-mainline`；`git status` 确认无意外改动。
3. 从 §7 第 1 步继续；遵循 PASS/FAIL/NOT VERIFIED/DEMO_SIMULATED 语义，禁止虚假 PASS。
4. 未经用户明确允许：不 push、不合并 main、不恢复树莓派研发。

> **2026-11-27 R0 更新（保留上文原文以备追溯）**
> 以上第 2、4 条中的分支与硬件路线已被用户授权更新：
> - 开发分支改为 `feature/pi5-edge-architecture`（迁移基线分支，HEAD `bf14c362`）；
> - 「不恢复树莓派研发」限制已解除，正式硬件主线改为 Raspberry Pi 5（见 `AGENTS.md` 硬件路线与 `docs/long_term_roadmap.md` §6）；
> - 仍未授权：push、合并 main、强制推送、删除旧分支。
> 新基线报告：`docs/architecture/findy_r0_baseline_and_migration_readiness.md`。

## 9. 隐私与分支红线（当前仍有效）

- 不提交 `data/`、`models/`、用户图像、数据集原始文件、Wi-Fi 凭据、`.tmp*`。
- 云端同步默认关闭、只传元数据、replay 默认不上云；网页读云端尚未实现。
- 调研资料已从索引移除但历史仍在远端；不做破坏性操作除非用户授权。
- 真机图像与 IP/MAC 只留在本机，不上传外部服务。

## 20. 2026-11-18 19:56 周五 Demo 最终演练

- `/observe` 点击抓拍：本地 10 个、云端 DeepSeek 17 个候选；云端 4.7s，点击到面板约 14.1s；无 console error。
- 识别摘要可打开；`/logs`、`/timeline` 正常；隐私遮罩生效。
- 限制：`/items` 49 个历史档案较杂，演示只走 `/observe`；云端结果刷新不保留；云端未进入身份记忆；60 分钟/断网未测。
- 记录：`docs/demo/friday_rehearsal_20261118.md`。

## 19. 2026-11-18 19:53 ESP32 30 分钟 soak 复测：PASS

- 真实 ESP32 180 次/10s：**180/180 成功、0 错误**；seq 43–222 连续，无重启/重置；延迟中位 **1.235s**、最大 **7.733s**。
- 对比凌晨 00:56：当时 40/180、140 次 connection refused。相机重新固定/供电/网络条件变化后通过；**未做根因隔离实验**，不能断言永久修复。
- 证据：`docs/evidence/esp32_soak30_evening_20261118.json`、`docs/audit/esp32_soak30_evening.md`。
- 对周五：30 分钟真实采集/下载稳定，满足 5–10 分钟路演；60 分钟、断网恢复、重启恢复仍待测。

## 18. 2026-11-18 15:30 周五 Demo 短稳与现场准备

- 真实 ESP32 10 分钟 soak：**60/60 成功、0 错误**；延迟中位 1.43s、最大 7.78s。
- **seq 在约第 30 次（约 5 分钟）从 31 重置为 1**：设备中途重启/复位；无 HTTP 失败。
  可能由现场调整相机/供电导致，**未确认原因**；短 Demo 需确保演示期间不复位。
- 本地 Demo 服务已切到真实 ESP32 配置：`http://127.0.0.1:8765`，`capture_source=esp32`。
- 两次真机抓拍：10 检测；第二帧 `8 matched / 1 ambiguous / 1 new`，身份关联演示可用。
- 当前实时画面包含用户腿部/手部，已请用户调整镜头为桌面-only；调整后再抓拍并演练。

## 17. 2026-11-18 09:52 视觉路线只读核查

- 只读核查，不改代码：OWLv2 仅检测；DINOv2 仅实例特征；VLM 4 家 Adapter 仅离线 benchmark，
  **真实调用 0 次**、无 Key、pipeline 不调用 VLM、无生产 ROI 上传、无云端结果回流身份引擎。
- 报告：`docs/audit/vlm_architecture_audit_20261118.md`；对照表已写入。
- 影响：本周五本地闭环优先，VLM 不进入关键路径；**重复建档仍是 P0**；长稳早期 FAIL，晚间 30 分钟复测 PASS。
- 离线 VLM 测试：32 passed；全量本地测试仍 254。

## 16. 2026-11-18 09:10 GT 标注支持

- 本地标注工具已启动：`http://127.0.0.1:8777`（job `pwsh-a02e3eb373fd491b`），仅本机、不上传。
- 数据集当前：12 图、6 已标（AI 初标）、0 人工 verified；用户选择先做 GT。
- 注意：PC 当前 Wi‑Fi 为 `431_5G`（10.1.41.189），ESP32 仍在旧网段 `172.29.12.63`，暂不可达；
  长稳复测需网络恢复到同一网段，不能把当前不可达误判为设备 FAIL。
- 长稳：00:56 同协议 40/180 FAIL；19:53 复测 **180/180 PASS**（seq 43–222）。仍未做根因隔离/60 分钟。

## 15. 2026-11-18 00:56 ESP32 30 分钟 soak：FAIL

- 真实设备 180 次/10s：**成功 40，失败 140**（connection refused），seq 5–44 连续，中位 1.157s，max 3.928s。
- 失败从 seq 44 后持续；设备仍 ping 通，`/api/status` 200，uptime 9.4h（无重启）；Wi‑Fi `disconnect_count=4785`。
- 结论：30 分钟持续可用性 **FAIL**；10 分钟 20/20 不代表长稳。未改固件、未声称修复。
- 证据：`docs/evidence/esp32_soak30_20261118.json`、`docs/audit/esp32_soak30_20261118.md`。
- 下一步：固件 HTTP 连接/日志 + Wi‑Fi 稳定性排查；加退避/降频复测；必要时才改固件。

## 14. 2026-11-18 00:22 夜间自主任务

- 真实重复档案分析：ESP32 8 帧/29 档案/9 对候选（medium 6/low 3，无 high）；Android 5 帧/15 档案/2 对（high 1/medium 1）。证据 `docs/evidence/identity_duplicates_real_20261117.json`，审计 `docs/audit/identity_duplicates_real.md`，工具 `tools/analyze_duplicates.py`。**候选不是 GT，未自动合并。**
- 已启动 **30 分钟真实 ESP32 soak**（180 次、10s 间隔，job `pwsh-c6ef55074b0d4403`），完成后按真实成功/失败统计，不提前宣称 PASS。
- 用户作息：00:30–08:00 不做需要用户操作的事；本时段只做离线/代码/测试。

## 13. 交互与夜间执行规则（2026-11-17 23:52 修正）

- **需要用户操作时禁止“写完需求就结束回合”**：必须调用 `ask_user_question` 阻塞等待回答；
  用户未回答前不启动 goal 自动续轮做同一件无效工作。
- 用户作息：00:30–08:00 睡觉；该时段只做无需人工的代码/测试/文档/离线分析/隔离云测试。
- 需要现场配合的事项（严格视角对照、手机实时相机授权、设备摆位、云端地址/令牌）放到 00:30 前或 08:00 后，
  用提问暂停。
- 规则已写入根目录 `AGENTS.md`。

## 12. 实时相机（可选）验证状态

- **代码路径 PASS（DEMO_SIMULATED）**：桌面 Chromium + 假摄像头点击“开启实时相机”后视频出现（1600 宽），状态/按钮正确；mobile 页 favicon 404 已修。
- **真机 NOT VERIFIED**：真机自动点击按钮未出现预览；需人工在手机上点击并授权后复测，不把假摄像头测试当真实验收。
- 当前可靠路径仍是“系统相机拍照 → 页面/统一 API 上传”。

## 13. 阶段暂停/优先级

- 按用户约定 14:00–18:00 不启动高成本任务；本轮只做状态核对与检查点，不再跑模型/长测。
- Android 真机验收已完成：HONOR HJC-AN90 / Android 10；实拍 2064×4608 / 2.90MB / 8 检测 / 9.70s；
  `source_type=android`、device_id、时间同步、真机页面暂停恢复均 PASS（详见 §11 与 `docs/audit/android_real_20261117.md`）。
- 恢复后优先级：
  1. ESP32 vs Android **同条件对照**（需 ESP32 在线；当前测试时 ESP32 离线）；
  2. ~~真机页面“上传到 Findy”按钮链路~~（已完成，capture #2）；
  3. 云端真机链路（需用户明确云同步授权/地址）；
  4. 网页 IA 重构、人工 GT、VLM 真实 Benchmark（仍需 Key/授权）。
- 恢复命令：`.\.venv314\Scripts\python.exe -m pytest tests -q`；真机 Android 页面用 `adb reverse tcp:8766 tcp:8766` + `http://127.0.0.1:8766/mobile`。
- 上下文：本轮已把结论落文档；下一轮先判断上下文比例，超过阈值且与下一任务关系不大时先压缩（检查点已足够恢复）。

- P0 已确认：**HONOR HJC-AN90**，Android **10**/SDK 29，后置+前置/自动对焦/闪光灯/full level。
- 真实拍摄：后置 **2064×4608**，2,896,242 B，15:07:17；仅拉取本次新照片，未浏览相册/文件。
- 真实上传：`POST /api/observe`，`source_type=android`、`device_id=HONOR-HJC-AN90-real`、时间同步；
  8 检测（笔/笔记本/耳机/钥匙/钱包/键盘×2/鼠标），检测 8.08s，总 9.70s，质量 usable（过曝 1.9%）。
- 真机页面：通过 `adb reverse tcp:8766` 打开 `http://127.0.0.1:8766/mobile`；安全上下文、时钟差 0s、设备登记成功；
  **真机暂停/恢复 PASS**；**真机页面“上传到 Findy”按钮 PASS**（capture #2：1200×1600/231KB、6 检测、6.83s）。
- 后端 `load_image` 增加 EXIF Orientation 纠正（手机照片常见旋转）；真机样张 orientation=1，无额外旋转。
- 隐私：未装 App/未 Root/未恢复出厂；未读相册/文件/通知/通讯录；浏览器相机权限仅用于拍摄；原始照片与截图只在 `.tmp_store/android_device/`。
- 证据：`docs/evidence/android_real_20261117.json`、`docs/audit/android_real_20261117.md`。
- NOT VERIFIED：ESP32 vs Android **严格同角度**对照（已做同桌面、1 分钟内近同时对照：ESP32 5 检测/32.2s vs Android 7 检测/8.22s；机位不同）、前置分辨率/传感器型号、后台采集、长期日常使用影响。
- 测试：全量 246 passed；模拟手机页面 19/19；分支 `dev/esp32-mainline`，未 push。

## 10. 2026-11-17 增量：位置记忆 / 用户日志 / 备份 / Android / VLM

### 已完成（代码+测试）
- **位置学习 FIFO 存储（阶段 B）**：`position_samples`、`memory_storage_config`；额度用户可设（默认 256MB，实测单样本 ≈7KB）；FIFO 只淘汰未保护样本及 `data/memory_fifo/` 下自有 ROI 副本；单条超额保留并报 over_quota；统计基于当前保留样本。测试 7 项。
- **长期移动事件（阶段 C）**：`memory_events`；仅 matched/new/用户确认写入；同位置/时间异常不建卡；`gap_days = 本次移动 - 上次移动`（300 天示例可配置）；`dedupe_key` 幂等；dismiss/seen；日志明确关联 vs 时间接近（明确标注不确定）。测试 7 项。
- **用户日志（阶段 E 后端）**：`user_logs` 文字/图片/编辑/软删除/硬删除；绝对路径不暴露；FIFO 永不清理。测试 6 项。
- **API**：`/api/memory/storage`、`/api/memory/events(/long-term)`、`/api/memory/stats`、`/api/objects/{id}/logs` CRUD；物品详情含 move_events/logs/memory_stats。API 测试 4 项。
- **网页**：首页长期记忆卡片、物品详情位置变化+用户日志（创建/编辑/删除）、`/settings` 存储设置页、物品库“登记一件物品”（名称/类别/描述/照片）、本地备份按钮；浏览器验收 42/42 PASS（隔离实例；截图 `docs/evidence/memory/`）。
- **Android 手机采集端（2026-11-17 新增）**：`/mobile` 浏览器采集页（系统相机/相册、压缩、客户端质量检查、手动上传、暂停/恢复/退出），
  统一 `POST /api/observe` 支持 `source_type=android` + `device_id`，`captures.device_id` 入库；网页来源徽标“手机”；
  本地 `devices` 登记清单（仅登记、非认证）。3+3 项测试 + 19/19 模拟手机页面验收；
  **真机 HONOR HJC-AN90 / Android 10 实拍与上传 PASS（2026-11-17 15:07）**；后台/定时采集未实现，不伪造。
  设计见 `docs/design/android_capture.md`；真机记录见 `docs/audit/android_real_20261117.md`。
- **本地备份**：`findy/backup.py`（SQLite 在线备份 + 用户日志/建档照片/位置样本；manifest+sha256；恢复前安全备份；CLI create/list/verify/restore）；`POST /api/backup`、`GET /api/backup/list`；测试 5 项；文档 `docs/design/backup_restore.md`。
- **VLM Adapter（阶段 D）**：`findy/vlm/` 4 家 Provider + 统一 JSON schema/校验/重试/预算；离线测试 32 项（含 pair 3 项）；多图 pair（`image_bytes_b` + `pair_benchmark.py`）已离线实现；benchmark/pair dry-run 不发请求。真实 API **NOT VERIFIED（无 Key/充值/图像上传授权）**。
- **迁移**：旧库副本 v2→v5 实测通过，旧数据保留；回滚=恢复备份。
- 文档：`docs/design/position_memory.md`、`docs/audit/position_memory_impl.md`、`docs/audit/memory_web_ui.md`、`docs/design/vlm_provider_adapter.md`、`docs/benchmarks/vlm_benchmark_report.md`。

### 未完成 / 下一步（按优先级）
1. **Android 真机剩余项**：真机已确认 HJC-AN90/Android 10，拍摄+上传+暂停恢复 PASS；仍待 ESP32 同条件对照（测试时 ESP32 离线）、真机页面“上传”按钮链路、前置分辨率、后台采集。
2. **真实 ESP32 长稳/断网/云端**：已有 10 分钟 soak/重启证据；下一步 30–60 分钟长稳、Wi‑Fi 重连、cloud 真机链路。
3. **同一物品重复建档缺陷**：小目标保护已把部分 new 转为 pending；仍需 GT/会话级关联，不能用回放调参。
4. **真实 VLM Benchmark 阻塞**：需 API Key、充值、**独立图像上传授权**；无 Key 前不产生真实延迟/费用/质量数字。
5. **人工 GT**：0 张 verified；检测/身份精度只能 NOT VERIFIED。
6. 网页 IA 重构、日志云同步。

### 本轮验证命令
```powershell
cd D:\Findyy
.\.venv314\Scripts\python.exe -m pytest tests -q                 # 223 passed
.\.venv314\Scripts\python.exe -m pytest cloud/tests -q           # 41 passed
.\.venv314\Scripts\python.exe -X utf8 tools\measure_memory_sizes.py --db data\findy.sqlite
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --dry-run
# 浏览器：见 docs/audit/memory_web_ui.md §6（隔离 8770；38/38 PASS）
# 迁移：见 docs/audit/position_memory_impl.md §4（副本验证，不动 data/findy.sqlite）
```
