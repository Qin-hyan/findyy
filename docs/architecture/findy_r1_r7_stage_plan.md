# Findy R1–R7 阶段实施计划

> 版本 v1.0（2026-11-27）｜基线：v8 工作区（`findy/refactor/**`）+ Pi5 8GB + AI Kit(Hailo-8L 13TOPS)
> 本文只做计划与验收定义，**不含代码变更**；结论均带证据 `相对路径:行号`。

## 0. 定位与证据约定

**与既有文档关系**：本文是 `docs/architecture/findy_pi5_desktop_migration_audit.md`（下称"审计"）§16/§17 的可执行细化。审计 §16 中 `R4=数据迁移`、`R5=身份升级`，本文按用户给定编号 **`R4=Identity 升级`、`R5=数据迁移`**（对象不变、次序互换，排期以本文为准）。
**红线冲突**：`docs/long_term_roadmap.md:140,142-144` 与 `AGENTS.md:23` 仍写"树莓派冻结"，与本文主线直接冲突 → §2.1 `BLOCKED`。
**标记**：`[C]` 代码事实｜`[R]` 只读实测｜`[A]` 引用审计数据｜`[V]` 厂商文档；`NOT VERIFIED` 需真机｜`AWAITING USER INPUT` 缺输入｜`BLOCKED` 硬阻塞。

### 0.1 基线核对（本轮逐条核实）

| 事实 | 结论 | 证据 |
|---|---|---|
| v8 业务链存在但未提交 Git | ✅ 分支 `feature/product-identity-autonomy`；11 个测试文件未跟踪（含 `test_motion_detector.py`、`test_cadence_scheduler.py`） | `[R] git status/ls-files`；`findy/refactor/*` |
| 采集仅 Windows | ✅ ffmpeg dshow + OpenCV daemon | `findy/camera.py:41,71,215,296,324`；`findy/sources.py:270` |
| Pi 采集层不存在 | ✅ 全仓无 `picamera/libcamera/CSI/MIPI/v4l2` 有效命中（仅 `calcsize` 误命中） | `[C]` grep |
| 160×90 帧差 + 阈值 22 / score≥0.002 | ✅ **在 daemon 而非 pipeline** | `tools/camera_daemon.py:57,58,134-138,162-164,172` |
| 三档节拍（night/day/motion-burst） | ✅ 自适应 cadence | `findy/refactor/pipeline.py:283-302,383-445`；`findy/config.py:100-103` |
| 无参考帧 / 无事件表 / 无 before-after | ✅ 43 表中无 `change_events`/`reference_frames` | `findy/schema.sql`（43×CREATE TABLE）；`findy/db.py:145` |
| 双图 VLM 能力存在但未接入 | ✅ 生产链路只传单图 | `findy/vlm/providers.py:73-93,154-155,576-586`；`findy/refactor/vision.py:136-142` |
| 43 表 / `user_version=8` / 120.58MiB | ✅ 126,435,328 B | `[R]` 文件大小；`findy/db.py:64,145` |
| 媒体 3.9GB / 5,944 张未打码原图 / 3,839 条绝对路径 | ✅ originals 实测 5,944 文件 / 511.1MB | `[R] data/originals`；`[A]` 审计 §13.1 |
| 381 可收集 / 286 在 Git；采集/变化检测/Pi 零测试 | `[A]` 审计 §4.3；本轮静态：50 测试文件、39 个在 Git，变化检测仅 2 个未提交测试 | `[R] git ls-files tests` |
| CSI 不能用 `cv2.VideoCapture` | `[V]` Bookworm libcamera 不暴露 V4L2；Pi 实机 `NOT VERIFIED` | 审计 §7.2 |

---

## 1. 阶段总览

```mermaid
graph TB
    R0["R0 基线固化<br/>提交 v8 / tag / 备份 / 冻结 legacy 入口"]
    R1["R1 Pi5 运行时 + 采集层<br/>Picamera2 / V4L2 / systemd / 标定"]
    R2["R2 混合变化检测<br/>GT 回放 + 扫参 + 在线 1fps"]
    R2B["R2b 事件确认层<br/>去重 / 合并 / 冷却"]
    R3["R3 before/after 关键帧<br/>隐私顺序 / 双图 VLM / 上传契约"]
    R4["R4 Identity 升级<br/>外观向量 + 位置字段 + 可见性"]
    R5["R5 数据迁移<br/>冻结 / 备份 / 路径重写 / 校验"]
    R6["R6 Tauri 桌面端（方案 A 直连）"]
    R7["R7 长稳 + 端到端验收<br/>24h soak / 断电 / 断网 / 磁盘满"]
    R0 --> R1 --> R2 --> R2B --> R3 --> R4 --> R7
    R0 --> R5 --> R7
    R1 --> R6 --> R7
    R2 --> R4
```

**关键路径**：`R0 → R1 → R2 → R2b → R3 → R4 → R7`（不可压缩）。
**可并行**：R2 的录制/GT 标注可在 PC 先行（阈值最终必须 Pi 复测）；R5 只依赖 R0，可与 R2–R4 并行但须在 R7 前完成；R6 只依赖 R1，可与 R3/R4 并行。

| 阶段 | 内容 | 人日 | 累计 |
|---|---|---|---|
| R0 | 基线固化 | 1–2 | 1–2 |
| R1 | Pi5 运行时 + 采集层 | 6–10 | 7–12 |
| R2 | 混合变化检测（含 GT） | 12–18 | 19–30 |
| R3 | 事件层 + 双关键帧 + 隐私 + 上传 | 9–14 | 28–44 |
| R4 | Identity 升级 | 8–12 | 36–56 |
| R5 | 数据迁移 | 5–8 | 41–64 |
| R6 | Tauri 桌面端 | 8–13 | 49–77 |
| R7 | 长稳 + 发布验收 | 6–10 | **55–87** |

**估算假设**：1 人日=6h 有效；用户提供 Pi 实机/桌面素材/GT/局域网；不含采购与审批等待；复用现有 v8 业务链与静态前端；Pi 端不接 NPU（Hailo 推迟 v2）。

---

## 2. R1：Pi5 运行时与采集层

### 2.1 前置条件

| 项 | 要求 | 状态 |
|---|---|---|
| 解除树莓派冻结令 | 需用户书面解除并同步更新 `AGENTS.md:23` | **BLOCKED** |
| Pi5 8GB + AI Kit + NoIR V2(IMX219) + 1080P USB | 需 `cat /proc/device-tree/model`、`lspci` 确认 Hailo-8L 13TOPS | AWAITING USER INPUT |
| 允许重装系统/改 `config.txt`/apt 安装 | 需登录 Pi 授权 | AWAITING USER INPUT |
| 存储介质 + 局域网 | SD 卡 vs USB SSD（AI Kit 占唯一 M.2 → 只能外接）；固定 IP 或 mDNS | AWAITING USER INPUT |

### 2.2 实施内容

