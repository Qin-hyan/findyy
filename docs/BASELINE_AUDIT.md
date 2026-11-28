# Findy 技术现状基线报告（第一轮 · 阶段 0 结论）

- 报告时间：2026-11-16（Asia/Shanghai）
- 研发分支：`dev/esp32-mainline`（从 `feature/findy-brand-site` HEAD `a4ee6d4` 切出，未 push、未合并 main）
- 本轮提交：`04bc222` 契约修复 → `000683d` 数据集基建 → `920bc48` 云端骨架 → `52c8750` 视觉基线（详见 §8）
- 判定口径：**PASS**=有真实证据 / **FAIL**=实际测试失败 / **NOT VERIFIED**=尚未验证 / **DEMO_SIMULATED**=明确标记的模拟能力
- 详细证据见：`docs/audit/firmware_baseline.md`、`docs/audit/vision_baseline.md`、`docs/audit/web_pages.md`、`docs/audit/cloud_baseline.md`、`docs/DATASET_SPEC.md`

---

## 1. 项目真实现状（一句话）

**Findy 当前不是“有视觉能力的 ESP32 产品”，而是“ESP32 拍照 + PC 端视觉记忆 MVP + 无云端 + 四页展示型网页”。**
真实可运行的链路是：ESP32-S3-EYE 拍一张 800×600 JPEG → 本机 FastAPI（127.0.0.1:8765）拉取 → OWLv2 检测 + DINOv2 外观向量 → 按分数决定“匹配旧物品/新建物品” → 写入本机 SQLite → 中文查询与网页展示。
云端、用户账户、多用户、鉴权、真实设备端推理、长期可靠性，**均不存在或未验证**。

### 1.1 仓库与 Git

| 项目 | 实测 | 证据 |
|---|---|---|
| 主仓库 | `D:\Findyy`，remote `origin https://github.com/Qin-hyan/findyy.git` | `git remote -v` |
| 分支 | `dev/esp32-mainline`（研发分支）；`main` 未改动、未合并 | `git branch -a` |
| 本轮开始前状态 | 仅未跟踪文件，无已跟踪文件被修改 | `git status` |
| 已跟踪文件 | 154 个；`web/ 45`、`docs/ 31`、`findy/ 18`、`tools/ 16`、`tests/ 12`、`assets/ 9`、`scripts/ 5` | `git ls-files` |
| 固件仓库 | **独立本地仓库** `D:\Findy-Firmware`，分支 main，**无 remote**，工作区干净，10 个提交，HEAD `8294b4d` | `git -C D:\Findy-Firmware ...` |
| 主仓库 C/H 源码 | **0 个**（固件不在主仓库） | `git ls-files '*.c' '*.h'` |
| 本机 Python | `.venv314`（Py3.14，torch/transformers/fastapi/pytest 齐全）；`.venv` 为空；Anaconda 也有依赖 | 实测 |
| 基线测试 | `pytest tests -q` → **135 passed**（本轮新增数据集 27 项 + 验收契约 3 项） | 实测 |

### 1.2 状态分类总表

