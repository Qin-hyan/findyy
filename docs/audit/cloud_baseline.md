# 云端现状核实与最小云端服务落地（2026-11-16）

> 任务：先核实"当前完全没有云端"这一判断，再实现一个可运行、可测试的最小真实
> 云端服务骨架。本文记录**核实证据**、**实现范围**、**未实现项**与**接入计划**。
> 代码与运行说明见 [`cloud/README.md`](../../cloud/README.md)。

## 0. 结论摘要

1. **"当前完全没有云端"成立（就产品运行链路而言）**：主仓库没有云服务端、没有云
   账户/设备身份、没有云同步、没有云端模型接口；ESP32 固件也没有任何云端上报代码。
   仓库内所有与"云"相关的命中都是**市场调研/竞品文档中的文案**，不是实现。
2. **本次新增最小云端服务** `cloud/`：16 个 `/api/v1` 端点、5 张表、设备令牌认证、
   用户/设备绑定、授权记录、幂等上报、物品档案/时间线、级联删除、统一错误结构。
3. **测试证据**：`pytest cloud/tests -q` → **41 passed**；另用真实 uvicorn 进程在
   临时端口 **8799** 跑通"注册→绑定→上报→幂等→档案→时间线→级联删除"全链路。
4. **未实现且已如实标记**：真实 ESP32 上报、云端视觉处理、图像/ROI 小图上传、
   TLS、完整账户体系、限流/审计、生产级数据库、Web/主服务对接。

---

## 1. 核实方法

在 `D:\Findyy`（主仓库，分支 `dev/esp32-mainline`）与 `D:\Findy-Firmware`（固件仓库）执行：

```powershell
# 主仓库：关键词扫描（git grep 只扫已跟踪文件）
git grep -n -I -i -E "cloud|remote|jwt|oauth|device_token|s3|oss|sync|云" -- findy tests scripts config web
git grep -n -I -E "https?://" -- findy config web/static/app.js web/static/workbench.js web/*.html
git grep -n -E "Depends\(|Header\(|HTTPBearer|Security\(" -- findy/api.py

# 主服务路由清单（32 个）
Select-String -Path findy\api.py -Pattern '@app\.(get|post|put|delete|patch)\('

# 数据模型
Select-String -Path findy\schema.sql -Pattern "CREATE TABLE"

# 固件仓库：云端/AI 能力与 HTTP 目标
git grep -n -I -i -E "https?://|cloud|mqtt|token|auth|api_key" -- main managed_components
Select-String -Path main\main.c -Pattern "cloud" -Context 3,3
```

核实时已排除 `.venv*`、`.pylibs`、`node_modules`、`data/`、`docs/evidence/*` 中的
大体量验收 JSON（其中 `cloud`/`sync` 命中为 UI 文案或 `time_synced` 字段名），
以及 `docs/research/*`（竞品调研文案）。

---

## 2. 现状清单（已实现 / 部分实现 / 未实现 / 缺乏证据）

### 2.1 已实现（本地、单机）

| 能力 | 证据 |
| --- | --- |
| 单机 FastAPI 服务，监听 `127.0.0.1:8765` | `findy/config.py:28-29`（`host: str = "127.0.0.1"`、`port: int = 8765`）；`findy/__main__.py` 的 `cmd_serve` |
| 32 个本地 `/api/*` 路由（抓拍/查询/物体/时间线/验收/设备探测等） | `findy/api.py` 中 `@app.get/post` 共 32 处；`GET /api/health`、`POST /api/observe`、`GET /api/objects`、`GET /api/tracks/{id}` 等 |
| 本地 SQLite（`data/findy.sqlite`），13 张表 | `findy/schema.sql`：`cameras`/`regions`/`object_classes`/`aliases`/`captures`/`tracks`/`detections`/`link_candidates`/`feedback`/`query_log`/`meta`/`acceptance_runs`/`acceptance_events` |
| 本地网页（5 页面 + workbench）调用本地 API | `web/static/app.js`、`web/static/workbench.js` 中全部 `/api/*` 调用；未出现任何外部 API 域名 |
| ESP32 拍照 + Wi-Fi + SNTP + 本地 HTTP | 固件 `main/main.c` 注释 Scope；`main/capture_service.c`、`main/wifi_app.c` |
| 隐私叙事（本地优先、不上云） | `README.md:5`；`docs/research/B_retrieval_storage_query.md:315`；`docs/acceptance/ACCEPTANCE_REPORT.md:170`（"不调用云端 API"） |