1. **运行时基线**：Raspberry Pi OS 64-bit；Python 3.11/3.13（**不得 3.14**，开发机 `.venv314` 轮子风险见审计 §7.3）；`requirements.txt` 冻结为 `requirements-pi.txt`。
2. **新增 `Picamera2Source`**：实现既有 `Frame/CaptureMeta` 契约（`findy/sources.py:32-56`），`picamera2` 抓 RGB → JPEG；`capture()/probe()/motion()` 对齐 `Esp32Source`（`findy/sources.py:66-148`）与 `WebcamSource`（`findy/sources.py:270`）。
3. **新增 `V4L2Source`**：USB UVC 走 `cv2.VideoCapture(index, cv2.CAP_V4L2)`，含重连与帧陈旧检测；不复制 dshow 分支。
4. **注册配置**：`CaptureConfig.source`（`findy/config.py:106-119`）加 `picam`/`v4l2`；**必须同步** `source_kind` 枚举（`findy/refactor/capture.py:70-72`）与 `findy/privacy.py:375` 判别，否则判 `unknown` 致隐私策略错配。
5. **服务化与标定**：systemd unit（`WorkingDirectory=/opt/findy`，多处依赖 CWD）、`TZ=Asia/Shanghai` 与 `config/findy.yaml:7` 一致、`RuntimeWatchdogSec`；`tools/pi_calibrate.py` 输出解码/缩放/帧差/隐私/温度实测；`tests/test_pi_sources.py` 用假 frame 工厂（不依赖硬件）。

### 2.3 关键文件路径

修改 `findy/sources.py`、`findy/config.py`、`config/findy.yaml`；新增 `findy/edge/{__init__,picamera_source,v4l2_source}.py`、`deploy/findy.service`、`tools/pi_calibrate.py`、`tests/test_pi_sources.py`、`requirements-pi.txt`；只读参考（不迁移）`findy/camera.py`、`tools/camera_daemon.py`。

### 2.4 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| CSI 无法用 `cv2.VideoCapture`（`[V]`） | 首日 `rpicam-hello --list-cameras` + `VideoCapture(0).isOpened()`，预期 False | 直接上 Picamera2，cv2 仅做 numpy 后处理 |
| CSI+USB 双摄并存无保证（`NOT VERIFIED`） | 两路同开 30min 统计丢帧/崩溃 | 一期单摄，USB 作回退；双摄列为可选 |
| Pi 依赖装不上（onnxruntime/opencv）+ 温度降频 | 干净镜像装依赖；每 60s 记 `vcgencmd measure_temp/get_throttled` | 锁 3.11/3.13；主动散热 + 限并发；>80°C 告警 |

### 2.5 工作量估计

**6–10 人日**（系统 1d、两路 Source 2–3d、配置/服务化 1d、标定报告 1.5d、测试 1d、真机损耗 1.5d）。双摄必须支持则 +2d。

### 2.6 验收指标

| 指标 | 怎么测 | 测多少 | 通过阈值 | 不通过怎么办 |
|---|---|---|---|---|
| CSI 取帧 | 新 Source `capture()` 返回合法 JPEG | 连续 200 帧 | 200/200 合法 | 退回 USB 单摄做 R2，CSI 单独排障 |
| 连续稳定性 | 30min 连续抓取，记录间隔/失败数 | ≥1,800 帧 | 丢帧率 <1%，无进程退出 | 降至 720p 重测；仍失败查供电（27W PD） |
| 单帧耗时 | `pi_calibrate.py` 重复 300 次取 P50/P95 | 300 次 | 解码+缩放+帧差 P95 ≤45ms | 降分辨率/采样率；见 §4.4 降级 |
| 闭环入库 | 抓帧→隐私→质量→落盘→DB | 100 帧 | 100/100 `privacy_status='passed'` | 按 `processing_error` 分类修 |
| 资源水位 | 每 60s 采样 RSS/CPU | 30min | RSS<1.2GB，单核<60% | 关超分（`config/findy.yaml:69`）、限并发 |

### 2.7 失败/回滚

失败判据：任一硬失败且 3 天内无解 → 停止推进 R2 在线部分。回滚：停 systemd → `git checkout -- findy/sources.py findy/config.py config/findy.yaml`，删除 `findy/edge/` 即回到 Windows-only；**不动 DB**。R1 只新增 `captures` 行，污染可按 `camera_id` 过滤清理（需用户批准）。

### 2.8 交付物

`findy/edge/` 两路 Source + 单测、`requirements-pi.txt`、`deploy/findy.service`、`docs/audit/r1_pi_baseline.md`（含原始命令输出）、`data/pi_calibration_*.json`。

---

## 3. R2：混合变化检测（漏检优先）

### 3.1 前置条件

| 项 | 要求 | 状态 |
|---|---|---|
| **真实复杂桌面连续视频** | ≥3 段×5min、1080p、真实物品/光照/抖动；**无此素材 R2 不得判 PASS** | AWAITING USER INPUT |
| 真实桌面基准照片 | 10–20 张，覆盖不同光照/遮挡 | AWAITING USER INPUT |
| GT 标注 + 阈值确认 | 逐事件 `(t, 类型, item, bbox)`，预计 300–600 事件；§3.6 矩阵阈值需确认 | AWAITING USER INPUT |
| R1 完成 | 采集层可用 | 依赖 |

### 3.2 实施内容

1. **录制与回放**：`tools/record_desk_session.py`（本地录帧到 `data/gt_sessions/`，不上传）；回放复用 `findy/sources.py` replay 路径，保证同一算法在 PC 与 Pi 可复现（M8 要求）。
2. **分层检测（全部 1fps，不追求高帧率）**：L0 抖动补偿 `cv2.phaseCorrelate`（160×90 float32，<1ms，审计 §7.4）｜L1 多尺度分块帧差（480×270 上 2×2/3×3，**小区域保护**：单块变化 ≥ 该块 0.15% 即保留）｜L2 局部 SSIM 压制亮度漂移｜L3 pHash（32×32 DCT）做事件去重与参考帧候选｜L4 光照判别（均值/方差突变+直方图位移）→ 标 `lighting` 不上传｜L5 动态区掩码（5–10 帧运动热力图）→ 易动区置信度打折。
3. **综合评分**：`score = w1*area + w2*(1-SSIM) + w3*pHash_dist + w4*region_prior - w5*motion_heat + w6*edge_energy`；权重与阈值全落 `config/change_detection.yaml`，**不硬编码**。
4. **事件状态机（R2b）**：`SUSPECT` 需连续 2 帧（间隔 1s）达标才 `CONFIRMED` —— 兼顾"漏检代价 > API 成本"与"必须有去重"。

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> SUSPECT: score >= t_suspect
    SUSPECT --> IDLE: 2 帧内回落
    SUSPECT --> CONFIRMED: 连续 2 帧达标 且 非光照/非抖动
    CONFIRMED --> EMITTED: before/after 关键帧齐备
    CONFIRMED --> DROPPED: 隐私复核失败 (fail-closed)
    EMITTED --> COOLING: 写入 change_events
    COOLING --> IDLE: 冷却到期 (region 10min / 全图 60s)
