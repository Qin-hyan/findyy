# Findy R0：工作区保护、迁移前基线固化与升级准备

> 阶段：**R0（基线固化，不含迁移实施）**
> 执行时间：2026-11-27 19:34 – 20:30（Asia/Shanghai）
> 仓库：`D:\Findyy`（本地），保护副本：`D:\Findy_R0_protection\20261127T1935\`（仓库外）
> 结论：**工作区已保护、基线已提交、硬件路线已固化、隐私原件已备份并逐文件校验；Ground Truth 数据集 `BLOCKED / AWAITING USER DATA`；未 push。**
> 详细结论速查见 §0；逐项证据见各节与附录 A。

---

## 0. 执行摘要（先给结论）

### 0.1 七个必答问题

| # | 问题 | 结论 |
|---|---|---|
| 1 | 是否成功保护工作区 | **是**。仓库外副本 71,497 文件 / 5,410 MiB / 0 失败；与源工作区逐文件 SHA-256 对账 **69,540 个文件完全一致**，`only_in_copy = 0`（无文件丢失），仅 2 处预期差异（见 §2.3） |
| 2 | 是否成功建立新分支和基线提交 | **是**。分支 `feature/pi5-edge-architecture`；基线提交 **`bf14c362fbb7c08d173e430d1cef98791991acf1`**（136 文件，+39,997/−854）；R0 文档提交 **`4ee2de0901d2aa36b968debadbdd8c11526cf529`**（19 文件，+9,984/−5） |
| 3 | 是否有文件未纳入基线，原因 | **有**，但全部为**显式忽略且保留在本机**的类别：运行数据/媒体/模型权重/UI 证据截图/宣传站/个人聊天材料/虚拟环境与缓存。清单见 §5.3 与 §6，**没有任何用户成果被删除** |
| 4 | 是否完成隐私照片备份及校验 | **是**。5,944 张未打码历史原图 → 备份 **5,944 文件 / 535,900,904 B**，逐文件 SHA-256 **5,944 PASS / 0 FAIL**；原文件**未移动、未删除、未重编码**；隔离动作 `BLOCKED`（需用户在 A/B/C 方案中选择，见 §8） |
| 5 | 是否等待用户提供复杂桌面照片和连续视频 | **是**。`tests/fixtures/ground_truth/` 只有规范、schema、空 manifest 与空目录；**0 张照片 / 0 段视频 / 0 条标注**，状态 `BLOCKED / AWAITING USER DATA` |
| 6 | 下一阶段可以开始什么 | 可在**无硬件依赖**的前提下启动：R1 的代码侧准备（Picamera2/V4L2 Source 实现与单测）、GT 采集协议落地与素材入库工具、`change_events` schema 草案评审。**需要 Pi 实机与用户素材的步骤仍阻塞** |
| 7 | 当前仍有哪些操作需要用户授权 | ① Pi 登录/系统安装/相机实测；② 历史原图隔离方案（A/B/C）；③ 桌面基准照片与视频素材；④ 是否需要把宣传站源码纳入 Git；⑤ 是否允许后续 push（当前明确不 push） |

### 0.2 关键数字

| 项 | 数值 |
|---|---|
| 原始分支 / HEAD | `feature/product-identity-autonomy` / `161125f561f4653d4fbf3bad4a104d79b7843d40`（**未被修改、未删除**） |
| 原始工作区 | 36 个 tracked 文件修改（+6,022/−854）+ 76 个 untracked 条目 |
| 新分支 | `feature/pi5-edge-architecture` |
| 基线提交 | `bf14c362` — 136 files changed, +39,997/−854 |
| R0 文档提交 | `4ee2de0` — 19 files changed, +9,984/−5 |
| 当前 tracked 文件数 | **465**（基线提交 + R0 文档 + 证据元数据） |
| 保护副本 | 71,497 文件 / 5,410 MiB（含 `.git`），robocopy FAILED 0 |
| 副本 SHA-256 对账 | 69,540 个文件一致；`only_in_copy=0`；2 处预期差异 |
| 数据库快照 | 126,435,328 B，`integrity_check=ok`，`foreign_key_check=0`，43 表，`user_version=8` |
| 隐私原图备份 | 5,944 文件 / 535,900,904 B（511.07 MiB），SHA-256 全 PASS |
| 测试 | 收集 **392** 例（R0 新增 11 例）；本次定向执行 **56 passed / 0 failed** |
| 与远端关系 | **未 push、未 fetch、未合并、未改写历史** |

---

## 1. 原始 Git 状态（R0 开始时重新实测，非沿用历史审计）

### 1.1 仓库与分支

| 项 | 实测值 |
|---|---|
| 仓库根 | `D:\Findyy` |
| 当前分支（R0 前） | `feature/product-identity-autonomy` |
| HEAD | `161125f561f4653d4fbf3bad4a104d79b7843d40`（2026-11-22 20:29 +0800，`feat: unify item identity, observations, movement and lifecycle`） |
| HEAD 时间 | 2026-11-22T20:29:19+08:00 |
| 其他本地分支 | `main`(0cc7744)、`develop`(521dcad)、`dev/esp32-mainline`(161125f)、`feature/findy-brand-site`、`feature/full-site-ui-redesign`、`feature/local-workers-bundle` |
| 远端分支 | `origin/main`、`origin/feature/full-site-ui-redesign` |

### 1.2 工作区状态（实测 `git status --porcelain`）

- **36 个 tracked 文件被修改**：`git diff --shortstat` = `36 files changed, 6022 insertions(+), 854 deletions(-)`。
  分布：`findy/` 11 个（api/config/db/embedder/pipeline/query/schema.sql/sources/superres/vlm/providers/vlm_capture）、`web/` 12 个、`datasets/` 8 个、`config/findy.yaml`、`requirements.txt`、`tests/` 2 个。
- **76 个 untracked 条目**，其中最关键的是 **v8 架构整体未入库**：
  - 源码：`findy/refactor/`（13 个模块，约 0.4 MB）、`findy/identity.py`、`findy/privacy.py`、`findy/continuous.py`、`findy/camera.py`、`findy/serial_bridge.py`、`findy/serial_protocol.py`、`findy/vlm_identity.py`、`findy/history_lab.py`；
  - 测试：11 个未跟踪测试文件（v8 架构、身份认领、隐私/超分、连续观察、节奏调度等）；
  - 工具：12 个（相机守护、硬件 soak、运动触发验证等）；
  - 文档/数据：`docs/reports/`、`docs/architecture/`（上一轮审计报告）、`docs/evidence/*`、`research/hardware|vision_v1`、`datasets/*/labels` 新增 6 个 JSON；
  - 运行产物/媒体：`.tmp_store/`、`data/`、`models/`、`brand-site*`、`pip-*` 临时目录、`yolo26s.pt` 等（均已在 `.gitignore` 或本次新增规则中处理）。
- **staged / unstaged**：R0 前无 staged 内容；全部修改均在 unstaged。
- **用户未提交工作**：即上述 36+76 项，全部被视为用户成果，没有丢弃。

### 1.3 文件大小分布（R0 前实测）

| 目录 | 大小 | 文件数 | 处置 |
|---|---|---|---|
| `data/` | 3,878.6 MB | 67,426 | 不入 Git（媒体+DB），进保护副本 |
| `.venv-yolo` / `.venv314` / `.venv` / `.pylibs` | 897.4 / 382.9 / 19.1 / 295.2 MB | — | 不入 Git、不进副本（可重建） |
| `models/` | 713.4 MB | 13 | 不入 Git（权重），进副本 |
| `.tmp_store/` | 559.7 MB | 1,908 | 不入 Git（运行临时），进副本 |
| `pytest-of-Qin` | 349.4 MB | 4,723 | 不入 Git、不进副本（pytest 临时库） |
| `brand-site` | 275.1 MB | 10,549 | 不入 Git（宣传站，含 node_modules/dist/媒体），进副本 |
| `docs/` | 114.5 MB | 347 | 文档入 Git，截图/HTML 证据不入（隐私+体积），进副本 |
| `pip-uninstall-*` / `pip-unpack-*` | ≈ 350 MB | 8 个巨文件 | 不入 Git、不进副本（pip 临时） |
| `web/`、`findy/`、`tests/`、`tools/`、`scripts/`、`assets/` | 5.2 + 3.4 + 3.7 + 1.2 + 小 + 1.4 MB | — | 入 Git |

### 1.4 数据库与运行状态（提交前检查）

| 项 | 实测 |
|---|---|
| 主库 | `data/findy.sqlite` 126,435,328 B；`user_version=8`；WAL；**快照时无 `-wal`/`-shm` sidecar**；mtime 2026-11-27 09:01:53（服务启动时刻，之后无写入） |
| 运行进程 | `findy serve`（PID 172912，父 150312，`.venv314` + `.tmp_store/friday_hw.yaml`，监听 127.0.0.1:8765）；`tools/camera_daemon.py`（PID 164452，监听 127.0.0.1:8791） |
| 采集状态 | `/api/v2/status` → `capture.state=WAITING_DEVICE`、`cycles=0`（ESP32 未连接，**无新抓拍写入**） |
| 写入风险 | 仅 `data/server.log`、`.tmp_store/hw_server.log` 等**日志**在追加；DB 与媒体目录无写入。对账中唯一内容变化是 `hw_server.log`（日志增长），已记录 |
| 判断 | **不构成"数据库正在写入"阻塞**；仍使用 SQLite backup API 而非文件复制，避免 torn copy |

### 1.5 `.gitignore` 审查与加固

原 `.gitignore` 已覆盖 `/data/`、`/models/`、`*.sqlite`、`*.log`、`__pycache__`、`.venv/`、`.tmp/`、`.tmp_store/`、`pytest-of-*/`、`findy-acceptance-run-*.json` 等，但**未覆盖**：仓库根的 `pip-*` 临时目录、`yolo26s.pt`、`.workbuddy/`、`torchinductor_*`、`brand-site` 构建产物、`docs/evidence` 截图、`tools/wx_intake`（含个人聊天材料）。

R0 追加规则（`commit bf14c362` 与后续提交）：

```gitignore
/yolo26s.pt
*.onnx
*.pt
*.safetensors
/pip-install-*/ /pip-unpack-*/ /pip-ephem-wheel-cache-*/ /pip-build-tracker-*/ /pip-uninstall-*/
/tmpb98v03p4/ /tmpqafrphhg/ /torchinductor_*/ /findy_r0/ /.r0_work/
/.workbuddy/
/node_modules/ /brand-site/node_modules/ /brand-site/.astro/ /brand-site/dist/
/brand-site-versions/ /brand-site-pages/ /brand-site/
/docs/evidence/**/*.{png,jpg,jpeg,webp,mp4,html,css,js,svg,ico,webmanifest}
/research/hardware/*.pdf /research/hardware/*.png /research/vision_v1/**/*.png
/tools/wx_intake/
```

**密钥扫描**：对两个提交的 diff（`bf14c362` 136 文件 + `4ee2de0` 19 文件，合计约 321 万字符）做正则扫描（`api_key=…`、`sk-…`、`BEGIN PRIVATE KEY`、`password=…`、`FINDY_CLOUD_DEVICE_TOKEN=…`）—— **0 命中**。真实 API Key 仅存在于 `data/vlm_providers.json`（`/data/` 已忽略，未入库、未上传）。

---

## 2. 保护副本（仓库外）

### 2.1 位置与内容

| 项 | 值 |
|---|---|
| 根目录 | `D:\Findy_R0_protection\20261127T1935\`（**仓库外**，未上传任何云端/代码托管） |
| 快照时间 | 2026-11-27 19:38:18 +08:00 |
| 方法 | `robocopy D:\Findyy <snapshot>\workspace /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 /MT:16` |
| 结果 | **Files 71,497 / 71,497；Bytes 5,410 MiB / 5,410 MiB；FAILED 0** |
| 内容 | 源码、测试、文档、`data/`（含 DB 与全部媒体）、`models/`、`.tmp_store/`、`brand-site*`、`docs/evidence`、**`.git/`**（快照时刻完整 Git 仓库） |
| 副本 Git 完整性 | `git -C workspace rev-parse HEAD` = `161125f…`；`git fsck --connectivity-only` **exit 0** |

### 2.2 SHA-256 校验清单

| 产物 | 位置 | 内容 |
|---|---|---|
| 副本全量清单 | `manifests/workspace_manifest.csv` | 69,629 个非 `.git` 文件（relpath,size,sha256,mtime_utc） |
| 源工作区对照清单 | `manifests/source_manifest.csv` | 同一排除规则下的源文件清单 |
| 对账结论 | `manifests/copy_verification_final.txt` | 逐文件比较结果与差异说明 |
| 快照时刻 Git 状态 | `manifests/git_state_original.txt` | 分支/HEAD/status/diffstat/ls-files 计数 |
| 编辑前受控文件哈希 | `manifests/pre_edit_hashes.txt` | `.gitignore`、`AGENTS.md`、2 个路线文档的原文 SHA-256 |
| 原图备份清单 | `manifests/historical_media_backup_manifest.csv` | 5,944 行，含每文件 SHA-256 与 DB 引用计数 |
| 校验脚本 | `scripts/hash_tree.py`、`db_snapshot.py`、`verify_copy.py` | 可复跑 |

### 2.3 对账结果（副本 vs 快照时刻源）

| 指标 | 结果 |
|---|---|
| 副本文件数（不含 `.git`） | **69,542** |
| 源文件数（对账时刻） | **69,553**（快照后新增 11 个 R0 交付文件） |
| SHA-256 完全一致 | **69,540** |
| `only_in_copy`（副本有、源无） | **0** → **没有文件丢失** |
| `only_in_source`（快照后新增） | **11**，全部为 R0 期间创建的文档/工具（列表见 `copy_verification_final.txt`） |
| `content_mismatch` | **2**，均为可解释差异：① `.gitignore`（R0 主动加固，副本保存修改前版本，`pre_edit_hashes.txt` 记录原文哈希 `587ffda3…`）；② `.tmp_store/hw_server.log`（运行中服务持续追加的日志，副本为 19:38 状态） |

> 判定：**PASS（有据可查的两处预期差异）**。若 `only_in_copy > 0` 或大量 mismatch，本报告会标记 FAIL 并停止后续提交；本次不存在该情况。

### 2.4 数据库一致性快照

独立于文件复制，使用 SQLite backup API（只读源连接）生成：

| 项 | 值 |
|---|---|
| 快照文件 | `db/findy_snapshot_20261127T1950Z.sqlite`，126,435,328 B |
| 快照 SHA-256 | `b218e06f32aafd6e05fe57f33007c7b124169a62d9acee5387ccf589518863be` |
| 源文件 SHA-256 | `fbfc3b686ef2f890ae48d6bb29e40989bbf51736fbc7aff3abf9cece5abe62ed` |
| 完整性 | `integrity_check=ok`、`foreign_key_check=0`、`user_version=8`、43 表、page_size 4096、page_count 30,868、freelist 13,469 |
| 逐表行数 | `db/findy_snapshot_report.json`（含 captures 30,081、objects 407、observations 2,214 等） |

> 说明：快照与原库**文件哈希不同是正常的**（SQLite backup 会按页重写、忽略 freelist 碎片）；逻辑一致性以 `integrity_check` + 逐表行数为准，两者均已核对。另：原库仍有 **13,469 个空闲页（52.6 MiB）** 是此前清理脚本遗留，本轮**不做 VACUUM**（避免改动生产库），留待 R5 在副本上处理。

### 2.5 明确未纳入副本的目录（可再生/临时，且**原处仍在**）

`.venv`、`.venv314`、`.venv-yolo`、`.pylibs`、`.pytest_cache`、`pytest-of-Qin`、`node_modules`、`.astro`、`__pycache__`、`.tmp`、`.workbuddy`、`torchinductor_*`、`pip-install-*`/`pip-unpack-*`/`pip-ephem-wheel-cache-*`/`pip-build-tracker-*`/`pip-uninstall-*`、`.r0_work`。理由：均为依赖树/缓存/工具临时产物，重建成本低且体积占比高（约 2.0 GB）；选择它们不代表删除，原目录未被触碰。

---

## 3. 新分支

| 项 | 值 |
|---|---|
| 分支名 | **`feature/pi5-edge-architecture`** |
| 创建方式 | 从 `161125f` 直接 `git switch -c`（保留原分支与 HEAD） |
| 原分支 | `feature/product-identity-autonomy` 仍指向 `161125f`，**未删除、未 reset、未覆盖** |
| `main` | `0cc7744`，**未被修改** |
| 远端 | 未新增 remote 分支、**未 push** |
| 工作区切换损失 | 无（切换分支时工作区未提交内容全部保留；因创建分支前未做任何 checkout/reset） |

---

## 4. 基线提交

| 提交 | Hash | 规模 | 说明 |
|---|---|---|---|
| 基线 | **`bf14c362fbb7c08d173e430d1cef98791991acf1`** | 136 files, **+39,997/−854**（37 M + 99 A） | `chore: establish Pi 5 migration baseline` —— 冻结 v8 迁移前状态 |
| R0 文档 | **`4ee2de0901d2aa36b968debadbdd8c11526cf529`** | 19 files, **+9,984/−5** | `docs: adopt Pi 5 mainline and add R0 readiness assets` |
| 本报告 | 见 `git log --oneline -3` 最新一条 | — | `docs: add R0 baseline and migration readiness report` |

### 4.1 基线提交文件构成（136 文件）

| 类别 | 数量（示例） |
|---|---|
| Python 源码 | 60（`findy/refactor/**` 13、根模块 9、`tools/**` 12、`cloud/**` 等） |
| Markdown 文档 | 38（`docs/reports`、`docs/collab`、`docs/feishu-collab`、`docs/architecture`、`research/**`） |
| JSON | 14（数据集 labels 6、evidence、协议样例） |
| HTML/CSS/JS | 14（`web/**` 页面与静态资源） |
| 其他 | YAML/SQL/bat/ps1/gitignore 等 |
| 唯一二进制 | `tests/fixtures/privacy_bus.jpg`（134 KB，**公开公交场景测试图**，非用户照片） |

### 4.2 提交前检查（全部通过）

| 检查 | 结果 |
|---|---|
| `git diff --cached` 审查 | 已逐文件确认（名称/扩展名/大小） |
| 禁止内容扫描 | 无 `.sqlite`、无 `data/` 媒体、无 `models/` 权重、无 `.env`/密钥；唯一图片为公开测试图 |
| 密钥正则扫描 | 0 命中 |
| 大文件 | 最大 `web/static/app.js` 195.5 KB，无超大二进制 |
| 未使用 `git add -A` | 全程显式 pathspec（`git add -u` + 逐目录/文件清单） |
| 未使用 `reset/clean/checkout --force` | 未使用 |

---

## 5. 提交文件统计与排除文件分类

### 5.1 入库（允许类别）

| 类别 | 是否入库 | 处置 |
|---|---|---|
| 源代码（`findy/`、`tools/`、`cloud/`、`scripts/`） | ✅ | 全部入库（含未跟踪的 v8 模块） |
| 测试（`tests/**` + 公开 fixture） | ✅ | 全部入库 |
| 配置模板（`config/findy.yaml`、`objects.yaml`、`vlm.yaml`、`zones.yaml`、`*.example.json`） | ✅ | 入库；`config/findy.local.yaml` 仍忽略 |
| 技术文档（`docs/**` 的 md/json/jsonl/txt/yaml） | ✅ | 入库；证据截图/HTML 除外 |
| 数据集标注（`datasets/**/labels/*.json`） | ✅ | 入库（仅标注，不含图像） |
| 研究资料（`research/**` 的 md/py/txt） | ✅ | 入库；厂商 PDF/生成图除外 |

### 5.2 不入库（显式忽略，保留本机）

| 类别 | 内容 | 忽略规则 | 保留位置 |
|---|---|---|---|
| 数据库 | `data/findy.sqlite`（120.58 MiB）+ 备份 150 MB | `/data/`、`*.sqlite` | 本机 + 保护副本 + DB 快照 |
| 运行媒体 | `data/images|crops|originals|long_observe|memory_fifo|recordings`（3.5 GB/67k 文件） | `/data/` | 本机 + 保护副本 |
| 未打码历史原图 | `data/originals`（5,944 张/511 MiB） | `/data/` | 本机 + **独立备份并校验** |
| 模型权重 | `models/**`（713 MB）、`yolo26s.pt`（19.5 MB）、`*.pt/*.onnx/*.safetensors` | 新增规则 | 本机 + 保护副本 |
| 运行临时/缓存 | `.tmp_store`（560 MB）、`.tmp`、`pytest-of-Qin`、`pip-*`、`torchinductor_*`、`.workbuddy`、`__pycache__` | 既有+新增规则 | 本机（副本按需排除） |
| 虚拟环境 | `.venv*`、`.pylibs`（约 1.6 GB） | 既有规则 | 本机（可重建） |
| UI 证据二进制 | `docs/evidence/**` 截图/HTML/CSS/JS（约 100 MB） | 新增规则 | 本机 + 保护副本 + 已入库的 JSON 摘要 |
| 宣传站 | `brand-site/`（275 MB 含 node_modules/媒体）、`brand-site-versions`、`brand-site-pages`（含嵌套 `.git`） | 新增规则 | 本机 + 保护副本 |
| 个人聊天材料 | `tools/wx_intake/`（含 `resp*_blocks.json` 等对话来源内容） | 新增规则 | 本机 + 保护副本（**隐私，不入库、不上传**） |
| 第三方厂商资料 | `research/hardware/*.pdf`、生成图 PNG | 新增规则 | 本机 + 保护副本 |
| 本地密钥 | `data/vlm_providers.json`（明文 API Key）、`config/findy.local.yaml`、`.env` | 既有规则 | 本机（建议后续改环境变量，见 §14） |

### 5.3 是否存在"无法判断"的文件

- **无**。所有 untracked 条目均已归入上述两类；不存在既不能入库又未保留的文件。
- 唯一需要用户后续确认的：`brand-site/` 是否要作为独立仓库/纳入本仓库（当前显式忽略，源码仍在本机与保护副本）。

---

## 6. 未纳入基线的未跟踪文件（当前状态）

R0 结束时 `git status --porcelain` **无未处理条目**（工作区干净）。以下内容被**显式忽略**（`git status --ignored` 可查），仍在磁盘上：

```
data/  models/  .tmp_store/  .venv*  .pylibs/  pytest-of-Qin/  brand-site/  brand-site-versions/  brand-site-pages/
pip-uninstall-*/ pip-unpack-*/ yolo26s.pt  docs/evidence/** 文件(二进制)  research/hardware/*.pdf  tools/wx_intake/
findy-acceptance-run-1.json  findy-acceptance-run-3.json  用户调研 docx/pdf/xlsx（既有规则）
```

统计：`git status --ignored` 共 **195 个忽略条目**（其中若干为目录，实际文件数远大于此）。这些内容全部记录在 §5.2 与保护副本清单中，**不属于"丢失"**。

---

## 7. 硬件路线约束修改记录

用户于本轮明确授权解除"ESP32-S3 唯一硬件主线 / 树莓派冻结"。修改遵循"**改写生效约束 + 原文留档**"，不做无痕删除。

| 文件 | 位置 | 修改前 | 修改后 |
|---|---|---|---|
| `AGENTS.md` | `## 既有红线` | "只在 `dev/esp32-mainline` 开发…树莓派冻结；ESP32-S3 唯一硬件主线；" | 开发分支改为 `feature/pi5-edge-architecture`；删除冻结条款，改为指向"硬件路线"新章节 |
| `AGENTS.md` | 新增 `## 硬件路线（2026-11-27 更新，用户授权）` | 无 | Pi5 8GB + AI Kit + CSI/USB 为正式主线；ESP32-S3-EYE 降级为历史 M1 验证设备（归档不删）；Pi 独立运行要求；不恢复 DINOv2/OWLv2；列出 4 份架构文档入口 |
| `docs/long_term_roadmap.md` | §5 末条（原第 140 行） | "未经用户明确允许：不 push、不合并 main、**不恢复树莓派研发**、不采购硬件。" | 删除"不恢复树莓派研发"，加括号注明"2026-11-27 起已由用户授权解除，见 §6"；`不 push / 不合并 main / 不采购硬件` 保留 |
| `docs/long_term_roadmap.md` | §6 | 标题"树莓派冻结"，正文为暂停令 | 标题改为"硬件路线：Raspberry Pi 5 升级为主线（2026-11-27 更新）"；新增"当前生效决策"；**原文以引用块完整保留**并标注解除日期与理由 |
| `docs/dev_checkpoint.md` | §8 第 4 条后 | "确认在 `dev/esp32-mainline`…不恢复树莓派研发。" | 追加"2026-11-27 R0 更新（保留上文原文以备追溯）"：分支改为 `feature/pi5-edge-architecture`（HEAD `bf14c362`），解除树莓派限制，仍未授权 push/合并 main/强推/删旧分支 |

**检查结论**：与旧硬件路线相关的约束共 3 处（`AGENTS.md`、`docs/long_term_roadmap.md`、`docs/dev_checkpoint.md`）；历史审计/checkpoint/报告类文档（`docs/BASELINE_AUDIT.md`、`docs/audit/*`、`docs/reports/*`）属于**历史记录**，未改写（保留原貌以便追溯）。

**本阶段未做**：未修改摄像头采集实现、未改 ESP32 固件、未连接/重置硬件、未安装 Pi 依赖、未启动长期采集。

---

## 8. 历史未打码照片盘点与备份

详见 `docs/privacy/historical_unredacted_media_inventory.md`；清单 `docs/privacy/historical_media_backup_manifest.csv`（5,944 行）。

### 8.1 盘点

| 项 | 值 |
|---|---|
| 目录 | `data/originals/YYYY/MM/DD/`（全部 `2026/11/22` 5,094 + `2026/11/23` 850） |
| 文件 | **5,944**，全部 `.jpg`，**535,900,904 B（511.07 MiB）** |
| 完整性 | PIL 全部可解码，**0 损坏 / 0 空文件** |
| 重复 | **0 组**（5,944 个唯一 SHA-256） |
| DB 引用 | `captures.original_path` **5,934** 条，全部命中文件（0 断链）；**10 个文件未被引用**（孤儿） |
| 路径形态 | 相对路径 + 反斜杠（无盘符绑定）；**移动文件会立即造成 5,934 条引用断链** |
| 上传/服务入口 | VLM 只读 `file_path`/`enhanced_path`；API 图片端点不服务该目录；cloud 只同步元数据 → **当前不会被自动上传** |
| 未来风险 | `privacy.store_original=true`（默认值）与 `retain_original` 请求参数仍可继续产生新原图 |

### 8.2 备份（已完成）

| 项 | 值 |
|---|---|
| 时间/方式 | 2026-11-27 20:06，`robocopy /E /COPY:DAT`（复制，不移动、不重编码） |
| 目标 | `D:\Findy_R0_protection\20261127T1935\privacy_originals\`（仓库外） |
| 结果 | 5,944/5,944 文件；535,900,904/535,900,904 B；FAILED 0 |
| SHA-256 | 逐文件比对 **5,944 PASS / 0 FAIL / 0 MISSING** |
| 原文件 | **未移动、未删除、未改权限** |

### 8.3 隔离状态：`BLOCKED / AWAITING USER INPUT`

因移动会断链、删除/重编码未授权，本轮**未执行隔离**。已给出三方案（A 只读封存+配置固化；B 移动+DB 映射；C 加密归档），推荐 **A**（零断链、可回滚），等待用户选择。详见隐私报告 §5。

---

## 9. Ground Truth 数据集准备状态

**状态：`BLOCKED / AWAITING USER DATA`** —— 真实素材 0 张照片、0 段视频、0 条标注。

| 交付物 | 内容 | 状态 |
|---|---|---|
| `docs/testing/ground_truth_dataset_protocol.md` | 采集规范（机位/光照/相机/时长/12 步脚本）、命名、字段表、8 类事件、遮挡等级与可见性状态机、双标+仲裁门控、6 项指标定义与 TP 匹配规则、隐私红线 | ✅ 完成 |
| `tests/fixtures/ground_truth/README.md` | 目录用途、放素材步骤、命名速查、评估命令（工具已实现，见下） | ✅ 完成 |
| `tests/fixtures/ground_truth/manifest.csv` | **仅表头**（14 列），空表即"尚未采集" | ✅ 完成 |
| `tests/fixtures/ground_truth/{images,videos,annotations}/` | 空目录 + `.gitkeep` | ✅ 完成（无任何素材） |
| `tests/fixtures/ground_truth/protocol/annotation_schema.json` | draft-07 JSON Schema（session/objects/events/frames，enum+必填+条件校验） | ✅ 完成（已用 `jsonschema` 校验通过） |
| `tests/fixtures/ground_truth/protocol/event_types.md` | 8 类事件定义与易混淆对照 | ✅ 完成 |
| `tools/eval_ground_truth.py` + `tests/test_ground_truth_metrics.py` | 指标计算实现（Recall/Precision/DER/Latency/Identity/Occlusion Recovery）+ 11 个单元测试；空 GT 时**拒绝出报告**（返回码 2） | ✅ 完成，11/11 通过 |

**未做（按约束）**：未生成任何图片/视频；未编造标注；未用合成数据冒充真实数据；未把静态照片当作动态事件验收。

**需要用户提供**：基线照片（10–20 张，含遮挡/反光/线缆/分区）、连续视频（≥3 段 × 5 min，1080p，含放置/拿起/移动/遮挡/揭示/复位）、光照组合（白天/夜间/台灯/背光）、是否允许拍摄本人桌面。

---

## 10. Identity 外观向量研究结论

详见 `docs/architecture/identity_appearance_embedding_research.md`（586 行、4 张 Mermaid、113 处代码引用）。

### 10.1 现状审计（代码证据）

- v8 打分：`0.35 文本 + 0.25 颜色 + 0.15 区域 + 0.10 同相机 + 0.10 bbox IoU + 0.05 时间`（`findy/refactor/identity.py:115-167`），**不使用任何 embedding**（`observations` 表无向量列，`tests/test_v8_architecture.py:371` 用 AST 禁止 refactor import 旧模型）。
- 自动关联门槛 0.82、候选 0.62、margin 0.08（`findy/config.py:180-186`）。

### 10.2 三个可复现的硬缺陷

| # | 缺陷 | 量化 | 影响 |
|---|---|---|---|
| 1 | **跨区域移动后身份断裂** | `region=0 且 IoU=0` 时分数上限 **0.75 < 0.82** | 物品换区后**不可能**自动恢复身份，只能落候选 |
| 2 | **文本主导** | 反解：文本相似度 **< 0.771** 即使其余满分也过不了 0.82 | 中文描述措辞变化即掉出自动关联 |
| 3 | **margin is None 放行** | 候选唯一时无 margin 约束（`identity.py:244`） | 只有 1 个对象时可能误挂 |

### 10.3 方案（研究结论，未实施）

- 首选 **MobileNetV3-Small ONNX**（224²，576-d，2.54 M 参数/9.8 MB；`onnxruntime` 已在 `requirements.txt`，零新依赖）；
- 存储：新增 `observation_embeddings` + `embedding_models` 表（**不改 `observations`**），零新依赖；
- 召回：SQL 时间窗 + 区域/类别预筛 → numpy 暴力 kNN；
- 门控纪律：**未标定前禁止替换线上 `_score`/阈值**；R4 只做"门控 + kNN 召回 + 只出候选"，度量学习推迟并设 **AUC ≥ 0.85** 启动门槛；
- 不恢复 DINOv2/OWLv2；**第一版不上 NPU**（HailoRT 4.24/DFC 仅 x86，Pi 上只推理）；
- `last_seen_position`（真实观察，单调）与 `estimated_position`（独立预测表）严格分离，预测永不写回真实观察。

---

## 11. Pi 5 目标架构与 API 契约

详见 `docs/architecture/pi5_desktop_target_architecture.md`（377 行、5 张 Mermaid）与 `docs/architecture/pi5_desktop_api_contract.md`（450 行、3 张 Mermaid）。

### 11.1 架构要点

- 四域：**Edge Core（Pi）** / Cloud Intelligence（VLM） / Business Core（Observation/Identity/Object/Memory/Search） / Desktop Client（Tauri 2）。
- Edge Core 十模块：Camera Service、Local Vision Engine、Change Detection、Event Manager、Reference Frame Manager、Privacy Processor、Keyframe Selector、Upload Scheduler、Local Database、Edge API；其中 3 个复用现有实现（隐私/DB/API），7 个新增。
- **以事件（event）而非帧作为上传与记录单位**；新增 `change_events`、`reference_frames`、`observation_embeddings`、`position_estimates` 四张表（schema v8→v9），明确 `observation_embeddings` **不是 DINOv2**。
- 双图 VLM 复用**已存在但未接入**的 `image_bytes_b` / `VLM_PAIR_PROMPT`（`findy/vlm/providers.py:73-93,154,576-583`，已有测试 `tests/test_vlm_pair.py`），不新造协议。
- 媒体红线：原图只驻留内存、落盘必打码、fail-closed；`/opt/findy/data/{images,crops,originals,reference,events}`。
- 桌面端：Tauri 2 **方案 A（窗口直连 Pi Web UI）** 为首选，前端 0 行改动；配对码→`device_token`（服务端存哈希）+ 同源 Cookie 让现有 10 页通过鉴权；方案 B（前端打包）推迟。

### 11.2 API 契约要点

- 版本与兼容：`/api/v2/health` 返回 `architecture` 与 `schema_version`；破坏性变更升 v3。
- 认证：6 位配对码 → 长期 token（Bearer + 同源 Cookie）；未授权 401；局域网默认拒绝。
- 端点表覆盖 health/status、captures、events（新增）、observations、objects、identity candidates/claim/reject、service 控制、settings、device/pair、backup/export、migration/status；统一错误结构与幂等约定（idempotency key、dedupe_key）。
- 迁移期双轨：保留现有页面依赖的 `/api/*` 只读与 `/api/v2/*`，明确下线条件。

> 本阶段只做设计，**未实施**任何采集层、桌面端或事件层改动。

---

## 12. R1–R7 阶段计划

详见 `docs/architecture/findy_r1_r7_stage_plan.md`（496 行、2 张 Mermaid、30 张表）。按用户给定编号（**R4=Identity 升级，R5=数据迁移**；与此前审计文档的 R4/R5 次序不同，以本任务编号为准）。

| 阶段 | 内容 | 前置条件 | 工作量 | 关键验收（可证伪） |
|---|---|---|---|---|
| **R0** | 工作区保护与基线固化 | 用户授权 | 1–2 人日 | 本报告 §16 |
| **R1** | Pi5 系统、摄像头、独立采集服务 | Pi 实机 + 用户登录授权 + 系统安装许可 | 6–10 | 两路取帧 ≥30 min 无丢帧（<1%）；完整 采集→隐私→落盘→DB 闭环；温度/降频记录 |
| **R2** | 本地混合变化检测（相似度+运动区域+评分） | R1 + **真实复杂桌面连续视频 + GT** | 12–18 | Recall ≥95%（小物品 ≥90%）、FPR ≤5/h；PC/Pi 同 GT 结果一致（差 ≤5%）；光照不误报 |
| **R3** | before/after 双关键帧 + 隐私链路 | R2 + 上传授权策略 | 9–14 | 每事件唯一 event_id、双图 schema 合法率 ≥95%、重复上传 0、未授权 0 上传、隐私失败 0 落盘 |
| **R4** | Identity 外观向量与时序关联 | R2/R3 + ≥300 对标定集 + 用户授权 | 8–12 | 同款区分准确率提升、ID-switch 率下降；且**未标定前不改线上阈值**（影子模式 2 周） |
| **R5** | 数据库/媒体路径/历史数据迁移 | R0 备份 + 用户确认原图处置 | 5–8 | 43 表行数一致、覆盖率 72.9%、断链 0、`integrity_check=ok`、回滚演练成功 |
| **R6** | Windows Tauri 桌面端 | R1 在线 + 配对方案确认 | 8–13 | 安装/托盘/自启/通知；IP 变化 3 步内恢复；关闭桌面不影响 Pi；未授权 401 |
| **R7** | 长稳、断网恢复、端到端验收 | R3–R6 | 6–10 | 24h 无重启、RSS 无增长；断电 3 次恢复；拔插 20 次恢复；磁盘满只读降级 |

**合计：55–87 人日（约 2.5–4.5 人月）**，假设 1 名工程师 + 用户配合硬件、Pi 端不接 NPU。

---

## 13. 测试执行结果

| 项 | 结果 |
|---|---|
| 收集 | `pytest --collect-only -q` → **392 tests collected**（基线 381 + R0 新增 11），exit 0 |
| R0 新增测试 | `tests/test_ground_truth_metrics.py` **11 passed**（合成样例仅用于验证指标实现，已标注） |
| 定向回归 | `tests/test_ground_truth_metrics.py + test_db.py + test_config_util.py + test_matcher.py + test_v8_architecture.py + test_identity_claim.py` → **56 passed / 0 failed**（3,052 warnings，主要为 FastAPI `on_event` 弃用） |
| 全量测试 | **NOT VERIFIED（本轮未执行）**：约束要求避免长跑与副作用；且 `test_privacy_superres.py`/`test_superres_chain.py` 依赖未入库的 ONNX/FSRCNN 模型，干净环境下会失败而非 skip |
| 未运行测试的风险 | 采集层/变化检测/Pi 兼容/Tauri 仍**零测试覆盖**（与上一轮审计一致） |

---

## 14. 风险、阻塞与未验证事项

### 14.1 阻塞（BLOCKED / AWAITING USER INPUT）

| # | 事项 | 状态 | 需要什么 |
|---|---|---|---|
| B1 | Pi5 登录、系统安装、相机枚举、AI Kit 版本确认 | `BLOCKED`（无设备访问） | 用户提供 Pi 访问方式或现场操作 |
| B2 | 历史未打码原图隔离（移动/加密/删除） | `BLOCKED`（移动会断链 5,934 条引用） | 用户在 A/B/C 方案中选择 |
| B3 | 复杂桌面照片 + 连续视频 + GT | `AWAITING USER DATA` | 按 §9 清单提供素材 |
| B4 | Tauri 配对码在无屏 Pi 上的分发方式 | `AWAITING USER INPUT` | 用户选择（屏幕/U 盘/手机/二维码） |
| B5 | 宣传站 `brand-site/` 是否入库 | `AWAITING USER INPUT` | 用户决定（当前显式忽略） |
| B6 | 是否允许后续 push 到远端 | 未授权 | 明确指令 |

### 14.2 未验证（NOT VERIFIED）

Pi OS/内核/驱动/内存、CSI 相机实测、USB 相机实测、AI Kit 型号与 PCIe 协商、Hailo 软件栈、Pi 上 OpenCV/ONNX 依赖与耗时、双摄并存、全量测试通过率、Tauri 打包体积、双图 VLM 真实准确率与成本、历史原图内容敏感性（按隐私最小化未抽检）。

### 14.3 本次发现的新风险（需在 R1 前处理）

| # | 风险 | 证据 | 建议 |
|---|---|---|---|
| N1 | **旧写接口未完全封死**：`POST /api/service/pause|resume|stop`、`/api/device/connect`、`/api/source/reset` 在 `legacy_api_enabled=false` 下仍可执行，可拉起旧采集线程与 v8 抢设备 | `findy/api.py:273-294` 白名单仅 6 空前缀 vs `:2457-2679` 的写端点 | R1 前改为"默认拒绝 + 显式保留清单" |
| N2 | **VLM API Key 明文落盘** | `data/vlm_providers.json` 含 `api_key` 字段（`findy/refactor/vision.py:73-93` 读取） | 迁移到环境变量/密钥文件（600 权限），Pi 上不得复用该文件 |
| N3 | **默认配置会继续产生未打码原图** | `findy/config.py:143` `store_original=True`（旧链路）；`/api/capture?retain_original=true` | 与隐私方案 A2 一并固化 `false` |
| N4 | 主库 52.6 MiB 空闲页 | `freelist_count=13,469` | R5 在副本上 VACUUM，不在生产库上做 |
| N5 | 11 个未跟踪测试依赖未入库模型 | `test_privacy_superres.py`、`test_superres_chain.py` 无 skip 保护 | R1 前加 skip 或纳入模型清单 |

---

## 15. 远端操作声明

- **未 push**、未 fetch、未创建远端分支、未修改远端；
- 未合并 `main`、未变基、未 amend 已推送提交、未 force-push；
- 未删除任何分支（`feature/product-identity-autonomy`、`dev/esp32-mainline`、`main`、`develop` 等均保持原指向）；
- 未执行 `git reset --hard`、`git clean -fd`、`git checkout --force`；
- 所有提交仅存在于**本地** `feature/pi5-edge-architecture` 分支。

---

## 16. R0 验收对照表

| R0 要求 | 状态 | 证据位置 |
|---|---|---|
| 重新审计当前状态（分支/HEAD/status/staged/size/数据库/媒体/.gitignore/进程/用户未提交工作） | ✅ | §1 |
| 建立保护副本（tracked+untracked、内容、相对路径、时间戳、清单、SHA-256、HEAD 记录、仓库外、不上云） | ✅ | §2 |
| 检查并分类文件（源码/测试/配置/文档/DB/媒体/缓存/日志/模型/密钥/临时产物） | ✅ | §5 |
| 创建新分支 `feature/pi5-edge-architecture`，保留旧分支 | ✅ | §3 |
| 基线提交（审查 `git diff --cached`、无敏感数据、hash/统计/排除项） | ✅ | §4、§5 |
| 硬件路线约束落地（改文档、保留历史、新增边界与路线；不改采集/固件/硬件） | ✅ | §7 |
| Identity 外观向量研究文档（代码证据、轻量方案、存储版本、kNN、融合、混淆、遮挡、模型更新兼容） | ✅ | §10 + 研究文档 |
| 历史隐私照片盘点 + 隔离/备份方案 + 备份校验 | ✅ 盘点/备份；隔离 BLOCKED | §8 + 隐私报告 |
| Ground Truth 目录/规范/manifest/指标设计（不得伪造） | ✅（数据集 BLOCKED） | §9 |
| 迁移路线与接口契约（模块责任/数据流/API/状态机/DB 归属/媒体路径/恢复） | ✅ | §11 + 两份文档 |
| R1–R7 规划（前置/内容/文件/风险/工作量/验收/回滚） | ✅ | §12 + 阶段计划 |
| 最终报告（15 项内容） | ✅ | 本文件 |
| 明确未 push | ✅ | §15 |

---

## 附录 A：关键命令与证据索引

| 证据 | 位置 |
|---|---|
| 原始 Git 状态 | `D:\Findy_R0_protection\20261127T1935\manifests\git_state_original.txt` |
| 副本清单/对账 | `manifests/workspace_manifest.csv`、`source_manifest.csv`、`copy_verification_final.txt` |
| 编辑前文件哈希 | `manifests/pre_edit_hashes.txt` |
| DB 快照与报告 | `db/findy_snapshot_20261127T1950Z.sqlite`、`db/findy_snapshot_report.json` |
| 原图备份清单 | `manifests/historical_media_backup_manifest.csv`（与 `docs/privacy/` 同名文件） |
| 保护副本说明与恢复步骤 | `D:\Findy_R0_protection\20261127T1935\README.md` |
| 基线提交 | `git show --stat bf14c362` |
| R0 文档提交 | `git show --stat 4ee2de0` |
| 复跑校验 | `python <root>\scripts\verify_copy.py <src> <copy> <out> --exclude ...`（见 README） |

## 附录 B：本阶段新增/修改的文件清单

| 文件 | 类型 |
|---|---|
| `AGENTS.md`、`docs/long_term_roadmap.md`、`docs/dev_checkpoint.md` | 修改（硬件路线，保留原文） |
| `.gitignore` | 修改（保护规则加固） |
| `docs/architecture/identity_appearance_embedding_research.md` | 新增 |
| `docs/architecture/pi5_desktop_target_architecture.md` | 新增 |
| `docs/architecture/pi5_desktop_api_contract.md` | 新增 |
| `docs/architecture/findy_r1_r7_stage_plan.md` | 新增 |
| `docs/testing/ground_truth_dataset_protocol.md` | 新增 |
| `docs/privacy/historical_unredacted_media_inventory.md`、`historical_media_backup_manifest.csv` | 新增 |
| `tests/fixtures/ground_truth/**`（README、manifest.csv、protocol/*、空目录 .gitkeep） | 新增 |
| `tools/eval_ground_truth.py`、`tests/test_ground_truth_metrics.py` | 新增 |
| `docs/architecture/findy_r0_baseline_and_migration_readiness.md` | 新增（本报告） |
| 仓库外保护副本（`D:\Findy_R0_protection\20261127T1935\`） | 新增（非 Git） |