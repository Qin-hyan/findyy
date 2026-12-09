# Findy 项目 Agent 工作规则

## 需要用户操作时：必须阻塞提问，不要结束回合

当下一步**只有用户能完成**（物理摆位/按键、手机授权、提供云端地址/令牌、开启设备、人工确认等）：

1. 调用 `ask_user_question`，给出明确选项/所需操作；
2. 等待回答，**不要**在回复末尾写“需要你……”后结束回合；
3. 不得让 goal 自动续轮在用户未回答时反复做同一件无效工作；
4. 用户回答后，从同一任务继续，不重新开始。

## 用户作息（Asia/Shanghai）

- 00:30–08:00 用户睡觉：只安排**无需用户操作**的任务（代码、测试、文档、离线分析、隔离云测试）；
- 需要用户操作的事项留到 00:30 前或 08:00 后，用提问暂停；
- 22:00 后避免高噪声/需要现场配合的硬件动作。

## 既有红线

- 开发分支：`feature/pi5-edge-architecture`（R0 迁移基线分支）；不 push、不合并 main、不 force-push；
- 不伪造 PASS；回放/模拟必须标注；
- 隐私：不读用户相册/文件/通知；不上传图像/日志到未授权云；
- 高成本模型调用先小规模实验；峰值期先保存检查点。

## 硬件路线（2026-11-27 更新，用户授权）

- **正式硬件主线：Raspberry Pi 5 8GB + Raspberry Pi AI Kit + 摄像头（CSI NoIR Camera V2 / 1080P USB）**；
- ESP32-S3-EYE 降级为**历史 M1 验证设备**，代码与固件归档保留，不再是正式架构的必要依赖；
- 原「树莓派冻结；ESP32-S3 唯一硬件主线」约束**已由用户于 2026-11-27 授权解除**；历史原文保留在 `docs/long_term_roadmap.md` §6（已标注解除日期），不做无痕删除；
- 架构与迁移基线见：`docs/architecture/findy_r0_baseline_and_migration_readiness.md`、`docs/architecture/pi5_desktop_target_architecture.md`、`docs/architecture/pi5_desktop_api_contract.md`、`docs/architecture/findy_r1_r7_stage_plan.md`；
- **Pi 必须能独立运行**：Windows 桌面端退出或关机，不得影响 Pi 的采集、变化检测、本地事件缓存与数据库；
- 不恢复 DINOv2 / OWLv2 旧依赖（见 `docs/architecture/identity_appearance_embedding_research.md`）。

---

## Git 工作流（强制，无需用户提醒）

### 1. 分支模型（GitFlow 简化版）

| 分支 | 用途 |
|---|---|
| `main` | 稳定线，**只允许通过合并进入**，禁止直接提交 |
| `feature/pi5-edge-architecture` | 当前迁移主线（R0–R7） |
| `pi5-edge-snapshot` | 单根快照分支，只用于对外备份，不承载开发 |
| `hotfix/*` | 紧急修复，修完合回 main 与当前 feature |

- 切换分支**禁止**用 `git switch --orphan`（会清空工作区，已踩过坑）；快照用 `commit-tree` plumbing 造；
- 禁止 `git reset --hard`、`git clean -fd`、force-push、删除他人分支。

### 2. 原子化提交

- **一个提交只做一件事**：代码 + 对应测试 + 必要文档，同一次提交内完成；
- 提交信息用中文，格式：`类型(范围): 一句话结论`，正文说明"为什么"和"影响面"；
  类型：`feat` / `fix` / `refactor` / `test` / `docs` / `chore`；
- 禁止把无关改动混进同一个提交；禁止 `git add -A` 盲加，逐文件 `git add`；
- 每次提交前必须跑相关测试；提交后确认 `git status` 干净。

### 3. 报告中必须体现 git 痕迹

**每次任务汇报都要包含：**

1. 当前分支与 HEAD 短哈希；
2. 本次任务对应的提交清单（短哈希 + 标题），可复制核对；
3. 工作区是否干净、测试是否通过；
4. 如有推送，写明远端引用（如 `origin/pi5-edge-snapshot = 5c44f83`）。

没有哈希的"已完成"视为未完成汇报。