### 2.2 部分实现

| 能力 | 现状 | 缺口 |
| --- | --- | --- |
| 设备身份 | 有 `capture` 记录与设备地址配置（`config/findy.yaml` 的 `esp32.base_url`），但没有设备注册/凭证/令牌 | 无 `device_id`/`device_token`/配对机制 |
| 数据同步 | 只有本机 `sync_regions`/`sync_catalog`（把 YAML 同步进本地库） | **与云端无关**；无跨端同步 |
| 隐私开关 | 调研文档提出"云端 LLM 可选、默认关闭"（`docs/research/B_...:362`） | 代码中无任何云端调用或开关 |

### 2.3 未实现

| 能力 | 证据 |
| --- | --- |
| 云服务端进程 / 部署 | 无 `cloud/`、`server/` 目录（本次新增前）；无 Dockerfile/部署配置 |
| 用户/账户体系 | `findy/` 与 `web/` 无登录、无用户表、无 `users` 表 |
| 设备注册/设备身份认证 | `findy/api.py` 无 `Depends`/`Header`/`HTTPBearer`/`Security` 用法（grep 无命中）；无 token 生成/校验代码 |
| 授权/令牌/权限隔离 | 无 JWT/OAuth/token/consent 实现；本地接口无鉴权 |
| 云端接收/存储/同步 | 只有本机 SQLite；`findy/db.py` 无远端写路径 |
| 云端模型/云视觉 | `findy/detector.py`、`embedder.py` 均为本地模型；无云 API 客户端 |
| TLS / 反向代理 | 服务是明文 HTTP，仅本机 |
| ESP32 云端上报 | 固件 `main/main.c:7` 明确写 "Explicitly out of scope: ... cloud upload"；`main/` 无 MQTT/HTTPS 上报代码 |
| 云端对象存储（S3/OSS） | 无 SDK、无桶配置、无上传代码 |
| 删除/合规工具（账户级导出/删除） | 无 |

### 2.4 缺乏证据（不能声称"有"或"没有"）

| 项 | 说明 |
| --- | --- |
| 生产云环境/域名/证书 | 仓库内无任何生产域名、部署脚本或 CI 配置，无法判断是否另有外部部署 |
| 用户实际云账户 | 无账户代码，仓库外是否有运营侧系统无法从本仓库证实 |
| 固件未来云端分支 | 固件仓库当前 HEAD 无云端代码；是否存在未合并分支未核实（未执行远端 fetch） |

### 2.5 结论

> 就**本仓库可验证的运行链路**而言，"当前完全没有云端"判断成立：设备只把照片发到
> 局域网内的笔记本，笔记本只写本机 SQLite，网页只读本机 API；链路上没有第二个
> 服务端、没有身份、没有云存储、没有云模型。

---

## 3. 本次实现范围（`cloud/`）

### 3.1 文件清单