```

5. **标定工具**：`tools/sweep_change_params.py` 网格扫参 → ROC/PR + 失败样本清单；`tools/eval_change_gt.py` 出指标报告。

### 3.3 关键文件路径

新增 `findy/edge/{change_detector,event_state}.py`、`config/change_detection.yaml`、`tools/{record_desk_session,sweep_change_params,eval_change_gt}.py`、`tests/{test_change_detector,test_event_state}.py`；修改 `findy/refactor/pipeline.py:304-323,383-445`（接入 L0–L5，替换现有 `_probe_motion` 仅取 `motion.score` 的用法）；只读参考 `tools/camera_daemon.py:115-182`（现有算法基线，作 A/B 对照）。

### 3.4 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| 小物品漏检 | GT 小物品子集单独统计 Recall | 小区域保护 + 分块；对该类降阈值并接受更高 FPR |
| 光照/线缆误报泛滥 | 干扰集 FPR/h、L4 命中数 | 光照前置判别 + 冷却 15min + 参考帧光照稳定后才更新；易动区合并 |
| 抖动被当作变化 | 静置 10min score 分布（应≈0） | phaseCorrelate 平移补偿后再差分 |
| 阈值只在 PC 标定而 Pi 漂移 | 同 GT 两端比对事件集合 | M8 硬性一致性（否则 R2 不 PASS） |

### 3.5 工作量估计

**12–18 人日**（录制+GT 3–4d（用户配合占半）、L0–L5 4–6d、状态机 1d、扫参与报告 2–3d、Pi 复测 1–2d、测试 1d）。

### 3.6 验收矩阵（每项阈值"待用户确认"）

> `Recall`=真事件检出率；`FPR/h`=每小时误报；M8 为一致性闸门。全部基于 §3.1 真实视频 + GT。

| # | 场景 | 指标 | 怎么测 | 建议阈值（待用户确认） | 不通过怎么办 |
|---|---|---|---|---|---|
| M1 | 小物品（<1.5% 画面） | Recall | GT 小物品子集 ≥80 事件 | ≥90%（漏检代价高） | 开小区域保护、降阈值；FPR 超则加确认帧数 |
| M2 | 遮挡揭示 | 揭示事件 Recall | ≥40 事件 | ≥95%，且"揭示"必须单独成事件 | 加遮挡前后参考帧差异；不允许被"遮挡"吞掉 |
| M3 | 线缆摆动 | FPR/h | ≥30min 仅线缆动 | ≤1 次/h | 上调易动区面积阈值 + 该区合并冷却 |
| M4 | 光照（开/关灯、窗帘） | 光照误报 | 20 次扰动 | 真实事件误报 0；光照事件标 `lighting` 不上传 | 提 L4 权重；光照后强制刷新参考帧 |
| M5 | 抖动（碰桌/风扇） | 静置误报 | 静置 30min | ≤1 次/h 且无 VLM 调用 | 收紧平移阈值；SUSPECT 需 2 帧 |
| M6 | 相似物品（同款杯/笔） | 位置变化 Recall + 混淆率 | ≥40 事件 | Recall ≥90%；错记同一物品 ≤10% | 必须产出 `uncertain` 交 R4，不得硬判 |
| M7 | 密集堆叠 | Recall + 合并错误率 | ≥40 事件 | Recall ≥85%；多物品误合并 ≤15% | 细化分块；bbox 合并加连通域个数判据 |
| M8 | **一致性** | PC vs Pi 事件差异 | 同 GT 各 1 次 | 事件数差 ≤5%，Recall 差 ≤2pt | 排查环境差异；不通过则 R2 不 PASS |

**其他硬指标**：全体 Recall ≥95%、FPR ≤5/h、1fps 分析单核 ≤10%、每事件必带 `evidence_json`（各层分值），否则视为不可审计。

### 3.7 失败/回滚

失败判据：M8 或 M1/M2 不达标 → 不进入 R3，继续扫参，**不得"先上线再调"**。回滚：`config/change_detection.yaml` 切 `legacy_motion`（等价 `tools/camera_daemon.py` 阈值 22/0.002 行为）；代码 `git revert` 检测器接入；R3 未上线时事件表可整表清空。数据影响：仅新增 `data/gt_sessions/`（本地视频，保留期需用户同意）。

### 3.8 交付物

`change_detector.py`/`event_state.py` + 双测、`config/change_detection.yaml` 基线、`docs/benchmarks/change_detection_<date>.md`（ROC/PR + 失败样本）、GT 集清单与录制脚本、`docs/audit/r2_acceptance.md`（M1–M8 逐项判定）。

---

## 4. R3：before/after 双关键帧 + 隐私链路 + 上传契约

### 4.1 前置条件

| 项 | 要求 | 状态 |
|---|---|---|
| R2 达标 | Recall/FPR 双达标 | 依赖 |
| VLM provider + Key + 日预算上限 | `findy/vlm/providers.py` 已支持 4 家 | AWAITING USER INPUT |
| 上传默认关闭 + 关键帧保留期 | 配对时显式开启（审计 Q8）；建议 30 天 | AWAITING USER INPUT |
| 新增表 + `user_version 8→9` | `change_events`/`reference_frames`（审计 Q9） | AWAITING USER INPUT |
| 历史原图处置 | 5,944 张未打码原图：删除/加密归档 | **BLOCKED**（合规） |

### 4.2 实施内容

**① 数据模型**（`findy/schema.sql` 追加，`findy/db.py:145` 升 v9）
`change_events`：`event_uid, camera_id, started_at_utc, confirmed_at_utc, kind(small_object|reveal|move|appear|disappear|lighting), score, score_json, region_key, before_keyframe_id, after_keyframe_id, dedupe_key UNIQUE, state, upload_state, cooldown_until_utc`；`reference_frames`：`id, camera_id, region_key, frame_path, phash, captured_at_utc, is_stable, superseded_by`；`keyframes`：`id, event_uid, role(before|after), path, sha256, width, height, privacy_status, created_at_utc`。

**② 关键帧选择（规则触发，不靠猜）**：`after` = `CONFIRMED` 时刻最新帧且与前一帧 `score<低阈值`（确认稳定）；`before` = 向历史回溯，取同时满足 pHash 距离 ≥ 事件阈值、已过隐私门、时间差 ≤ `lookback_seconds`（默认 120s）的帧，找不到则退化为该 `region_key` 最近稳定参考帧。两帧裁到 bbox 外扩 15%（不传整桌图，复用 `findy/refactor/observations.py:50-68`，JPEG q=90），路径 `data/keyframes/<yyyy>/<mm>/<dd>/<event_uid>_{before,after}.jpg`，**不写 originals 目录**。

**③ 隐私顺序（fail-closed，顺序不可交换）**

```
raw frame (仅 RAM)
 → [可选] retain_original 落盘原图（默认关闭；当前 store_original=true 与 retain_original=false 并存 = 隐私债：findy/config.py:143-145）
 → privacy.process(fail_closed)              # findy/privacy.py:359-418
 → 未通过：纯黑替换 + 事件标 privacy_failed + 禁止上传/禁止落未打码图   # findy/refactor/capture.py:112-113
 → 质量门控                                   # findy/refactor/capture.py:115-122
 → 关键帧裁剪 + verify_enhanced 二次复核       # findy/refactor/capture.py:246-249
 → sha256 + 写 keyframes 表
 → 上传调度（仅 privacy_status='passed' 且 upload_authorized）
