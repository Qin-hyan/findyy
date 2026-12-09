# Findy · 记住你的物品

> **一句话**：固定机位摄像头看着桌面，记住每件东西放在哪、什么时候动过；问一句「我耳机在哪」，得到**位置 + 时间 + 证据图**。
>
> 产品核心只有一个：**找物**。识别、去重、轨迹、档案、秩序卡都是为"找物"服务的手段。

<p>
  <img alt="python" src="https://img.shields.io/badge/Python-3.13-3776AB" />
  <img alt="platform" src="https://img.shields.io/badge/Edge-Raspberry%20Pi%205-C51A4A" />
  <img alt="desktop" src="https://img.shields.io/badge/Desktop-Tauri%202-24C8DB" />
  <img alt="tests" src="https://img.shields.io/badge/tests-601%20passed-2ea44f" />
</p>

---

## 一、目前产品界面

> 截图使用**演示数据**（本地样例，不包含任何真实家庭照片）。

| 首页：一句话提问 | 最近观察：看到什么、在哪 |
|---|---|
| ![首页](docs/assets/screenshots/home.png) | ![最近观察](docs/assets/screenshots/observe.png) |

| 待认物品：不确定的东西先放这里 | 录入物品：拿在镜头前转一圈 |
|---|---|
| ![待认物品](docs/assets/screenshots/unknown.png) | ![录入物品](docs/assets/screenshots/enroll.png) |

**秩序卡**：整理完桌面拍一张作为基准，之后对比"现在 vs 基准"，告诉你哪件东西离开了原位。

![秩序卡](docs/assets/screenshots/order-cards.png)
---

## 二、功能介绍

### 1. 找物（核心）

- 首页直接输入中文问句：「我的耳机在哪」「桌上都有哪些东西」「鼠标移动过吗」；
- 回答包含：**最后位置（区域）+ 时间 + 置信度 + 证据图（带高亮框）**；
- 找不到时**说真话**：会告诉你"已记录 N 件物品、没有这件"，而不是编造。

### 2. 自动记忆（不用你录入）

```
摄像头 → 隐私打码 → VLM 识别 → 观察 → 身份判定 → 物品记忆
```

- 默认零操作：放上去就会记；
- **呈现层去重**：同一件东西在不同位置/角度识别成同一件，搜索结果只给一个明确答案；
- 待确认自动收敛：误检自动清理、同款自动合并，不把积压丢给用户。

### 3. 物品档案

每件物品记录：第一次出现在哪、一共移动几次、最近三次"回忆帧"（带证据图）。

### 4. 秩序卡

整理完桌面拍一张作为基准；之后对比"现在 vs 基准"，告诉你哪件东西离开了原位。

### 5. 手动录入（兜底）

小物件/需要郑重记录时：拿在镜头前转一圈（视频模式自动抽帧），系统存下多个角度。

### 6. 语音问答（框架已通）

本地唤醒（Vosk 中文小模型，离线）+ 回答由电脑/手机朗读；模型与链路已验证，尚未做完整产品化。

### 7. 边缘独立 + 多网络

- 树莓派独立采集、落盘、断网继续记录；网络恢复自动补识别；
- 记住多个 Wi-Fi、按优先级自动连；都不认识时开 `Findy-Setup` 热点，手机打开 `/setup` 现场配网。

---

## 三、MVP 迭代

> 远程仓库保留完整提交历史，按阶段可追溯；每个 MVP 对应一个可运行的里程碑。

### MVP 0 · 基线与迁移审计（2026-11）

- 摸清既有代码/数据/依赖，确定 v8 新链路迁移边界；
- 产出：`docs/architecture/findy_r0_baseline_and_migration_readiness.md`。

### MVP 1 · 本地识别链路

- 采集 → 隐私打码（fail-closed）→ 本地检测/画质 → 落盘；
- 桌面端与 Pi 在同一输入下算法结果一致；
- 产出：R1 硬件探测、R2 验收（场景召回 22/22）。

### MVP 2 · 云端识别 + 物品记忆（v1.0，2026-12-09 封版）