| 文件 | 作用 |
| --- | --- |
| `cloud/server/app.py` | FastAPI 应用工厂 + 16 个 `/api/v1` 端点 |
| `cloud/server/config.py` | 环境变量配置（`CloudSettings`），默认 `127.0.0.1:8780` |
| `cloud/server/db.py` | SQLite 建表/连接（5 张表 + 3 个索引） |
| `cloud/server/deps.py` | 请求级连接、设备/用户/任意主体认证依赖 |
| `cloud/server/errors.py` | 统一错误响应（业务错误/404/405/422） |
| `cloud/server/repository.py` | 数据访问层（全部 SQL） |
| `cloud/server/schemas.py` | pydantic 模型（`extra="forbid"`，结构上拒绝整图） |
| `cloud/server/security.py` | 令牌/配对码生成与 SHA-256 哈希、Bearer 解析 |
| `cloud/server/util.py` | UTC ISO 时间工具 |
| `cloud/server/__main__.py` | `python -m cloud.server` 启动入口（uvicorn，关闭 access log） |
| `cloud/tests/*` | 41 个离线 pytest（临时 SQLite + TestClient） |

### 3.2 端点（全部 `/api/v1`）

| 方法 | 路径 | 认证 | 作用 |
| --- | --- | --- | --- |
| GET | `/health` | 无 | 健康检查 + 数据库可读 |
| POST | `/users` | 无（MVP） | 创建最小用户，签发用户令牌 |
| POST | `/devices/register` | `X-Provisioning-Key`（可配） | 服务端签发 `device_id` + 一次性令牌 + 配对码 |
| POST | `/devices/rotate-token` | 设备令牌 | 轮换令牌，旧令牌立即失效 |
| POST | `/devices/bind` | 用户令牌 | 凭配对码绑定设备，自动写授权 |
| GET | `/devices` | 用户令牌 | 列出已绑定设备（不含密钥） |
| GET | `/me` | 设备/用户令牌 | 当前主体信息 |
| POST | `/observations` | 设备令牌 | 上报观测（幂等、无整图、ROI 仅元数据） |
| GET | `/observations` | 设备/用户令牌 | 按主体隔离查询观测 |
| POST | `/objects` | 用户令牌 | 创建物品档案（可绑定设备与 `object_ref`） |
| GET | `/objects` | 用户令牌 | 物品列表（观测计数、最近出现） |
| GET | `/objects/{id}` | 用户令牌 | 档案详情 + 最近时间线 |
| GET | `/objects/{id}/timeline` | 用户令牌 | 时间线（`before_id` 翻页） |
| DELETE | `/objects/{id}` | 用户令牌 | 硬删除档案并级联删除已关联观测 |
| GET | `/consents` | 用户令牌 | 授权记录列表 |
| POST | `/consents` | 用户令牌 | 授予/撤销授权（追加式，最新生效） |

### 3.3 安全与隐私边界（实现层面）

- 默认只监听 `127.0.0.1`；无对外暴露；TLS 交由外部反代（未实现）。
- 令牌只存 `sha256(pepper + token)`；配对码也只存哈希；响应仅回 `token_prefix`。
- 已绑定设备上报前校验 `observation.upload` 授权；撤销后立即 `403 CONSENT_REQUIRED`。
- 上报请求模型 `extra="forbid"`：携带 `image_base64`/`jpeg` 等字段直接 422；
  ROI 只接受归一化坐标（`x/y/w/h` 与备注），无图像字段。
- 权限隔离：设备只看自己；用户只看自己绑定设备与自己创建的档案；他人档案统一 404。
- 日志：代码不打印令牌，uvicorn 关闭 access log（有测试断言注册过程日志无令牌）。

### 3.4 测试与端到端证据

测试（临时数据库，纯离线）：

```text
$ .venv314\Scripts\python.exe -m pytest cloud/tests -q
.........................................                                [100%]
41 passed, 1579 warnings in 2.69s
```

> 1579 条 warning 均为 fastapi/starlette 在 Python 3.14 下的
> `asyncio.iscoroutinefunction` DeprecationWarning，非本服务代码问题。

真实进程端到端（临时端口 8799，验证后已关闭并删除演示库）：