```
**硬规则**：未经 `verify_enhanced` 的裁剪图**永不**进上传队列；任一步失败 → 该事件上传 `BLOCKED`，但事件本地保留可查。

**④ 上传契约**：请求 `{event_uid, dedupe_key, kind, region_key, before:{sha256}, after:{sha256}, prompt_version:"vlm_pair/1", image_bytes_b}` → `VlmRequest(image_bytes, image_bytes_b, prompt=VLM_PAIR_PROMPT)`（`findy/vlm/providers.py:73-93,154-155`）。双图必须在**同一 user message**（`findy/vlm/providers.py:576-586` 已实现），禁止拆成两次单图调用。返回 schema 含 `same_object/position_changed/uncertainty/evidence_level` 等；`schema_valid=False` 时**不得**落默认值（沿用 `findy/refactor/vision.py:160-200` 语义）。失败保留关键帧 24h，指数退避 3 次（1min/5min/30min）。

**⑤ 幂等 / 去重 / 冷却（三件事分开做）**

| 机制 | 键 | 作用域 | 语义 |
|---|---|---|---|
| 幂等 | `dedupe_key UNIQUE` = `camera_id+region_key+kind+floor(started_at/cooldown)` | 写入 | 重复写入 no-op，不产生第二条事件 |
| 上传幂等 | `vision_jobs` 现有 `INSERT OR IGNORE ... WHERE capture_id`（`findy/refactor/store.py:567-571`）扩为按 `event_uid` 唯一 | 上传 | 同事件最多一次云调用 |
| 去重 | 事件级 pHash 距离 < `dedupe_phash_max`（建议 6/64）且同时间窗 → 合并并累加 `evidence_count` | 事件生成 | 抑制"同一变化反复报" |
| 冷却 | `cooldown_until_utc`：同 `region_key` 10min、全图 60s | 事件生成 | 抑制线缆/风扇高频误报 |

> 落地原则：**漏检代价 > API 成本**（SUSPECT→CONFIRMED 只需 2 帧、小物品阈值更宽松），但必须有上述四层抑制，否则被误报淹没。

### 4.3 关键文件路径

修改 `findy/schema.sql`、`findy/db.py:145`、`findy/refactor/capture.py`、`findy/refactor/pipeline.py:45-91`、`findy/refactor/vision.py:96-142`（新增 pair 分支）；新增 `findy/edge/{event_manager,keyframe_selector,upload_scheduler}.py`、`tests/{test_change_events,test_keyframe_privacy_order,test_upload_idempotency}.py`；不改 `findy/vlm/providers.py`、`findy/privacy.py`。

### 4.4 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| 隐私顺序被破坏（裁剪图绕过复核） | 单测：构造 verify 失败帧，断言上传队列空 + 无未打码文件 | 上传入口单点收敛 + 评审 checklist |
| before/after 语义错（before 实为 after） | GT 抽查 30 事件人工判定 | before 必须满足 pHash 距离阈值，不满足则不传（宁缺勿错） |
| 云成本失控 + 断网恢复上传风暴 | 每日 `vision_jobs` 成本汇总 vs 预算；断网 1h 恢复后统计瞬时 QPS | 日预算硬闸（`findy/vlm/providers.py:120-137` 已有 `BudgetExceededError`）+ 冷却 + 补传限速 ≤1 req/5s |

### 4.5 工作量估计

**9–14 人日**（schema+迁移 2d、关键帧选择 2d、隐私链路改造 1.5d、上传/幂等/去重 3d、测试 2d、联调 1.5d）。

### 4.6 验收指标

| 指标 | 怎么测 | 测多少 | 通过阈值 | 不通过怎么办 |
|---|---|---|---|---|
| 事件完备性 | 逐事件查双帧存在且 `privacy_status='passed'` | 全部（≥200 事件） | 100% 双帧齐全 | 缺帧事件标 `degraded` 禁传；查 selector 回溯 |
| 隐私零泄漏 | 静态扫描上传入口 + 像素检查人脸/屏幕区均值≈0 + 未授权时无云请求 | 200 张 + 50 次未授权调用 | 泄漏 0 处；未授权上传 0 次 | 立即停用上传；按 §4.2③ 逐跳复排 |
| 幂等 | 同 `dedupe_key` 重复写入/调度 10 次 | 20 事件×10 次 | 事件数不增，云调用=1 | 查唯一索引（`PRAGMA index_list`） |
| 去重与冷却 | 线缆摆动 30min + 单物品反复移动 | 2 组 | 线缆 ≤1 事件/h；移动合并后 ≤3 条 | 调 `dedupe_phash_max`/冷却；极端回退"仅事件不传" |
| 上传降幅 | 对比历史每帧上传基线（228 次/13.5h ≈17/h） | 24h | 云调用 ≤2/h 且 Recall 不降 | 降幅不足收紧冷却；Recall 降则先查 R2 |
| schema 合法率 | `vision_results.schema_valid` 统计 | ≥100 次双图 | ≥95% | 回退 prompt 版本；加 JSON 修复重试 1 次 |

### 4.7 失败/回滚

失败判据：隐私或幂等任一硬失败 → **立即关闭云上传**（`v2_cloud_upload_authorized=false`），降级为纯本地事件记录。回滚：`user_version` 不做 down migration → R3 上线前必须建 DB 快照；回滚 = 恢复快照 + `git revert` schema 提交；上传通道用配置开关即时关闭。数据影响：仅新增 3 表；回滚快照期间事件丢失（派生数据，可接受）。

### 4.8 交付物

schema v9 + 三张新表、`event_manager/keyframe_selector/upload_scheduler`、隐私顺序单测与审计记录、`docs/design/change_event_upload_contract.md`、`docs/audit/r3_acceptance.md`（含 200 事件隐私像素抽查）。

---

## 5. R4：Identity 升级（准入门槛优先）

### 5.1 核心原则

> **先有外观向量与标定数据，才允许改线上评分。** 门槛未满足前只允许"加字段、加旁路统计"，**不允许**改 `_score` 权重与自动关联条件。

### 5.2 前置条件（准入门槛，任一未满足即不得开工）

| # | 门槛 | 量化标准 | 状态 |
|---|---|---|---|
| G1 | 关键帧事件流可用 | R3 通过，≥200 事件带 before/after | 依赖 R3 |
| G2 | 外观向量通道就绪 | 同 crop 重复 10 次余弦相似度 ≥0.999 | 待建 |
| G3 | 标定数据集 | ≥300 对（同物品跨时间/光照 vs 不同物品），人工 `same/different` | AWAITING USER INPUT |
| G4 | 基线可复现 | 现行 v8 公式在 G3 上跑出基线 P/R（当前无此数据） | 待建 |
| G5 | 用户授权 | 接受"为 Identity 补实例外观向量"（推翻 v8 约束，审计 Q10） | AWAITING USER INPUT |
| G6 | 位置字段语义 | `last_seen_position`（真实）与 `estimated_position`（预测）严格分离 | 需用户确认 |

### 5.3 实施内容

1. **现状留证**：记录 v8 打分 `0.35*text+0.25*color+0.15*region+0.10*same_camera+0.10*iou+0.05*time`（`findy/refactor/identity.py:152-159`）与自动关联条件（`findy/refactor/identity.py:240-247`，含 `v2_auto_link_threshold`/`margin`）作为 A/B 基线。
2. **外观向量旁路（不改评分）**：新增 `appearance_vectors`（`object_uid, vector BLOB, model_id, dim, computed_at_utc`）；只对关键帧计算；`model_id` 参与唯一性，换模型整表重算而非混用（同 `docs/research/B_retrieval_storage_query.md:316`）。
3. **影子评分**：新分数只写 `identity_events.payload` 与独立表，**不改变任何 ACTIVE 链接**；跑 ≥2 周真实数据。
4. **灰度切换**：影子期后于 G3 集 + 真实事件对比 P/R，达标才以 `identity.score_version=v9` 灰度开启，保留一句话回退。
5. **可见性三态**：`visible/occluded/removed` 由 R2 事件驱动（`reveal`→`visible`）；遮挡重现优先恢复原 `object_uid` 而非新建档案。
6. **位置模型**：`last_seen_position` 仅由真实观测更新；`estimated_position` 由移动事件外推，**写不同字段**，前端必须标"预测"。

### 5.4 不允许直接重写 Identity Engine 的边界

| 禁止 | 原因 |
|---|---|
| 改 `_score()` 权重或加新特征进线上打分 | 无标定数据调权 = 拿用户记忆做实验 |
| 改 `auto_link_threshold`/`margin` 去"减少积压" | 直接造成跨物品错配（审计 §4.2：0.70 时 FAR≈16.7%） |
| 用预测位置写回 `last_seen_position` | 破坏真实/预测分离，记忆自我污染 |
| 批量合并/清理 894 条 `identity_candidates` | 无 GT 的自动合并是身份错乱主因 |
| 改 `identity_status` 状态机语义 | 下游认领/驳回流程依赖（`findy/refactor/api.py:502-575`） |
| 删除/重算历史 `observations.object_uid` | 破坏可回溯；只能新增 `identity_events` |

**允许**：新增表/字段（`_ensure_column` 风格，参 `findy/db.py:81-82`）、影子评分、只读 API、测试。

### 5.5 关键文件路径

修改 `findy/schema.sql`（`appearance_vectors`、`position_estimates`、可见性列）、`findy/db.py:145`（v9→v10）、`findy/refactor/identity.py`（**仅新增影子分支**）、`findy/refactor/memory.py`（位置写入）；新增 `findy/edge/appearance.py`、`tools/{calibrate_identity,build_identity_pairs}.py`、`tests/test_identity_shadow.py`、`docs/benchmarks/identity_v5_calibration.md`；不动 `findy/refactor/api.py` 认领/合并语义与 `findy/refactor/store.py` 既有 SQL 语义。

### 5.6 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| 同款物品身份互换 | G3 同款子集准确率 + 影子分数差分布 | 相似度接近强制 `pending` 交人工，不自动 link |
| 影子评分悄悄影响线上 | 单测：开关 off 时除影子字段外零写入；A/B 链接结果哈希一致 | 影子写独立表/字段 |
| 向量模型/维度不一致致距离无意义 + 旧 observation 无向量冷启动全 pending | 校验 `model_id`+`dim` 不一致拒绝比较；统计有向量覆盖率 | 校验前置、换模型整表重算；分批回填关键帧向量，未覆盖走 v8 老路 |

### 5.7 工作量估计

**8–12 人日**（向量表+回填 2d、影子评分 2d、标定集与工具 2–3d、可见性/位置 2d、测试与报告 2d）。G3 标定集从零标注则 +2d（用户侧）。

### 5.8 验收指标

| 指标 | 怎么测 | 测多少 | 通过阈值 | 不通过怎么办 |
|---|---|---|---|---|
| 影子/线上隔离 | 开关 off 跑 100 事件比对链接结果哈希 | 100 事件 | 0 差异 | 立即下线影子分支 |
| 同款互换 | G3 同款子集 | ≥80 对 | 正确率 ≥90%，或 100% 落 `pending`（错配 0） | 保持 v8 评分，仅上"强制人工确认" |
| 遮挡重现 | 遮挡 ≥3 次后重现 | ≥30 例 | 恢复原 `object_uid` ≥85% | 先修 R2 `reveal` 事件质量 |
| 位置字段分离 | 代码审查 + 单测 | 全量写入点 | 预测永不写 `last_seen_position` | 阻断发布 |
| 积压不恶化 | `pending` 周环比（基线 894 条） | 2 周 | 增幅 ≤10% | 收紧 candidate 阈值，禁止自动合并 |

### 5.9 失败/回滚

`identity.score_version` 配置一键回 v8；新增表保留（不删数据）；影子分支 `git revert`。若已灰度且出现错配：切回 v8 + 对受影响 `object_uid` 打 `needs_review` 事件（不改历史链接）。

### 5.10 交付物

`appearance_vectors`/`position_estimates` + schema v10、影子评分与开关、标定工具与报告、`docs/benchmarks/identity_v5_calibration.md`、`docs/audit/r4_identity_gate.md`（G1–G6 逐条判定）。

---

## 6. R5：数据迁移（冻结→备份→重写→校验→回滚）

### 6.1 前置条件

| 项 | 要求 | 状态 |
|---|---|---|
| R0 完成 | 三份备份可读、sha256 一致 | 依赖 |
| 目标存储 + 停机窗口 | Pi 侧 USB SSD（推荐）或 SD，容量 ≥3.9GB×3；停机 2–4h | AWAITING USER INPUT |
| 历史原图处置 | 5,944 张未打码原图：删除/加密归档 | **BLOCKED**（合规） |
| 迁移后库位置 | 就地覆盖 vs `data/findy_v9.sqlite` | AWAITING USER INPUT |

### 6.2 实施内容

1. **冻结**：停 systemd；`PRAGMA wal_checkpoint(TRUNCATE)`；记录 `user_version`/`journal_mode`/43 表行数快照（`tools/db_snapshot.py`）。
2. **备份三份**：`sqlite3.backup()` 一致性副本（复用 `findy/refactor/migrate.py:26-37` 写法）、媒体 tar、sha256 清单，分别落不同介质。
3. **路径重写**：3,839 条 `D:\...` 绝对路径 + 全部 30,081 条反斜杠路径 → POSIX 相对路径（`<repo>\data\images\...` → `data/images/...`，`\`→`/`）；无法映射者写 `path_rewrite_failures` 并**保留原值**（不猜）。
4. **只改副本**：`copy → rewrite → init_schema() → run_shadow_migration(v8) → 校验 → 原子 rename`（沿用 `findy/refactor/migrate.py:49-77` 幂等机制）。
5. **四类校验**：43 表行数与快照一致（允许新增表）、媒体存在性 100%（白名单 18 条 `objects.cover_path` 断链除外）、`integrity_check`+`foreign_key_check`、随机 200 图尺寸/字节与 DB 记录一致。
6. **媒体搬家 + 回滚演练**：`data/{images,originals,crops,long_observe,keyframes}`；`long_observe` 48,397 文件/1.9GB 单独校验数量与字节；真做一次"还原备份→启服务→采集 10 帧"并记录耗时。

### 6.3 关键文件路径

新增 `tools/{db_snapshot,rewrite_paths,verify_migration}.py`、`docs/design/migration_runbook.md`、`docs/audit/r5_migration_report.md`；修改 `findy/refactor/migrate.py`（仅前置路径重写步骤，不改既有影子迁移语义 `findy/refactor/migrate.py:1-10`）；只读 `findy/db.py:64,145`、`findy/schema.sql`。

### 6.4 质量门槛（全过才算成功）

| 门槛 | 判据 |
|---|---|
| 行数一致 | 42 张表行数完全相同；`captures/observations/detections` 允许因 R1–R3 新增且可追溯 |
| 路径 100% | 除 18 条白名单外所有路径 `Path.exists()` 为真 |
| 完整性 | `integrity_check=ok`、`foreign_key_check` 0 违规 |
| 可写 | 迁移后新采集 10 帧全成功，隐私门正常 |
| 可回滚 | 演练成功且 <30min |
| 隐私 | `data/originals` 未打码原图 = 0（或已加密归档） |

### 6.5 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| 路径重写错误致全断链 | 校验"存在性 100%" | 副本操作 + 失败保留原值 + dry-run 报告先审后执行 |
| 迁移中断留半成品库 | 迁移前后行数快照差异 | 临时库名→rename 原子替换；失败自动还原 |
| 媒体搬家中断（48k 文件） | `rsync --dry-run` 清单 + 数量/字节双校验 | 分批 + 断点续传，校验过才切换 |
| 原图隐私债被搬上 Pi + WAL 未 checkpoint 致副本不一致 | 计数扫描 `data/originals`；备份后 `integrity_check` | 迁移前先处置原图；先 checkpoint 且用 `sqlite3.backup()` 而非文件拷贝 |

### 6.6 工作量估计

**5–8 人日**（快照/备份 1d、路径重写+校验 2–3d、媒体搬家 1d、回滚演练 0.5d、报告 1d），不含等待用户决策。

### 6.7 验收指标

| 指标 | 怎么测 | 测多少 | 通过阈值 | 不通过怎么办 |
|---|---|---|---|---|
| 行数一致 | `db_snapshot.py` 前后对比 | 43 表 | 差异仅限预期新增 | 停止替换，副本重做 |
| 媒体可达 | `verify_migration.py` 遍历全部路径 | ≈30k 路径/6.5 万文件 | 白名单外 0 缺失 | 改规则重跑（副本可重复） |
| 完整性 | `integrity_check`/`foreign_key_check` | 1 次 | `ok`/0 违规 | 用备份重来，不得"修数据" |
| 抽样一致 | 随机 200 图尺寸/字节 vs DB | 200 | 200/200 | 定位媒体错搬 |
| 迁移后可运行 | 新库跑 10 帧采集 + 1 次查询 | 10 帧+1 查询 | 全成功无 5xx | 回滚并保留现场 |

### 6.8 失败/回滚

`mv findy_v9.sqlite findy_v9.failed.sqlite && cp backup/findy_pre_v9.sqlite data/findy.sqlite`；媒体目录切回旧链接。备份保留 2 周（审计 §16）；`migration_runs` 状态置 `failed` 并附错误。

### 6.9 交付物

三个迁移工具、`migration_runbook.md`、`r5_migration_report.md`（四类校验原始输出 + 回滚演练记录）、三份备份 sha256 清单。

---

## 7. R6：Tauri 2 桌面端（方案 A 首选）

### 7.1 方案选择

| 方案 | 描述 | 工作量 | 结论 |
|---|---|---|---|
| **A（首选）** | Tauri 壳 + `WebviewWindow` 加载 `http://<pi>:8765/`；桌面端只做窗口/托盘/发现/鉴权/通知 | 8–13d | ✅ 一期 |
| B | 前端打进安装包 + 远程 API | +4–6d | 二期视离线需求 |