| 能力 | 状态 | 说明 |
|---|---|---|
| ESP32 图像采集（800×600 JPEG，真实设备历史 100/100） | **PASS（历史证据）**；当前设备 **NOT VERIFIED** | 本轮未上电；固件代码与历史 JSON 自洽 |
| ESP32→PC 图像传输（HTTP `/api/capture` + `/api/photo?seq`） | **PASS（代码+历史真机）** | seq 校验、JPEG 校验、字节数校验 |
| 物品检测（OWLv2 开放词表） | **部分实现** | 可检出键盘/笔记本/手机/鼠标等；真实抓拍 20 次检出中键盘 12 次，手机 2 次实为纸巾盒、笔记本 1 次实为桌面（误检） |
| 实例识别（同一物品的不同实例） | **未实现** | 只有外观相似度；无实例级注册/照片/多视图 |
| 身份关联（是否曾经出现过） | **部分实现但存在结构性缺陷** | 加权分数 + 三态；实测重复出现时 50% 新建 track（见 §4） |
| 物品记忆存储（SQLite：captures/detections/tracks） | **PASS（本地）** | 无 session/生命周期/过期/合并原型 |
| 中文自然语言查询 | **部分实现** | 规则解析；“数量”直接数 track，会被重复 track 抬高 |
| 网页展示（6 页） | **部分实现/存在不真实内容** | 真实 DB 数据 + 静态装饰混用；四产品页职责重叠（见 §6） |
| 用户账户/多用户/鉴权 | **未实现** | 单机单用户，127.0.0.1 |
| 云端服务 | **本轮从 0 建立可运行骨架**，真实设备未接入 | `cloud/` 41 测试通过；见 §5 |
| 数据集/标注/划分/评估 | **本轮从 0 建立基础设施**；真实标注不足 | 12 张真实图，6 张 AI 初标、0 张人工 verified；见 §3 |
| 设备端推理/追踪/云台/OTA/TLS | **未实现（固件明确不包含）** | 静态证据 |
| 长期稳定运行/断线恢复/容量管理 | **未实现/未验证** | 只有 100 次抓拍历史证据 |

---

## 2. ESP32 识别流程与关键技术缺陷

### 2.1 真实流程（已核实）

```
ESP32-S3-EYE (OV2640, JPEG, 800×600, q=10, fb_count=3, PSRAM)
  └─ HTTP server :80（无鉴权/TLS）
       ├─ POST /api/capture      → 同步拍一帧，返回 capture 记录 + 统计
       └─ GET  /api/photo?seq=N  → 返回最新 JPEG（X-Capture-Seq 校验；seq 不符 404）
PC 本机 findy（127.0.0.1:8765）
  └─ Esp32Source.probe/capture → 保存原图 → OWLv2 检测 → 裁剪 → DINOv2 embedding
       → 同类别 active track 逐个打分 → matched / ambiguous / new → SQLite
网页 → 读取本机 API → 展示
```

- 设备端抓拍：历史实测设备端 `latency_ms` 60/60.7/62ms（含固定 60ms 等待），客户端完整请求中位 437ms。
- PC 端单帧：真实 12 帧实测 `detect_ms` 4726/5321/6237ms，`process_ms` 4734/5468.5/6500ms（min/median/max，机器负载相关；历史同机 6.6–14.8s）。**瓶颈在 PC CPU，不在 ESP32 抓拍。**
- **设备端没有任何 AI 推理**：无模型依赖、无 TensorFlow/ESP-DL、无追踪/云台/云/SD/DB/OTA/TLS/设备认证。

### 2.2 关键技术缺陷（有证据）

| # | 缺陷 | 证据 | 影响 |
|---|---|---|---|
| F1 | `/api/status` 拍摄统计键名不一致：固件 `captures` vs 主仓库读 `stats`，真实导出 `capture_stats` 全 null；测试桩也用 `stats` 所以未发现 | `web_server.c:180`、`acceptance.py:124`、真实导出 `local_only/findy-acceptance-run-3.json:50-53` | **本轮已修复**（`04bc222`，兼容两键 + 3 个契约回归测试） |
| F2 | 图像质量不稳定：12 张真实抓拍中 3 张 Laplacian 方差仅 ~43（其余 339–907），且这 3 张 DB 中 0 检测；2 张过曝像素 5.67%/7.45% | `docs/audit/firmware_baseline.md §3` | 坏帧直接进入视觉管线；无质量门控/重拍 |
| F3 | 无 EXIF/无 boot_id；设备重启 seq 归零，靠主仓库 sha 启发式兜底 | 同上 §3.6、`db.py:182-210` | 单图无法自证时间/来源；证据链弱 |
| F4 | 固件 Wi-Fi 断线立即重连，无退避/上限；相机异常无自动恢复；`/api/photo` 发送持全局锁 | 同上 §2.4、§2.2.4、§2.3 | 重连风暴、慢客户端阻塞、故障需人工重启 |
| F5 | 无鉴权/TLS：局域网任意主机可拍照/读图；无 OTA/配网/NVS 持久化 | 同上 §2.3、§2.6 | 隐私与可运维风险 |
| F6 | 识别准确率低：真实抓拍 20 次检出中，手机 2 次均为纸巾盒误检、笔记本 1 次为桌面假阳性；键盘占 12 次 | `docs/audit/vision_baseline.md §3` | 类别错误直接污染身份关联 |
| F7 | 小物体/低分辨率：800×600 对按键/小物品偏小；无 ROI/分块/多尺度/增强 | 固件参数 + 真实图 | 阶段 2 问题 A 的核心 |

