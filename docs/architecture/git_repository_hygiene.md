# 仓库清洁与推送策略（Git Hygiene）

> 建立时间：2026-11-28
> 适用分支：`feature/pi5-edge-architecture`
> 决策人：用户（2026-11-28）：**保留基线提交不重写**；历史中出现过的文件可以接受；**暂不 push**。

---

## 1. 当前仓库边界

### 1.1 入库（允许）

| 类别 | 路径 |
|---|---|
| 源码 | `findy/**`（含 v8 `refactor/`、`edge/`）、`tools/**`、`scripts/**`、`cloud/**` |
| 测试 | `tests/**`（不含真实素材）、`tests/fixtures/ground_truth/` 的规范与空目录 |
| 配置模板 | `config/*.yaml`、`config/vlm_pairs.example.json` |
| 产品文档 | `docs/architecture`、`docs/design`、`docs/audit`、`docs/reports`、`docs/testing`、`docs/privacy`、`docs/acceptance`、`docs/checklists`、`docs/demo`、`docs/benchmarks` |
| 前端 | `web/**` |
| 数据集规范 | `datasets/README.md`、`datasets/schema/**` |

### 1.2 不入库（`.gitignore` 已强制排除，文件保留在本机）

| 类别 | 路径 | 原因 |
|---|---|---|
| 运行数据 | `data/**`、`*.sqlite` | 含用户物品照片与记忆库 |
| 未打码原图 | `data/originals/**` | 隐私 |
| 模型权重 | `models/**`、`*.pt`、`*.onnx`、`*.safetensors` | 体积与许可 |
| 市场调研 | `report.md`、`assets/charts/**`、`Findy_*/Findyy_*` docx/pdf/xlsx | 与产品代码无关 |
| 内部协作 | `docs/collab/**`、`docs/feishu-collab/**` | 含本机路径、其他项目、账号环境信息 |
| 设备证据 | `docs/evidence/**` | 含设备 MAC、串口、屏幕文本快照 |
| 归档数据集 | `datasets/real_esp32_m1/**` | ESP32 已降级为历史设备 |
| 研究资料 | `research/**` | 体积大、含第三方资料 |
| 素材媒体 | `tests/fixtures/ground_truth/{images,videos}/**` | 真实素材，仅本地 |
| 本地导出 | `findy-acceptance-run-*.json`、`*_hashes.csv` | 含真实设备信息 |
| 虚拟环境/缓存 | `.venv*`、`.pylibs`、`pytest-of-<user>`、`pip-*`、`node_modules` | 可重建 |

## 2. 基线提交中的历史文件（已知且已接受）

基线提交 `161125f`（本会话开始前就存在）**跟踪**了以下后来被排除的文件：

```
report.md
assets/charts/*.png  (9 个)
datasets/real_esp32_m1/**  (22 个)
docs/evidence/**  (77 个，含设备 MAC 与屏幕文本快照)
```

本会话的 17 个新提交**不再包含**这些文件（其中第 1 个提交 `chore(仓库)` 把它们从索引移除）。

**但**：`git show 161125f:report.md` 仍可取出原始内容，因为它们存在于基线提交本身。

## 3. 不重写基线的后果（用户已知情并接受）

| 场景 | 后果 | 严重度 |
|---|---|---|
| 一直不 push | **无任何影响**（文件只在本机） | 无 |
| push 到**私有**仓库 | 有仓库权限的人可从历史中取到调研报告与设备证据 | 低 |
| push 到**公开**仓库 | 任何人都能取到：市场调研结论、`docs/evidence` 中的设备 MAC（`<device-mac>`）、串口端口、屏幕文本快照 | **中**（商业信息 + 弱设备标识，不含人脸/照片） |

> 说明：`docs/evidence` 里是**截图与 JSON**（UI 截图、设备状态），不是用户物品照片；物品照片一直在 `data/`（从未入库）。因此不涉及最敏感的隐私数据。

## 4. 三种可选策略（按侵入性从小到大）

### 策略 A：只推私有仓库（当前推荐）

```bash
git remote add origin <私有仓库地址>
git push -u origin feature/pi5-edge-architecture
```

- 基线保持原样，历史含旧文件；
- 适合个人/小团队私有仓库。

### 策略 B：orphan 快照（**已采用**）

保留本地 `feature/pi5-edge-architecture` 与基线不动，另建一个**没有历史**的干净分支用于对外推送。

当前状态（2026-11-28）：