```text
[200] 健康检查 → {"status": "ok", "service": "findy-cloud", "db": "ok"}
[201] 注册设备 → device_id=dev_7a34fdb2cd003c0a, token_prefix=fdev_YW_nskF, pairing_code=070200
[201] 创建用户 → user_id=usr_bc6432731a51b6b4
[200] 绑定设备 → bound_at=2026-11-16T01:43:32Z
[201] 上报观测 → observation_id=1, captured_at=2026-11-16T01:30:00Z（+08:00 已归一）
[200] 重复上报 → deduplicated=true, observation_id=1
[201] 创建物品档案 → profile_id=obj_f71c0b658f7eae65, observation_count=1（历史观测补挂）
[200] 档案详情/时间线 → 1 条观测，profile_id 已关联
[200] 授权记录 → scope=observation.upload, granted=true
[200] 级联删除 → deleted_observations=1
[404] 删除后查询 → PROFILE_NOT_FOUND
[200] 剩余观测 → count=0
端到端演示通过
```

复现命令：

```powershell
cd D:\Findyy
$env:CLOUD_PROVISIONING_KEY = "demo-key"
& .venv314\Scripts\python.exe -m cloud.server --port 8799 --db cloud\data\cloud-demo.sqlite
# 另开终端：按 cloud/README.md §7 的请求序列调用；验证完关闭进程并删除 cloud\data\cloud-demo.sqlite
```

---

## 4. 未实现项（与 README §8 一致，如实标记）

| 状态 | 项目 | 说明 |
| --- | --- | --- |
| ❌ | 真实 ESP32 云端上报 | 固件无上报代码；本服务已完成可对接的接口与认证 |
| ❌ | 云端处理（视觉/模型） | 本轮只落库/关联/查询元数据，不做检测/embedding |
| ❌ | 图像/ROI 小图上传与对象存储 | 只有 ROI 坐标元数据；小图和 S3/OSS 留待后续（需授权+加密） |
| ❌ | 主服务与 Web 接入 | 未修改 `findy/`、`web/`、`tests/`、`config/`；网页云端展示页未做 |
| ❌ | TLS | 明文 HTTP，由外部反代终止（本轮不内置） |
| ❌ | 完整账户体系 | 无密码/邮箱/验证码/找回；用户创建即生效 |
| ❌ | 配对码增强 | 6 位、无失败限流/过期/锁定 |
| ❌ | 限流与审计日志 | 无 per-token 限流、无审计流水 |
| ❌ | 静态加密/备份/合规工具 | SQLite 明文；无备份、导出、账户级删除 |
| ❌ | 生产级存储 | SQLite 单机；后续 PostgreSQL |
| ⚠️ | 设备吊销端点 | 表有 `revoked_at` 且认证拒绝，但无管理 API |
| ⚠️ | 未绑定设备可上报 | 开发便利；生产应收紧为仅绑定设备 |

---

## 5. 与主服务（`findy/`）接入计划

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| P1（已完成） | 云端独立服务 + 设备/用户/授权/观测/档案/时间线/删除 + 测试 | `pytest cloud/tests -q` 全绿；8799 端到端通过 |
| P2 | 固件新增云端上报（`fdev_` 令牌、SNTP 时间、`client_event_id`、仅元数据；失败本地缓存） | 真机上报 1 条观测出现在 `GET /api/v1/observations`；断网不崩溃 |
| P3 | 主服务 cloud adapter（默认关闭）：`findy/pipeline.py` 上报元数据，整图仍本地 | 开关关闭时零网络请求；开启时观测与本地记录一一对应 |
| P4 | Web 云端页面：`GET /api/v1/objects` + 时间线，标注"本地/云端"来源 | 新页面可读取云数据；现有 5 页面测试不回归 |
| P5 | 部署加固：反代 TLS、`CLOUD_PROVISIONING_KEY`/`CLOUD_TOKEN_PEPPER`、PostgreSQL、限流、审计、备份 | 安全清单通过；压测/恢复演练记录 |

约束（本轮已遵守）：未修改 `findy/`、`web/`、`tests/`、`config/` 现有文件；未动
`data/findy.sqlite`；未监听 8765；未向外部网络上传数据；未 `git add/commit/push`。