---

## 3. 数据集是否存在及其质量

**结论：本轮之前不存在任何可用的“数据集 + 标注 + 划分 + 评估”闭环。** 本轮建立 v0.1.0 基础设施，但真实标注仍不足以支撑精度结论。

| 项目 | 实测 |
|---|---|
| 真实 ESP32 抓拍 | **12 张**（任务描述 11 张；磁盘为准），800×600，同一桌面同一机位，2026-10-29 04:25–17:20Z，含 3 帧全遮挡黑帧 |
| 原始图 | 保留在 `data/datasets/real_esp32_m1/raw/`（gitignored，不进远程） |
| 标注 | **6 张 AI 辅助初标**（来自旧验收 DB 的 OWLv2 检测；`annotator=ai_assisted`、`verified=false`、notes 标注待人工复核），共 15 实例；**6 张未标注；0 张人工 verified** |
| 类别/实例/身份 | 已区分三级 ID；但初标的 `identity_id` 继承旧 DB 的重复 track，**不能当身份 GT** |
| 场景条件 | lighting/occlusion/distance 全部 `unknown`（未记录，不伪造） |
| 划分 | 7 个 burst → train 7 图 / val 3 / test 2；相邻帧不跨 split；temporal re-ID gallery 2 / query 2 |
| 评估脚本 | `tools/eval_dataset.py`：完整性/泄漏检查 + 检测 P/R/mAP@0.5/小目标 Recall；**当前真实指标 = NOT_VERIFIED（无 GT 检测结果）** |
| 演示数据 | `data/demo_frames` 6 张为 COCO 公开图合成，明确 **DEMO_SIMULATED**，不进入真实数据集 |
| 前期“指标” | `tools/compute_demo_metrics.py` 只统计回放 track，不是 GT 评估；历史报告中的“6/6、12 track”等不能当精度 |

评估指标实现本身有确定性测试（构造数据 mAP@0.5=0.75、micro P/R=1.0/0.75、小目标 Recall=1.0）；**但数据集太小、无人工 GT，不能对外声称任何真实精度。**

---

## 4. 物品身份关联当前实现情况（用户最关心的“重复出现被当成新物品”）

### 4.1 当前实现（代码事实）

- 类别识别 → OWLv2；实例外观 → DINOv2 CLS embedding；身份关联 → **同类别 active track 逐个打分**，取最高分。
- 分数 = 0.70×外观 + 0.15×颜色 + 0.10×区域 + 0.05×新鲜度 + 0.15×空间 IoU bonus；`accept=0.82`、`uncertain=0.70`。
- `score≥0.82` → matched（EMA 更新原型，α=0.2）；`0.70–0.82` → **ambiguous 但仍新建 track**（只记录候选）；`<0.70` → new（新建）。
- 没有 margin、没有全局匹配、没有 session/生命周期/过期、没有 ID switch 记录、merge 只搬 detections 不合并原型、feedback 无闭环、生产路径未复用已测试的 `pick_best`。

### 4.2 实测（真实 ESP32 图像，协议 B：前 6 帧建库，后 6 帧“真实重现”）