**前端复用率 ≈100%**：静态站 11 个页面（`web/*.html`）+ `web/static/app.js`(195KB) + `workbench.js`(70KB)，**无构建工具、无 npm 依赖**（`[R]` 全仓仅品牌站有 `package.json`）→ 方案 A 零改造，仅在 `settings.html` 加"设备配对"入口。

### 7.2 前置条件

| 项 | 要求 | 状态 |
|---|---|---|
| R1 完成（Pi HTTP 可达）+ host 改造 | 当前 `config/findy.yaml:8-9` 为 `127.0.0.1:8765`，须改 `0.0.0.0` | 依赖/需改配置 |
| 鉴权方案 | 现无任何 auth（`findy/refactor/api.py` 全部路由无鉴权依赖）→ 局域网暴露=隐私风险 | AWAITING USER INPUT |
| 签名/更新渠道 + mDNS | 是否代码签名、自建更新源、路由器放行 5353/UDP | AWAITING USER INPUT |

### 7.3 实施内容

1. **Tauri 骨架**：`desktop/` 独立目录，Rust 侧仅 `main.rs`+`tray`+`discovery`+`auth`；方案 A 不需要 Node 前端工程。
2. **配对**：Pi 侧 `POST /api/v2/pair/start` 返一次性 6 位码（TTL 5min）+ `POST /api/v2/pair/confirm` 换长期 `device_token`；token 存 OS 凭据库（stronghold/Windows Credential Manager）。
3. **鉴权**：`/api/**` 增加 `Bearer` 中间件，无 token → `401`（当前完全缺失，是**必要新增**）；`/api/v2/health` 保持匿名，只返 `{architecture_version, schema_version}`。
4. **发现三层回退**：mDNS `_findy._tcp.local`（Pi 侧 avahi）→ 二维码（`findy://pair?ip=&code=`）→ 手动 IP，保证路由器重启可恢复。
5. **断连**：`/api/v2/health` 心跳 5s；连续 3 次失败 → 窗口横幅"Pi 离线（采集仍在继续）"+ 托盘变灰 + 60s 指数退避重探；**绝不弹窗阻塞**。
6. **托盘/自启/通知/更新**：托盘菜单（打开/暂停采集/退出）；Windows 启动项自启；系统通知推事件；Tauri updater + 版本协商（`architecture_version` 不匹配提示升级而非白屏）；关闭调试端口、CSP 允许 Pi 源、禁用 `dangerousRemoteDomainIpcAccess`。

