# Findy Cloud（MVP）— 最小可运行云端服务

本目录是 Findy **第一个真实可运行的云端服务骨架**：独立进程、独立 SQLite、独立
`/api/v1/` 版本前缀，与主仓库单机服务 `findy/`（127.0.0.1:8765）互不影响。

- 不是文档、不是 mock、不是静态接口桩：有真实数据库写入、真实身份认证、真实权限隔离、真实测试。
- 演示链路：**设备注册/绑定 → 设备上报观测 → 云端落库/关联物品档案 → 用户通过 API 读取列表/详情/时间线 → 删除档案级联清理**。
- 隐私边界：默认只监听 `127.0.0.1`；令牌只存哈希；**不接受整张桌面图**，ROI 只收归一化坐标元数据；绑定即授权且可撤销。
- 尚未接入真实 ESP32 固件（见文末「未实现项」，如实标记）。

完整现状核实与接入计划见 [`docs/audit/cloud_baseline.md`](../docs/audit/cloud_baseline.md)。

---

## 1. 目录结构

```
cloud/
├── README.md                 # 本文档
├── data/                     # 运行期 SQLite（cloud.sqlite，被 .gitignore 的 *.sqlite 排除，不提交）
├── server/                   # FastAPI 服务包
│   ├── __main__.py           # python -m cloud.server 入口（uvicorn）
│   ├── app.py                # 应用工厂 + /api/v1 路由
│   ├── config.py             # 环境变量配置（CloudSettings）
│   ├── db.py                 # SQLite 建表与连接
│   ├── deps.py               # 认证依赖（设备/用户/任意主体）、请求级连接
│   ├── errors.py             # 统一错误响应
│   ├── repository.py         # 数据访问层（全部 SQL）
│   ├── schemas.py            # pydantic 请求/响应模型（extra="forbid"）
│   ├── security.py           # 令牌/配对码生成与哈希
│   └── util.py               # UTC ISO 时间工具
└── tests/                    # pytest：41 个测试，纯离线
    ├── conftest.py           # 临时 SQLite + TestClient fixture
    ├── helpers.py            # 注册/绑定/上报辅助函数
    ├── test_health_errors.py
    ├── test_auth_devices.py
    ├── test_observations.py
    ├── test_objects_timeline.py
    └── test_isolation_consent.py
```

依赖只用 `requirements.txt` 已列包与标准库：`fastapi`、`uvicorn`、`pydantic`、
`httpx`（仅测试/演示客户端）、`pytest`、`sqlite3`、`hashlib`、`secrets`。

---

## 2. 快速开始

```powershell
# 在仓库根目录 D:\Findyy 执行
& .venv314\Scripts\python.exe -m cloud.server
# 默认：http://127.0.0.1:8780/api/v1/health，数据库 cloud/data/cloud.sqlite
```

生产式启动（指定端口/数据库/注册密钥）：

```powershell
$env:CLOUD_PROVISIONING_KEY = "change-me"       # 设备注册预共享密钥
$env:CLOUD_TOKEN_PEPPER = "another-secret"      # 令牌哈希盐（更换会作废全部令牌）
& .venv314\Scripts\python.exe -m cloud.server --host 127.0.0.1 --port 8780 --db cloud\data\cloud.sqlite
```

临时验证（不要占用主服务 8765）：

```powershell
& .venv314\Scripts\python.exe -m cloud.server --port 8799 --db cloud\data\cloud-demo.sqlite
```

交互式接口文档：`http://127.0.0.1:8780/api/v1/docs`（OpenAPI：`/api/v1/openapi.json`）。

### 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CLOUD_DB_PATH` | `cloud/data/cloud.sqlite` | SQLite 文件路径（运行期自动建目录；不入 Git） |
| `CLOUD_HOST` | `127.0.0.1` | 监听地址，默认仅本机 |
| `CLOUD_PORT` | `8780` | 监听端口 |
| `CLOUD_PROVISIONING_KEY` | 空（不校验） | 设置后设备注册必须携带 `X-Provisioning-Key` |
| `CLOUD_TOKEN_PEPPER` | 空 | 令牌/配对码哈希盐值 |

数据库文件已被仓库根 `.gitignore` 的 `*.sqlite` 规则忽略；`cloud/data/` 目录
不会因空目录进入 Git。

---

## 3. 安全与隐私设计

### 3.1 认证

- 设备注册由**服务端**签发 `device_id`（`dev_...`）和一次性 `device_token`（`fdev_...`）；
  同时返回一次性 6 位 `pairing_code`（只存哈希）。