| 指标 | 实测 |
|---|---|
| round2 查询检出 | 10 次 → matched 5 / ambiguous 2 / new 3 |
| **新建 track** | **5 个**（其中 4 个落在已有真实物品上） |
| 一台笔记本最终 track 数 | **4 个 track / 1 台实物** |
| 一只鼠标最终 track 数 | 2 个 track / 1 只实物 |
| 遮挡/离场重现 5 次事件 | 2 次延续、**3 次新建（60%）** |
| 阈值敏感性 | 0.70 → 多 1 次匹配但出现两台白键盘互认（FAR 1/6）；0.75–0.82 matched 恒 5/10；0.85 → 新建 6；0.90 → 新建 9。**调阈值无法修复** |
| 历史真机 session DB 旁证 | 10 captures → **12 tracks**；同一台笔记本被拆成 7 条 track |

**结论：用户反馈的“同一物品重复出现被识别为新物品”已被真实数据复现并有量化证据；根因是类别硬切分候选池 + 灰区也新建 + 无 margin + 无生命周期，不是阈值。**
同时，“同图重复跑两轮”会显示 20/20 matched 的“完美假象”——现有验收判据（同一 track 跨 ≥2 帧）无法发现同一物品多条 track，存在**虚假 PASS 风险**，必须升级判据。

---

## 5. 云端现有基础与待开发内容

**本轮之前：完全没有云端。** 主服务 32 个 `/api` 路由全部本地、13 张本地表、无用户/设备注册、无 token/JWT、无认证依赖、无同步/云模型/对象存储/TLS；固件 `main/main.c:7` 明确 cloud upload out of scope。

**本轮已实现（真实可运行，`cloud/`）：**

| 已实现 | 未实现（如实） |
|---|---|
| 设备注册（服务端签发 ID + 一次性 token + 配对码，只存 sha256） | 真实 ESP32 设备上报（固件尚无云客户端） |
| 设备/用户认证、权限隔离、绑定、可撤销 authorization | 云端视觉模型调用/低置信样本复核 |
| 观测上报（拒绝整图、ROI 仅元数据）、幂等去重 | ROI 小图/对象存储（S3/OSS） |
| 物品档案/列表/详情/时间线、级联删除 | TLS（需外部反代）、完整账户体系/密码 |
| 统一错误结构、`/api/v1` 版本、默认只监听 127.0.0.1 | 限流/审计日志/静态加密/备份/PostgreSQL、设备吊销 |
| **41 个离线 pytest 通过**，真实 uvicorn 临时端口 8799 e2e 走通 | 网页端接入云端（当前网页只读本机 API） |

云端演示链路尚未完成“ESP32→服务端→云端→网页”的真实闭环，**当前产物是真实可运行的服务骨架，不是已完成的云端产品**。

---

## 6. 四个网页功能职责分析（当前）

详见 `docs/audit/web_pages.md`（704 行，含逐行证据与 IA 方案）。核心结论：

| 页面 | 当前真实职责 | 主要问题 |
|---|---|---|
| `/` 首页 | 品牌 Hero + 搜索入口；**无产品数据** | 与“今天有什么变化”的用户任务脱节 |
| `/observe` 最近观察 | 最新一帧大图 + 识别摘要 + 6 条迷你历史 + 抓拍按钮 | 与 timeline 同源；静态写死“真实设备/src-esp32”但实际是 replay |
| `/search` 找找物品 | 未输入时默认渲染 `/api/objects` 全库列表；输入后变回答页 | “查找”默认变成“物品库”；与 items 同源同字段 |
| `/items` 我的物品 | 同一批物品的 **3D 球体（30 tile）+ 网格（6）双视图** + 详情弹层 | 同页重复；无来源标识；无编辑入口 |
| `/timeline` 观察时间线 | 同一批抓拍的 12 条时间线 + 展开证据 | 与 observe 重复；N+1 请求 |