### 7.4 关键文件路径

新增 `desktop/src-tauri/{Cargo.toml,tauri.conf.json,src/{main,tray,discovery,auth}.rs}`、`desktop/README.md`、`findy/refactor/api_v2_auth.py`、`tests/test_api_auth.py`；修改 `findy/refactor/api.py`（挂鉴权中间件）、`config/findy.yaml:8-9`（host）、`web/settings.html`（配对入口）；不改 `web/static/*.js`。

### 7.5 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| 无鉴权 + 0.0.0.0 = 局域网任意访问 | 未授权 curl 应 401；端口扫描 | 鉴权与 host 改动**同一次提交**，不可分开上线 |
| Pi IP 变化致失联 | 重启路由器 5 次统计自动恢复率 | mDNS+二维码+手动三层回退 |
| 关闭桌面影响 Pi 采集 | 关闭桌面 30min 对比抓拍数 | 架构上桌面无写依赖；验收硬性项 |
| Tauri 版本/插件不兼容 + 更新把用户锁在旧版 | 干净 Win 机器安装启动；版本不匹配行为测试 | 锁 Tauri 2 小版本 + CI 构建；版本协商 + 明确提示，禁止静默白屏 |

### 7.6 工作量估计

**8–13 人日**（骨架+托盘 2d、配对鉴权 3d、发现/断连 2d、自启/通知/更新 2–3d、打包安装测试 1–2d）。方案 A 较 B 省 4–6d。

### 7.7 验收指标

| 指标 | 怎么测 | 测多少 | 通过阈值 | 不通过怎么办 |
|---|---|---|---|---|
| 安装启动 | 干净 Win11 双击安装→启动→显示 Pi 页面 | 2 台 | 2/2，5min 内可用 | 检查 WebView2 运行时依赖 |
| 鉴权 | 无 token/错 token/过期 token | 各 20 次=60 | 100% 401 且 0 数据泄漏 | 阻断发布（隐私红线） |
| 发现 | 路由器重启 5 次 + Pi IP 变更 3 次 | 8 次 | 自动恢复 ≥7，余下 3 步内手动 | 加强 mDNS 或改固定 IP |
| 断连提示 | 拔网线 10min | 3 轮 | 60s 内出横幅，恢复自动消失 | 心跳改 3s |
| 桌面不影响 Pi | 关闭桌面 30min | 1 次 | 抓拍/事件数无下降（±5%） | 架构问题，回滚 R6 发布 |
| 托盘/自启 | 重启 Windows | 3 次 | 3/3 托盘存在且状态正确 | 修启动项注册 |