- 云端 VLM（DeepSeek）+ 变化区域裁剪识别（小物体补识别）；
- 自动建物品、同款合并、外观指纹（MobileNetV2 ONNX）；
- 物品档案、秩序卡、手动录入、语音框架；
- 运维：诊断接口、存储策略（最新整帧 + 首张保护 + 20GB 上限）、备份、局域网广播发现、多 Wi-Fi + 兜底热点；
- 四角色评审（真实用户/投资人/产品逻辑/技术审计）留档：`docs/reviews/`。

### MVP 3 · 评审驱动优化（v1.1，进行中）

按"找物"价值排序的 P0：

1. **身份系统重建**：换掉 logits 指纹、用真实数据标定阈值，解决"同一物品多个身份"；
2. **呈现层去重**：近义名自动归并、物品墙回到可读规模；
3. **推测位置**：学习摆放习惯，回答"物品可能在哪"并**明确标注推测**；
4. 识别吞吐与成本、API 鉴权与密钥管理。

已完成：首页问答直连、问句精确匹配（不再"问鼠标答鼠标垫"）、同名去重、同帧多框清理、补识别自愈、待确认自动收敛。

---

## 四、快速开始

### 方式 A：树莓派（推荐，独立运行）

```bash
git clone <repo> ~/findy && cd ~/findy
sudo bash tools/pi_provision_fresh.sh        # 装依赖、建 venv、配 systemd、配网络
```

配网：手机连 `Findy-Setup` 热点 → 打开 `http://10.42.0.1:8765/setup` → 选 Wi-Fi 填密码。

### 方式 B：Windows 桌面端

```powershell
cd apps/desktop
pnpm install
pnpm tauri build        # 产物在 src-tauri/target/release/bundle
```

桌面端会自动发现局域网内的 Pi（广播 + 网段扫描），无需手输 IP。

### 方式 C：本地开发 / 演示

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
python tools/seed_demo_data.py          # 生成演示数据（截图用）
python -m findy --config demo/config.yaml serve
# 打开 http://127.0.0.1:8899
```

---

## 五、架构与目录

```
findy/
  edge/        边缘：采集、变化检测、事件、pair 识别
  refactor/    v8 主链路：capture / vision / observations / identity / memory / order_card
  vlm/         多线路模型调用（主/备、重试、回落）
  voice/       本地唤醒 + 提问（Vosk）
  query.py     自然语言 → 查询 → 答案
web/           产品界面（无框架，原生 HTML/CSS/JS）
apps/desktop/  Tauri 2 桌面端（自动发现 Pi）
tools/         部署、诊断、演示数据、评审辅助
docs/          架构、评审、产品准则（docs/product/findy_product_principles.md）
```

数据流：`采集 → 隐私 → VLM → 观察 → 身份 → 物品记忆 → 查询`；每层都有失败兜底与可观测指标。

---

## 六、隐私与安全

- **图像不出内网**，除非显式授权云端识别（`v2_cloud_upload_authorized`）；
- 隐私打码本地执行、fail-closed：打码失败就不送去识别；
- 仓库只放代码与文档：`data/`、`models/`、真机照片与标注均在 `.gitignore` 中；
- 已知限制（v1.1 修）：局域网 API 暂无鉴权，请只在可信网络使用；部署到公网前必须加鉴权。

---

## 七、文档索引

| 主题 | 文档 |
|---|---|
| 产品设计原理（最高准则） | `docs/product/findy_product_principles.md` |
| 阶段计划 | `docs/architecture/findy_r1_r7_stage_plan.md` |
| 离线运行与补识别 | `docs/architecture/findy_offline_operation.md` |
| 联网与异地访问 | `docs/architecture/findy_remote_access_and_provisioning.md` |
| 故障恢复（SD/启动） | `docs/architecture/findy_pi_recovery_playbook.md` |
| v1.0 四角色评审 | `docs/reviews/v1.0_summary.md` |

---

## 八、当前状态

- 测试：`601 passed`（Python），Rust 桌面端 8 例；
- 版本：`v1.0` 已封版；`v1.1` 在 `feature/product-v1.1-optimization` 分支迭代；
- 已知短板：身份阈值与指纹质量、VLM 成本、推测位置尚未实现、API 鉴权缺失。