- 四页“像同一个功能”的直接原因：**同一顶栏/背景/标题/卡片语言 + 同一份 `/api/objects` 与 `/api/captures` 的四种容器**（球、网格、列表、时间轴），不是任务差异。
- 不真实内容：observe 静态来源徽标、items 无来源 badge、“全部设备/最近发现/最近优先”静态控件、search 默认全库当查找、observe 请求失败伪装成“还没有抓拍记录”、workbench 静态示例回答。
- 推荐新 IA：`/` 今天（变化+待确认）、`/items` 物品库（改名/合并/确认/登记）、`/search` 查找（结论+证据优先）、`/log` 日志（系统事件 vs 我的记录）、`/settings` 设备与设置；`/workbench` 退回内部验收。需新增 `summary/today`、`review/pending`、`events` 等接口。

---

## 7. `.gitignore` 处理结果

| 要求 | 执行结果 |
|---|---|
| 检查文件实际存放路径 | 8 份调研资料均在仓库根目录（`D:\Findyy\`） |
| 精确忽略规则 | `.gitignore` 新增 8 条根路径精确规则（`/Findyy_一页纸结论_2026-10.docx` 等）；另加同类 2026-11 调研产物 5 条 |
| 是否已被跟踪 | **是，8 份全部已被跟踪，且历史版本已在 `origin/main`** |
| 取消跟踪但保留本地 | `git rm --cached` 8 份；本地文件全部存在（逐个验证大小） |
| 验证 | `git ls-files --error-unmatch` 全部 untracked-ok；`git check-ignore -v` 命中 `.gitignore:32-39` |
| 未删除文件 | 是（大小与内容未变） |
| 未忽略整目录 | 是，只忽略精确文件名；`docs/`、`reports/`、`data/` 未被整体忽略 |
| 未 push / 未合并 main | 是 |
| **遗留风险（必须知道）** | 这 8 份文件已在 `origin/main` **历史提交中**；从索引移除只阻止未来跟踪，**不会从远端历史删除**。彻底清理需 rewrite history + force push，破坏性操作，**未执行，需用户明确授权** |
| 其他同类未跟踪私料 | `Findy_Intelligent_Vision_Deep_Research_V1.md` 等已加入忽略；`report.md`、`research/notes.md`、`assets/charts`、`scripts/build_*` 仍被跟踪（用户未列入清单），**未擅自处理，待用户决定** |

---

## 8. 当前研发分支和代码修改情况（本轮提交）

分支：`dev/esp32-mainline`（基于 `a4ee6d4`），**未 push、未合并 main**。

| 提交 | 内容 | 关键文件 |
|---|---|---|
| `04bc222` | 修复设备状态契约（F1）+ 3 个契约回归测试 + `.gitignore` `.tmp_store/` | `findy/acceptance.py`、`tests/test_acceptance.py` |
| `000683d` | 数据集规范/清单/划分/评估/标注工具 + 27 测试 | `datasets/`、`tools/dataset_manifest.py`、`tools/eval_dataset.py`、`tools/label_tool.py`、`tools/build_dataset.py`、`tests/test_dataset_*.py`、`docs/DATASET_SPEC.md` |
| `920bc48` | 最小可运行云端服务（设备认证/绑定/授权/上报/档案/时间线/删除）+ 41 测试 | `cloud/`、`docs/audit/cloud_baseline.md` |
| `52c8750` | 真实抓拍视觉/身份基线测量工具与报告 | `tools/vision_baseline.py`、`docs/audit/vision_baseline.md` |
| 本报告提交 | 阶段 0 汇总、路线图、检查点、固件/网页审计 | `docs/BASELINE_AUDIT.md`、`docs/long_term_roadmap.md`、`docs/dev_checkpoint.md`、`docs/audit/firmware_baseline.md`、`docs/audit/web_pages.md` |

未提交的既有未跟踪内容：`brand-site/`、`docs/PROJECT_INTRO.md`、`docs/collab/`、`docs/feishu-collab/`、`docs/evidence/*-redesign/`、`research/hardware/`、`research/vision_v1/`（用户既有资料，本轮未动）。
`data/`、`models/`、`.tmp/`、`.tmp_store/`、`cloud/data/` 均未入库。

---

## 9. 已实际完成的研发工作及测试证据

| 工作 | 证据 |
|---|---|
| 契约修复 F1 | 3 个新测试 + 真实固件 JSON 夹具；`pytest tests/test_acceptance.py` → 20 passed |
| 数据集基建 | `python tools/dataset_manifest.py --check` → OK；`eval_dataset.py --check` → `integrity=VERIFIED, detection=NOT_VERIFIED`；27 项测试通过 |
| 云端骨架 | `pytest cloud/tests -q` → 41 passed；uvicorn :8799 e2e（注册→绑定→上报→幂等→档案→时间线→级联删除）通过后关闭 |
| 视觉基线 | `tools/vision_baseline.py --mode all` 实测（12 张真实图，2 协议 + 阈值网格 + 实例分析）；报告数字可复现 |
| 全量回归 | `pytest tests -q` → **135 passed, 0 failed** |
| 固件/网页/云端审计 | 3 份审计报告，含 file:line 与真实数据复核 |
| 未产生虚假 PASS | 所有需上电/GT 的项标 NOT VERIFIED；回放数据标 DEMO_SIMULATED；设备端无模拟数据 |

**已知副作用（如实记录）：** web 审计期间打开 `/search?...&autorun=1` 触发 2 次 `POST /api/query`，`data/findy.sqlite` 的 `query_log` 新增 id=4,5（2026-11-16T01:40/01:41Z）。未新增/修改抓拍、检测、轨迹、验收数据。该库是本地演示库，**未提交**。

---

## 10. 下一轮将自动执行的具体任务（已写入任务队列）

按“先做对身份，再谈精度”顺序：

1. **身份关联 v2（P0）**：类别与身份解耦（候选池允许可混淆类组）、ambiguous 不建 track（挂起 `pending_links`）、top-2 margin 判据、merge 重算原型、session/生命周期、`track_switches` 事件。
2. **回归门槛（P0）**：以协议 B 的 `new_tracks_on_known` 为门禁（本轮 4 → 目标 0），同时修验收判据 D6（同一真实物品是否只有 1 个 track）。
3. **真实标注（P0）**：用 `tools/label_tool.py` 人工复核 6 张 AI 初标、补标剩余 6 张，产出第一批 `verified` GT；导出真实检测结果跑首次真实 P/R/mAP（标注样本量如实报告）。
4. **重复出现/遮挡实验扩展（P1）**：真实采集新 session（不同时段/光照/遮挡），补足 identity 观测；导出 re-ID 指标（Recall@1/FAR/ID switch）。
5. **识别准确率问题 A（P1）**：图像质量门控（Laplacian/过曝阈值，用真实 12 张验证）、ROI/分块/多尺度对照实验、低置信处理；超分辨率必须做原图/ROI/增强 + 耗时对照。
6. **网页 P0 真实化（P1）**：来源横幅、删除假控件、修错误态、去重、items 来源/合并入口（不改 schema）。
7. **云端真实链路（P2）**：固件上报客户端（或服务端桥接）+ 网页读云端；先做受控授权与 ROI 元数据，不默认上传整图。
8. **设备在线回归（阻塞项）**：需要用户确认 ESP32 上电与 IP，才能执行 N1–N9（启动/抓拍/Wi-Fi 重连/SNTP/HTTP/长稳）。

---

## 11. 需要用户决策/配合的事项

1. **调研资料历史清理**：8 份文件已在 `origin/main` 历史中；是否授权 rewrite history + force push？（破坏性，未执行）
2. **`report.md` / `research/notes.md` / `assets/charts` / `scripts/build_*`** 也是市场调研产物且被跟踪：是否一并取消跟踪？
3. **真实设备**：当前是否可上电联调？需要设备 IP（或允许在 `/workbench` 会话内探测）才能做阶段 2/3 真机验收。
4. **人工标注**：12 张真实图需要人工确认实例/身份（尤其两台白键盘、鼠标、充电器），标注工具已可用（`tools/label_tool.py` → 127.0.0.1:8777）。