### 7.8 失败/回滚

桌面端是**可选客户端**，卸载不影响 Pi；"浏览器直连"作为永久 fallback。鉴权若出问题：保留 `127.0.0.1` 本机白名单直连，局域网必须带 token，**不可关闭鉴权**。

### 7.9 交付物

Windows 安装包（`.msi`/`.exe`）、`desktop/` 源码、`docs/design/desktop_pairing.md`、安装/更新手册、`docs/audit/r6_desktop_acceptance.md`（录屏+抓包证据清单）。

---

## 8. R7：长稳与端到端验收

### 8.1 前置条件

| 项 | 要求 | 状态 |
|---|---|---|
| R1–R6 全 PASS | 任一未过不得进入 | 依赖 |
| 真实桌面 24h 场景 | 含夜间、有人活动 | AWAITING USER INPUT |
| 断电 + 磁盘满测试授权 | 物理断电 3 次；临时填充至 <500MB（用可删大文件） | AWAITING USER INPUT |
| 保留/清理策略 | 关键帧 30 天、日志保留期 | AWAITING USER INPUT |

### 8.2 实施内容（六类注入 + 端到端）

1. **24h soak**：采集+检测+上传连续跑，每小时采样 RSS/CPU/温度/磁盘/队列深度，出曲线与异常清单。
2. **断电**：运行中断电 3 次（间隔 ≥1h），验自动重启、DB 可读、事件不重复、无半写文件。
3. **断网**：断网 1h×3 轮，验本地事件完整、恢复补传、无重复。
4. **磁盘满**：填充至 <500MB，验降级只读/停落盘但进程不崩、告警可见、恢复可写。
5. **相机拔插**：USB 20 次 + CSI 10 次，验自动恢复与状态上报。
6. **VLM 失败注入**：401/429/500/超时/schema 非法各 20 次，验重试/退避/预算闸/失败样本保留。
7. **端到端**：用户按脚本摆 10 类变化，系统出事件 + 可搜到的记忆，人工核对。

### 8.3 关键文件路径

新增 `tools/{soak24h,fault_inject,verify_end_to_end}.py`、`docs/audit/r7_soak_report.md`、`docs/checklists/r7_release_checklist.md`；修改 `deploy/findy.service`（`Restart=always`、`RuntimeWatchdogSec`）、`findy/edge/upload_scheduler.py`（退避/预算闸）；只读 `findy/db.py:47-51`（WAL/busy_timeout）。

### 8.4 风险

| 风险 | 检测方式 | 缓解 |
|---|---|---|
| 24h 内 OOM（超分/ONNX 累积） | RSS 曲线斜率 | Pi 关超分（`config/findy.yaml:69`）+ 限并发 + 水位告警 |
| SD 卡写坏 | `dmesg` I/O 错误、写延迟 | 优先 USB SSD + journald volatile + 只读 overlay 可选 |
| 断电后 DB 损坏 + 事件风暴压垮队列 | 断电后 `integrity_check`；队列深度曲线/丢弃计数 | WAL + `busy_timeout`；冷却 + 队列上限 + 记录 `dropped_events` |

### 8.5 工作量估计

**6–10 人日**（脚本 2d、24h×3 轮含挂机 2d、故障注入 3d、报告 1d、修复 1–2d）。24h soak 有 2/3 为挂机等待，可与文档并行。

### 8.6 验收清单（逐项可证伪）

| # | 项目 | 怎么测 | 测多少 | 通过阈值 | 不通过怎么办 |
|---|---|---|---|---|---|
| 1 | 24h 无重启 | `systemctl show -p NRestarts` + PID | 24h | 重启 0 次，PID 不变 | 定位崩溃；不得用自动重启掩盖 |
| 2 | RSS 无增长 | 每小时采样 | 24 点 | 增幅 ≤10% 且 <1.2GB | 查泄漏（图像/模型句柄） |
| 3 | 温度 | `vcgencmd measure_temp` 每小时 | 24 点 | 峰值 <80°C，`get_throttled=0` | 加散热/降帧率 |
| 4 | 断电恢复 | 物理断电 | 3 次 | 3/3 自动起、`integrity_check=ok`、事件不重复 | 修 WAL/服务策略；不通过不得发布 |
| 5 | 断网补传 | 断网 1h | 3 轮 | 本地 100% 保留，补传成功率 100%，重复 0 | 修队列与幂等 |
| 6 | 磁盘满 | 填充至 <500MB | 1 次 | 进程存活、返回明确错误、恢复可写 | 加容量预检 + 告警 |
| 7 | 相机拔插 | USB 20 / CSI 10 | 30 次 | 30/30 在 30s 内自动恢复 | 加重连守卫与状态上报 |
| 8 | VLM 失败注入 | 5 类各 20 次 | 100 次 | 不崩溃、失败样本保留、预算闸生效、无重复计费 | 修退避与失败保留 |
| 9 | 端到端 | 10 类真实变化 + 查询 | 10 类×3 次 | 事件 Recall ≥90%，查询命中 ≥8/10 | 回 R2/R4 定位，不在此调阈值 |
| 10 | 隐私终检 | 全量扫描落盘与上传 | 全量 | 未打码原图 0、未授权上传 0 | 阻断发布（红线） |

### 8.7 失败/回滚

判据：第 4/5/10 项任一失败 → **不得发布**；第 1–3 项失败 → 修复后重跑完整 24h（不得缩短）。回滚：保留上一版 `deploy/` + DB 快照；发布失败回 R6 状态（桌面端可单独降级）。

### 8.8 交付物

`r7_soak_report.md`（24h 曲线 + 全部注入记录）、`r7_release_checklist.md`、发布说明与已知限制清单、备份/恢复手册。

---

## 9. 里程碑与"何时可以给用户使用"

| 里程碑 | 内容 | 入口条件 | 可见性 |
|---|---|---|---|
| M-A（R1 末） | Pi 能自己拍照入库 | R1 五项验收 | 内部 |
| M-B（R2 末） | 桌面变化能被可靠发现 | M1/M2/M8 达标 | 内部 demo |
| M-C（R3 末） | 事件带 before/after 且隐私可控 | 隐私零泄漏 + 幂等 | **首个可体验版本**（只读浏览） |
| M-D（R4 末） | 身份不再错乱或明确进待确认 | 影子 ≥2 周 + 标定达标 | 用户可用 |
| M-E（R5 末） | 历史记忆完整搬上 Pi | 迁移四类校验 | 用户可用 |
| M-F（R6 末） | 双击即用 | 鉴权+发现+断连 | 用户可用 |
| M-G（R7 末） | 长稳可交付 | 10 项清单 | **正式交付** |

**三道门**：① 技术门=R3 隐私零泄漏 + 幂等零重复（否则不得接触用户数据）；② 体验门=连续 3 天日常使用，Recall ≥90%/FPR ≤5/h 且用户主观可接受；③ 信任门=用户能自己完成"暂停采集/删除某条记忆/确认或驳回身份"。
**不建议**：M-C 前给用户试用（误报与不完整事件会伤害信任）。**不允许**：任何门未过就把"能跑"说成"可用"。

---

## 10. 跨阶段风险登记表