- 用户创建返回一次性 `user_token`（`fusr_...`）。
- 数据库只存 `sha256(pepper + token)`；接口只返回 `token_prefix` 前 12 字符用于识别。
- 设备令牌可通过 `POST /api/v1/devices/rotate-token` 轮换，旧令牌立即失效。
- 服务启动关闭 uvicorn access log；代码内不打印任何令牌，测试
  `test_no_token_logged_during_registration` 对此有断言。

### 3.2 权限隔离

| 主体 | 可见范围 |
| --- | --- |
| 设备令牌 | 只能读/写**本设备**的观测；不能访问用户接口 |
| 用户令牌 | 只能读**自己绑定设备**的观测、只能管理**自己创建**的物品档案与授权 |
| 他人资源 | 物品档案统一返回 404（不泄露存在性）；设备/授权操作返回 403 |

### 3.3 隐私边界（本轮明确约束）

1. **默认本地优先**：服务默认只监听 `127.0.0.1`；TLS 与公网入口由外部反向代理负责（本轮不做）。
2. **默认不上传整张桌面图**：所有请求模型 `extra="forbid"`，携带 `image_base64`/`jpeg`
   等未声明字段直接 422；观测只接受类别、置信度、区域、归一化 `bbox`、时间、
   可选 `object_ref` 与 **ROI 坐标元数据**（不含图）。
3. **按需授权**：设备绑定到用户时自动写入一条 `observation.upload` 授权记录；
   用户可撤销。撤销后该设备上报返回 `403 CONSENT_REQUIRED`，重新授权后恢复。
4. **删除机制**：用户 `DELETE /api/v1/objects/{profile_id}` 为硬删除；档案行删除，
   已关联观测由外键 `ON DELETE CASCADE` 级联删除；未关联任何档案的设备观测保留。
5. **不作假**：未同步时间、未知字段、未知身份一律显式报错，不静默填充。

### 3.4 MVP 明确取舍（风险）

- 绑定即授权（不是显式弹窗确认）；生产应有用户确认 UI 与授权版本管理。
- 配对码只有 6 位、无失败次数限制；生产需限流 + 过期时间 + 一次性失败锁定。
- 未绑定设备也能上报（开发/配网阶段），生产应改为"仅绑定设备可上报"。
- 静态数据未加密（SQLite 明文）；生产需磁盘加密或字段级加密。
- 用户创建无密码/邮箱/验证码；生产必须替换真实账户体系。

---

## 4. 数据模型

SQLite 表（`cloud/server/db.py`）：

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `users` | 最小用户 | `user_id` 唯一；`token_hash` 唯一 |
| `devices` | 设备与凭证 | `device_id` 唯一；`token_hash` 唯一；`pairing_code_hash` 一次性；`user_pk` 可空 |
| `object_profiles` | 物品档案 | `profile_id` 唯一；归属用户；可绑定设备与 `object_ref` |
| `observations` | 观测事件 | `UNIQUE(device_pk, client_event_id)` 保证幂等；可关联档案（级联删除） |
| `consents` | 授权记录 | 追加式，最新一条生效；`scope` 当前仅 `observation.upload` |
| `user_logs` | 用户主动日志 | 仅文本；`UNIQUE(user_pk, client_log_id)` 幂等；软删除；不接受图像字段 |

时间统一存 UTC ISO 8601（`...Z`）；关联的观测在档案创建时按
`object_ref` 精确匹配（无 `object_ref` 时按类别）**补挂**，之后的新观测自动关联。

---

## 5. API 文档（`/api/v1`）

统一错误响应：

```json
{"error": {"code": "UNAUTHORIZED", "message": "未提供有效身份凭证", "details": {}}}
```

错误码：`UNAUTHORIZED` `FORBIDDEN` `NOT_FOUND` `CONFLICT` `VALIDATION_ERROR`
`INVALID_PROVISIONING_KEY` `DEVICE_REVOKED` `DEVICE_ALREADY_BOUND`
`PAIRING_CODE_CONSUMED` `INVALID_PAIRING_CODE` `DEVICE_NOT_BOUND`
`DEVICE_NOT_FOUND` `PROFILE_NOT_FOUND` `CONSENT_REQUIRED` `META_TOO_LARGE`。

### 5.1 健康检查

`GET /api/v1/health` → `200`

```json
{"status": "ok", "service": "findy-cloud", "version": "0.1.0",
 "time": "2026-11-16T01:43:32.184369Z", "db": "ok"}
```

### 5.2 用户

`POST /api/v1/users`

```json
{"display_name": "演示用户"}
```

→ `201`