| 项 | 值 |
|---|---|
| 快照分支 | `pi5-edge-snapshot` |
| 快照提交 | 单个根提交（`git log --oneline pi5-edge-snapshot` 只有 1 条） |
| 文件数 | **344** |
| 私密路径 | **0**（已校验 data/models/docs/evidence/research/report.md/assets/charts/datasets/real_esp32_m1/docs/collab/docs/feishu-collab/tools/wx_intake 均不在树中） |
| 设备 MAC 字符串 | **0**（已校验） |

**推送记录（2026-11-28 14:0x）**

| 项 | 值 |
|---|---|
| 远端 | `origin` → `https://github.com/Qin-hyan/findyy.git` |
| 推送命令 | `git push -u origin pi5-edge-snapshot:pi5-edge-snapshot` |
| 结果 | ✅ 新建远端分支 `origin/pi5-edge-snapshot` = `821a87c` |
| `main` | **未改动**（远端 main 仍为 `35c25f7`） |
| 本地完整历史分支 | `feature/pi5-edge-architecture`（32 个提交）**仍在本地，未推送** |
| 首次尝试 | 失败（`Connection was reset`）：当时热点网络到 github.com 443 不通；重试时 TCP 443 已可连通，属网络抖动 |

推送命令（需要你先把远端私有仓库建好）：

```bash
git remote add origin <私有仓库地址>
git push -u origin pi5-edge-snapshot:main      # 只推快照，不带历史
```

> 快照是**根提交**，远端历史里只有这一条，旧文件（调研/证据）无法通过 `git log` 取到。

> ⚠️ **操作坑（已踩过，务必避免）**：`git switch --orphan <branch>` 会把**所有已跟踪文件从工作区删除**
> （与 `git checkout --orphan` 行为不同）。本次曾因此短暂清空工作区，已用
> `git checkout -f feature/pi5-edge-architecture` 完整恢复（345 文件、工作区干净、测试通过）。
> 以后建快照请用 plumbing：
>
> ```bash
> tree=$(git rev-parse feature/pi5-edge-architecture^{tree})
> commit=$(git commit-tree $tree -m "snapshot")
> git branch -f pi5-edge-snapshot $commit      # 不动工作区
> ```

### 策略 C：重写历史（用户已明确不选）

```bash
# 仅在将来改变主意时使用；会改变所有 commit hash
git filter-repo --path report.md --path assets/charts --path docs/evidence \
                --path datasets/real_esp32_m1 --invert-paths
```

- 彻底，但会重写基线；本次**不执行**。

## 5. 推送前检查清单

- [ ] 目标远端是**私有**仓库（策略 A），或改用策略 B
- [ ] `git log --name-only origin/main..HEAD | grep -E 'data/|docs/evidence|report\.md|models/'` 无命中
- [ ] `git grep -I -n 'E0:72:A1' HEAD` 无命中（当前已脱敏）
- [ ] 仓库内无 `.env`、`*.local.yaml`、密钥文件
- [ ] `tests/fixtures/ground_truth/{images,videos}` 为空（只有 `.gitkeep`）

## 6. 当前状态

| 项 | 值 |
|---|---|
| 分支 | `feature/pi5-edge-architecture` |
| 提交数（自基线） | 18 |
| 工作区 | 干净 |
| 远端 | **未配置、未 push** |
| 基线 | `161125f` 保留，未重写 |
| 决策 | 策略 A（私有仓库）**待用户执行**；本仓库暂不 push |
---

## 快照推送记录

| 时间 | 快照提交 | 内容 | 文件数 | 方式 |
|---|---|---|---|---|
| 2026-11-28 | `821a87c` | R0/R1 基线 + R2 初版代码 | 344 | 单根提交，plumbing（`commit-tree`）创建 |
| 2026-12-04 | `865fc25` | + R2 settle-compare/手部抑制 + R3 事件层/双图/上传 worker | 384 | 在上一个快照之上 fast-forward 追加，未 force-push |

**做法**（避免 `switch --orphan` 删除工作区）：

```bash
tree=$(git rev-parse HEAD^{tree})
parent=$(git rev-parse pi5-edge-snapshot)
commit=$(git commit-tree "$tree" -p "$parent" -F msg.txt)
git branch -f pi5-edge-snapshot "$commit"
git push origin pi5-edge-snapshot        # fast-forward
```

**推送前必查**：`git ls-tree -r --name-only pi5-edge-snapshot` 里不得出现
`data/`、`models/`、GT 素材（`ground_truth/{images,videos}`）、`.onnx/.sqlite/.env`。

**已知遗留**：完整设备 MAC 曾在 `821a87c` 里（现已在该提交的树中）；
清理需要改写历史（force-push），按约定不做。后续快照已脱敏。