| # | 风险 | 概率 | 影响 | 缓解 | 验证方式 |
|---|---|---|---|---|---|
| 1 | 树莓派冻结令未解除 | 高 | 极高（R1 起全停） | 用户书面解除 + 更新 `AGENTS.md:23` | 文档签署 |
| 2 | v8 工作区未提交丢失 | 中 | 极高 | R0 提交 + tag + 三份备份 | 干净 clone 可 collect |
| 3 | 真实桌面素材缺失 → R2 无法验收 | 高 | 高 | 提前索取视频/照片 + GT | §3.1 清单签收 |
| 4 | 小物品漏检 | 中 | 高 | 分块 + 小区域保护 + 低阈值 | M1 Recall |
| 5 | 光照/线缆误报淹没事件 | 高 | 中 | L4 判别 + 动态区掩码 + 冷却 | M3/M4 FPR |
| 6 | 隐私链路退化（原图落盘/上传） | 中 | 极高（合规） | 单点上传入口 + fail-closed + 抽检 | 隐私零泄漏用例 |
| 7 | 身份错配（同款/遮挡） | 高 | 高 | 影子评分 + 强制 pending + 人工确认 | G3 同款子集 |
| 8 | 迁移断链（3,839 绝对路径） | 中 | 高 | 副本操作 + 四类校验 + 2 周备份 | 路径存在性 100% |
| 9 | 无鉴权局域网暴露 | 高 | 高 | Bearer + 配对码 + 401 | 未授权请求 401 |
| 10 | 云成本失控 | 中 | 中 | 事件驱动 + 日预算闸 + 冷却 | 24h 成本 vs 预算 |
| 11 | 断电/断电后 DB 损坏 | 中 | 高 | WAL + SSD + 看门狗 | 断电 3 次 |
| 12 | SD 卡寿命/写坏 | 中 | 高 | USB SSD + journald volatile | `dmesg` I/O 错误 |
| 13 | Pi 依赖装不上（3.14/onnxruntime） | 中 | 中 | 锁 3.11/3.13 + freeze | 干净镜像安装 |
| 14 | 桌面端与 Pi 版本错配（白屏） | 中 | 中 | `/api/v2/health` 版本协商 | 版本不匹配用例 |
| 15 | 单工程师关键人风险 | 高 | 高 | 文档化 + runbook + 测试覆盖 | 交接演练 |

---

## 附录 A：待用户输入清单（阻塞项）

| ID | 事项 | 影响阶段 | 状态 |
|---|---|---|---|
| U1 | 解除树莓派冻结令并更新 `AGENTS.md` | R1–R7 | **BLOCKED** |
| U2 | 允许提交 v8 工作区（新分支，不动 main、不 push） | R0 | AWAITING USER INPUT |
| U3 | 真实复杂桌面连续视频 ≥3×5min + 10–20 张基准照片 + §3.6 矩阵阈值确认 | R2 | AWAITING USER INPUT |
| U4 | 5,944 张历史未打码原图处置（删除/加密归档） | R3/R5 | **BLOCKED**（合规） |
| U5 | VLM provider + 日预算上限 + 上传默认关闭 + 关键帧/日志保留期限 | R3/R7 | AWAITING USER INPUT |
| U6 | 接受新增表与 `user_version` 8→9→10 | R3/R4 | AWAITING USER INPUT |
| U7 | 接受为 Identity 补外观向量（推翻 v8 约束） | R4 | AWAITING USER INPUT |
| U8 | Pi 存储介质（SSD vs SD）与停机窗口 | R5 | AWAITING USER INPUT |
| U9 | 桌面端鉴权方案 + 是否签名 + 更新渠道 | R6 | AWAITING USER INPUT |
| U10 | 断电/磁盘满测试授权 | R7 | AWAITING USER INPUT |

## 附录 B：本轮核对记录

- **只读检查**：`git status/log/ls-files`、`findy/**`、`tools/camera_daemon.py`、`config/findy.yaml`、`findy/schema.sql`（43 表/48 索引）、`findy/db.py`、`tests/`、`web/`、`data/{images,originals,long_observe,crops}`、`docs/`。
- **未执行**：任何写操作（除本文件）、`pytest`（避免写 `.pytest_cache`）、git 变更、依赖安装、服务启动、硬件访问。
- **`NOT VERIFIED`**：Pi 实机性能/温度/取帧、CSI+USB 双摄并存、Hailo 实际识别、Tauri 目标机表现。
- **`[A]` 数据来源**：381/286 测试计数、3,839 绝对路径、5,944 原图、3.9GB 媒体、30,081 路径总数 ← `docs/architecture/findy_pi5_desktop_migration_audit.md`。
---

## 9. 实际进度（2026-12-05 更新）

> 本表按"可核验的证据"填写，不按计划表推演。

### 9.1 阶段状态

| 阶段 | 状态 | 证据 |
|---|---|---|
| R0 基线固化 | ✅ 完成 | 基线 `161125f` 未改写；隐私/研究/GT 文档齐备 |
| R1 Pi5 运行时 + 采集层 | ✅ 完成 | Pi 5 实测 1080p MJPG、取帧 10.9ms；隐私 YOLO 675ms；30min soak 0 失败 |
| R2 混合变化检测 | ✅ 场景级达标 | 三批真实素材：场景召回 **22/22**、反例误报 **1/6**、事件率 1.42%；事件级 R=0.86 / P=0.50（口径依赖）；PC↔Pi 输出一致 |
| R3 事件层 + 双图 + 隐私 + 上传 | 🟡 代码完成，真实云未验收 | `events / pair_vision / runner / upload_worker / event_ingest` 全部就绪并有 40+ 单测；**没有对真实云端发起过请求**（provider 全部关闭） |
| R4 Identity 升级 | ⬜ 未开始 | — |
| R5 数据迁移 | ⬜ 未开始 | — |
| R6 Tauri 桌面端 | ⬜ 未开始 | — |
| R7 长稳 + 发布验收 | ⬜ 未开始 | — |

### 9.2 产品支柱（用户定义）

| 支柱 | 状态 | 说明 |
|---|---|---|
| 便捷查找 | ✅ 可用 | 中文提问 → 回答 + 证据图；支持用户自起名的物品（词表未收录也能查） |
| 秩序（秩序卡） | ✅ 后端 + 页面 | 建卡、对照（挪位/缺失/新增）、证据缩略图；`/order-cards` 页面 |
| 档案（回忆帧/故事/日志） | 🟡 已有骨架 | observations 时间线、`/logs`、memory_events；"物品故事"与手写日志未做 |

### 9.3 本轮新增（2026-12-04 ~ 12-05）

| 内容 | 位置 |
|---|---|
| 手部误报治理（瞬态主导抑制） | `findy/edge/change_detection.py` |
| 事件 → observations 入库 | `findy/edge/event_ingest.py` |
| 多线路 VLM（免费优先 / 失败回落） | `findy/vlm/chain.py` |
| 秩序卡（后端 + 页面） | `findy/refactor/order_card.py`、`web/order_cards.html` |
| 端到端回放工具 | `tools/e2e_edge_replay.py` |
| 查询自由名兜底 | `findy/query.py` |
| 分区缺失修复（回答不再"未分区"） | `findy/edge/event_ingest.py` |

### 9.4 当前阻塞

| 阻塞 | 需要谁 |
|---|---|
| 真实云端识别验收 | 用户启用某个 provider（GLM 免费 Key 或现有 deepseek） |
| Pi 真实场景端到端 | 需有人移动桌面物品（或等用户在场） |
| 秩序卡在真机上的效果 | 依赖上一条 |