```json
{"user_id": "usr_bc6432731a51b6b4",
 "user_token": "fusr_BdcbmPJiAW2Ra4lX7Jy6_52APptSLVZr3GwwWxaQ_K8",
 "token_prefix": "fusr_BdcbmPJ",
 "created_at": "2026-11-16T01:43:32.197608Z"}
```

> `user_token` 只在此刻返回一次，请立即保存。

### 5.3 设备

`POST /api/v1/devices/register`，若配置了 `CLOUD_PROVISIONING_KEY` 必须带
`X-Provisioning-Key: <key>`。

```json
{"display_name": "ESP32-S3-EYE", "model": "ESP32-S3-EYE v2.2"}
```

→ `201`

```json
{"device_id": "dev_7a34fdb2cd003c0a",
 "device_token": "fdev_YW_nskFlCpeQdnQZeaZ_fD3h1-xjrhx0zPd1FYKw89o",
 "token_prefix": "fdev_YW_nskF",
 "pairing_code": "070200",
 "created_at": "2026-11-16T01:43:32.189485Z"}
```

`POST /api/v1/devices/rotate-token`（设备令牌）→ `200`

```json
{"device_id": "dev_7a34...", "device_token": "fdev_新令牌",
 "token_prefix": "fdev_新前缀", "rotated_at": "2026-11-16T02:00:00Z"}
```

`POST /api/v1/devices/bind`（用户令牌）

```json
{"device_id": "dev_7a34fdb2cd003c0a", "pairing_code": "070200"}
```

→ `200`

```json
{"device_id": "dev_7a34fdb2cd003c0a",
 "user_id": "usr_bc6432731a51b6b4",
 "bound_at": "2026-11-16T01:43:32.208139Z"}
```

`GET /api/v1/devices`（用户令牌）→ `200`

```json
{"items": [{"device_id": "dev_7a34...", "display_name": "ESP32-S3-EYE",
  "model": "ESP32-S3-EYE v2.2", "user_id": "usr_bc64...",
  "bound_at": "2026-11-16T01:43:32.208139Z",
  "created_at": "2026-11-16T01:43:32.189485Z",
  "last_seen_at": "2026-11-16T01:43:32.233512Z",
  "token_prefix": "fdev_YW_nskF"}], "count": 1}
```

`GET /api/v1/me`（设备或用户令牌）→ `200`

```json
{"kind": "device", "id": "dev_7a34...", "display_name": "ESP32-S3-EYE",
 "created_at": "...", "user_id": "usr_bc64...", "bound_at": "..."}
```

### 5.4 观测上报（设备令牌）

`POST /api/v1/observations`

```json
{"client_event_id": "demo-evt-1",
 "category": "keys",
 "confidence": 0.93,
 "captured_at": "2026-11-16T09:30:00+08:00",
 "object_ref": "track-1",
 "region": "桌面左侧",
 "bbox": [0.2, 0.3, 0.5, 0.6],
 "roi": {"x": 0.2, "y": 0.3, "w": 0.3, "h": 0.3, "note": "钥匙"}}
```

→ 首次 `201`，重复（同设备同 `client_event_id`）`200` 且 `deduplicated: true`：

```json
{"observation_id": 1, "client_event_id": "demo-evt-1",
 "device_id": "dev_7a34...", "profile_id": null,
 "category": "keys", "object_ref": "track-1", "confidence": 0.93,
 "region": "桌面左侧", "bbox": [0.2, 0.3, 0.5, 0.6],
 "roi": {"x": 0.2, "y": 0.3, "w": 0.3, "h": 0.3, "note": "钥匙"},
 "captured_at": "2026-11-16T01:30:00Z",
 "received_at": "2026-11-16T01:43:32.227Z",
 "deduplicated": false}
```

校验规则：`captured_at` 必须带时区；`confidence ∈ [0,1]`；`bbox` 为 4 个归一化
数字；`roi` 越界拒绝；`meta` 序列化后 ≤ 2048 字节；任何未声明字段（包括图像）
→ `422 VALIDATION_ERROR`。已绑定设备若无有效授权 → `403 CONSENT_REQUIRED`。

`GET /api/v1/observations?limit=50&before_id=<id>`（设备或用户令牌）

```json
{"items": [{"observation_id": 1, "...": "..."}], "count": 1}
```

### 5.5 物品档案（用户令牌）

`POST /api/v1/objects` → `201`

```json
{"name": "家门钥匙", "category": "keys",
 "device_id": "dev_7a34...", "object_ref": "track-1", "notes": "备用钥匙"}
```

```json
{"profile_id": "obj_f71c0b658f7eae65", "name": "家门钥匙", "category": "keys",
 "device_id": "dev_7a34...", "object_ref": "track-1", "notes": null,
 "created_at": "2026-11-16T01:43:32.233512Z",
 "updated_at": "2026-11-16T01:43:32.233512Z",
 "observation_count": 1, "last_seen_at": "2026-11-16T01:30:00Z"}
```

`GET /api/v1/objects` → `{"items": [ObjectOut...], "count": N}`

`GET /api/v1/objects/{profile_id}?timeline_limit=20` → 摘要 + `timeline`（最近观测）

```json
{"profile_id": "obj_...", "name": "家门钥匙", "observation_count": 1,
 "timeline": [{"observation_id": 1, "profile_id": "obj_...", "...": "..."}]}
```

`GET /api/v1/objects/{profile_id}/timeline?limit=50&before_id=<id>` → 时间线

`DELETE /api/v1/objects/{profile_id}` → `200`

```json
{"deleted": true, "profile_id": "obj_f71c0b658f7eae65", "deleted_observations": 1}
```

### 5.6 授权（用户令牌）

`GET /api/v1/consents` → `200`

```json
{"items": [{"consent_id": 1, "device_id": "dev_7a34...",
  "scope": "observation.upload", "granted": true,
  "policy_version": "2026-11-16",
  "recorded_at": "2026-11-16T01:43:32.208139Z",
  "note": "绑定设备时自动授权（MVP）；可调用 POST /api/v1/consents 撤销"}],
 "count": 1}
```

`POST /api/v1/consents`

```json
{"device_id": "dev_7a34...", "scope": "observation.upload", "granted": false}
```

→ `200`（追加一条记录，最新一条生效）

---

### 5.7 用户日志（用户令牌）

`POST /api/v1/logs` 只接收文本与时间，结构上拒绝 `image_base64` 等图像字段；
`client_log_id` 幂等（重复提交返回 200 与同一条日志）。

```json
{"client_log_id": "local-log-1", "object_ref": "track-7",
 "title": "耳机位置", "body": "今天把耳机放在显示器下方。",
 "created_at": "2026-11-17T15:00:00+08:00"}
```

→ `201`（或重复时 `200`）

```json
{"log_id": 1, "client_log_id": "local-log-1", "object_ref": "track-7",
 "title": "耳机位置", "body": "今天把耳机放在显示器下方。",
 "created_at": "2026-11-17T07:00:00Z", "received_at": "2026-11-17T07:00:01Z"}
```

`GET /api/v1/logs?limit=50&before_id=...` → `200`，仅返回当前用户的未删除日志。
`DELETE /api/v1/logs/{log_id}` → `200` 软删除；重复删除/他人日志返回 404。
**注意**：主服务提供默认关闭的日志同步桥（`cloud.include_logs=true` + `cloud.user_token`），
不会在未授权时自动上传；本轮云端 API 用隔离测试验证，未做真实云地址/真实 ESP32 日志上云。

## 6. 测试

纯离线（临时 SQLite + `TestClient`，不依赖网络、不写仓库数据）：

```powershell
& .venv314\Scripts\python.exe -m pytest cloud/tests -q
```

**实测输出（2026-11-16，Python 3.14.3，pytest 8.3.4）：**

```text
.........................................                                [100%]
41 passed, 1579 warnings in 2.69s
```

> 1579 条 warning 全部来自 fastapi/starlette 在 Python 3.14 下对
> `asyncio.iscoroutinefunction` 的 `DeprecationWarning`，与本服务代码无关。

覆盖矩阵：

| 测试文件 | 覆盖点 | 数量 |
| --- | --- | --- |
| `test_health_errors.py` | 健康检查、统一错误结构、401、OpenAPI 前缀 | 5 |
| `test_auth_devices.py` | 注册密钥、签发 ID、只存哈希、/me、令牌轮换、错误认证、日志无令牌、用户创建、绑定（错误码/幂等/独占）、设备列表无密钥 | 12 |
| `test_observations.py` | 设备认证、上报字段、时区归一、幂等、不同事件、拒绝整图/ROI 图、非法时间/bbox/置信度、meta 上限、分页、用户可见范围 | 12 |
| `test_objects_timeline.py` | 用户令牌要求、独立档案、绑定校验、创建时补挂、新观测自动关联、类别回退、级联删除、他人档案 404 | 7 |
| `test_isolation_consent.py` | 设备间隔离、授权撤销/恢复、越权授权、用户间隔离、未绑定设备上报 | 5 |

---

## 7. 端到端验证（真实 uvicorn 进程，临时端口 8799）

用 `python -m cloud.server --port 8799 --db cloud\data\cloud-demo.sqlite` 启动真实
服务，再用 httpx 走完整链路（验证后已关闭进程、删除演示库）：

```text
[200] 健康检查: {"status": "ok", "service": "findy-cloud", ...}
[201] 注册设备: {"device_id": "dev_7a34fdb2cd003c0a", "token_prefix": "fdev_YW_nskF", ...}
[201] 创建用户: {"user_id": "usr_bc6432731a51b6b4", ...}
[200] 绑定设备: {"device_id": "dev_7a34...", "user_id": "usr_bc64...", ...}
[201] 上报观测: {"observation_id": 1, "category": "keys", ...}
[200] 重复上报（幂等）: {"observation_id": 1, "deduplicated": true, ...}
[201] 创建物品档案: {"profile_id": "obj_f71c0b658f7eae65", ...}
[200] 读取档案详情: {"observation_count": 1, ...}
[200] 读取时间线: {"profile_id": "obj_...", "items": [...], "count": 1}
[200] 读取授权记录: {"items": [{"scope": "observation.upload", "granted": true, ...}]}
[200] 删除档案（级联）: {"deleted": true, "deleted_observations": 1}
[404] 删除后查询: {"error": {"code": "PROFILE_NOT_FOUND", ...}}
[200] 剩余观测: {"items": [], "count": 0}
端到端演示通过：注册→绑定→上报→幂等→档案→时间线→级联删除
```

> 注意：本机环境变量配置了系统代理，httpx 直接访问 `127.0.0.1` 会被代理拦截为
> 502；演示脚本使用 `trust_env=False`。这不影响 pytest（TestClient 走 ASGI 进程内调用）。

---

## 8. 未实现项（如实清单）

| 状态 | 项目 | 说明 |
| --- | --- | --- |
| ❌ 未实现 | 真实 ESP32 上报 | 固件仓库 `D:\Findy-Firmware` 仍只有拍照/Wi-Fi/SNTP/本地 HTTP，无云端上报代码；本服务可供固件后续对接（需 `fdev_` 令牌 + `POST /api/v1/observations`） |
| ❌ 未实现 | 云视觉处理 | 本轮云端只落库/关联/查询元数据，不做检测/识别/embedding；"云端处理"环节由后续服务接入 |
| ❌ 未实现 | 图像/ROI 小图上传 | 只接受 ROI 坐标元数据；小图上传与对象存储（S3/OSS）留待后续，需配授权与加密 |
| ❌ 未实现 | 主服务与 Web 对接 | 未修改 `findy/`、`web/`；网页读取展示需新增 cloud API 客户端页面（接入计划见 audit 文档） |
| ❌ 未实现 | TLS | 默认本机 HTTP；生产由外部反向代理（Nginx/Caddy）终止 TLS，本轮不内置证书 |
| ❌ 未实现 | 完整账户体系 | 无密码/邮箱/验证码/找回；用户创建即生效 |
| ❌ 未实现 | 配对码安全增强 | 6 位、无失败限流/过期；生产需限流 + TTL + 锁定 |
| ❌ 未实现 | 限流与审计日志 | 无 per-token 速率限制、无可查询审计流水 |
| ❌ 未实现 | 静态加密与备份 | SQLite 明文、无备份/导出/合规删除工具 |
| ❌ 未实现 | 生产级数据库 | SQLite 单机，不适合多实例/高并发；后续换 PostgreSQL |
| ⚠️ 缺口 | 设备吊销 API | 表有 `revoked_at` 且认证会拒绝，但未提供管理端点 |
| ⚠️ 缺口 | 未绑定设备可上报 | 开发/配网便利，生产应收紧为仅绑定设备 |

---

## 9. 与主服务（`findy/`）的接入计划

1. **设备侧**：固件新增 `POST /api/v1/observations` 上报（`fdev_` 令牌、SNTP 时间、
   `client_event_id` 幂等键），失败退化为本地缓存，绝不伪造时间。
2. **主服务侧**：`findy/pipeline.py` 增加可选 cloud adapter（默认关闭），只上报
   类别/置信度/位置/时间/ROI 元数据；整图仍只留本地。
3. **网页侧**：新增云端页面（例如 `/cloud`）调用 `GET /api/v1/objects` 与时间线，
   显示"本地/云端"数据来源标记。
4. **部署**：反代终结 TLS + `CLOUD_PROVISIONING_KEY` + `CLOUD_TOKEN_PEPPER`；
   数据库迁 PostgreSQL；开启限流、审计与备份。

详细现状核实、证据命令与分阶段计划见
[`docs/audit/cloud_baseline.md`](../docs/audit/cloud_baseline.md)。
