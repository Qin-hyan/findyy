# Findy Edge API 契约（v2 / Pi 5 目标态）

| 项 | 值 |
|---|---|
| 文档版本 | V1 — 设计冻结候选（2026-11-27）；服务端 = Pi 5 Edge API（FastAPI `build_v2_router`） |
| 客户端 | Windows Tauri 2 壳、Pi 提供的 `web/` 10 页前端、可选 Android/第二采集节点 |
| 代码基线 | 分支 `feature/product-identity-autonomy`，HEAD `161125f`；**本阶段不实现**，除标"现有"者外均为目标态 |

**标记**：`[C]` 现有代码（`路径:行号`）；`[R]` 实测；`[D]` 新增/变更；`NOT VERIFIED`／`BLOCKED`／`AWAITING USER INPUT` 同架构文档。**现有** = 已在 `findy/refactor/api.py` 注册；**新增** = 代码尚不存在；**变更** = 端点在但语义/字段要改。

---

## 1. 版本与兼容策略

### 1.1 版本三元

| 版本 | 载体 | 现状 | 目标 |
|---|---|---|---|
| API 版本 | URL 前缀 `/api/v2` | 已固定 `[C] findy/refactor/api.py:68` | 不变；破坏性变更才升 `/api/v3` |
| 架构版本 | `health.architecture` = `"v8"` | 现有 `[C] findy/refactor/api.py:70-72` | 保持 |
| 数据版本 | `health.schema_version` | **缺失** | 新增 = `PRAGMA user_version`（迁移后 9）`[C] findy/db.py:145` |

### 1.2 `/api/v2/health` 目标响应（只增不改）

现状仅 `{ok, architecture, time}` `[C] findy/refactor/api.py:70-72`；旧客户端忽略新字段即可。

```json
{"ok": true, "architecture": "v8", "api_version": "v2", "schema_version": 9,
 "device_id": "pi5-8gb-a1b2c3", "time": "2026-11-27T12:00:00Z", "uptime_s": 86400,
 "db": {"ok": true, "journal_mode": "wal", "user_version": 9},
 "capture": {"state": "RUNNING", "last_frame_age_s": 1.2, "camera": "imx219"},
 "upload": {"authorized": false, "queue": 3, "last_error": null},
 "disk": {"free_pct": 71.2},
 "features": {"events": true, "pair": true, "camera": "picamera2"}}
```

约定：`health` 不因相机/网络异常返回非 200（进程不可用除外）；降级写进 `capture.state` 与 `disk`。

### 1.3 兼容规则

| 变更 | v2 允许 | 说明 |
|---|---|---|
| 新增可选字段 / 新端点 / 新枚举值 | ✅ | 客户端必须忽略未知字段并有 default 分支 |
| 字段改名/删除、语义变化、必填化、错误码数值变化 | ❌ | 必须 `/api/v3` |
| 默认分页变化 | ⚠️ | 可缩小、不可放大 |

### 1.4 破坏性变更流程

```mermaid
flowchart LR
    A["v2 当前"] --> B["v2 + /api/v3 预览并行<br/>build_v2_router 与 build_v3_router 同时挂载"]
    B --> C["桌面端默认 v3<br/>v2 仍可访问"]
    C --> D["v2 加 Deprecation / Sunset 头"]
    D --> E["≥90 天后 v2 返回 410"]
```

- 并行挂载点现状 `[C] findy/api.py:314-315`；弃用信号 `Deprecation: true`、`Sunset: <http-date>`、`Link: </api/v3/...>; rel="successor-version"`。
- 桌面端方案 A 的 UI 由 Pi 提供，页面与 API 同源同版本可原子切换；方案 B 必须探测 `health.api_version`。
- API 版本与 `schema_version` 解耦：客户端遇到 `schema_version > 自身支持` 必须拒绝并提示升级。

---

## 2. 认证与配对

### 2.1 现状与缺口

- **无认证、无 CORS**：全仓无 `CORSMiddleware`、无 Bearer 校验中间件 `[C]`；`findy/devices.py:1-5` 明确"不是认证机制，不签发 token"。
- 旧写接口靠 410 中间件 + 路由内守卫，但**未完全封死**（§7.3）`[C] findy/api.py:273-294,328-333`。

### 2.2 双凭据模型

| 凭据 | 使用方 | 传输 | 生命周期 |
|---|---|---|---|
| `device_token`（32 B 随机 base64url） | 桌面壳、手机、脚本 | `Authorization: Bearer <token>` | 默认 180 天，滑动续期，可吊销 |
| 会话 Cookie `findy_session` | Pi 自己提供的 `web/` 页面 | HttpOnly + SameSite=Strict + Path=/ | 与 token 同寿命，配对时下发 |

> 为什么必须同时有 Cookie：`web/` 是根相对 URL 的静态 MPA，`fetch("/api/...")` 不带任何认证头 `[C] web/static/app.js:356,4070,5256-5270`；Pi 在配对时下发 `Set-Cookie` 即可让现有 10 页零改动通过鉴权。服务端存储新增 `device_tokens`（`token_id/device_id/token_sha256/created_at/last_used_at/expires_at/revoked_at`），**只存哈希**。

### 2.3 配对流程

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant CLI as findy-edge pair（Pi 本地）
    participant P as Edge API
    participant D as 桌面端

    U->>CLI: Pi 上执行（物理/本地可达）
    CLI->>P: POST /device/pair/start（仅 loopback）
    P-->>CLI: {pairing_code(6位), expires_at(TTL 300s, 单次)}
    CLI-->>U: 打印/显示配对码
    U->>D: 输入码 + 设备名
    D->>P: POST /device/pair/claim {code, client_name, client_pubkey?}
    alt 码有效且未使用
        P-->>D: 200 {device_token, token_id, expires_at} + Set-Cookie(findy_session)
    else 错误/过期/已用/超限
        P-->>D: 401 pairing_invalid（不区分原因）
    end
```

### 2.4 请求头

| 头 | 必填 | 说明 |
|---|---|---|
| `Authorization: Bearer <device_token>` | API 客户端（与 Cookie 二选一） | 服务端按 SHA-256 比对 |
| `Cookie: findy_session=<opaque>` | 浏览器页面 | 同源自动携带，抗 CSRF |
| `X-Findy-Client: tauri/1.0.0 (windows)` | 建议 | 审计与灰度 |
| `Idempotency-Key: <uuid>` | 所有 POST（配对除外） | §5 |
| `X-Request-Id` | 可选 | 响应回显 |
| `Origin` | 写操作必填 | 不符 → 403 |

### 2.5 失败码

| HTTP | `code` | 触发 | 处置 |
|---|---|---|---|
| 401 | `unauthenticated` | 无/无效/过期凭据 | 重新配对 |
| 401 | `pairing_invalid` | 码错误/过期/已用 | 重发码；5 次后冷却 15 分钟 |
| 403 | `forbidden_origin` | Origin 不在白名单 | 拒绝，不得改 CORS 放行 |
| 403 | `insufficient_scope` | 只读令牌调写端点 | 重新配对读写令牌 |
| 409 | `token_revoked` | 令牌已吊销 | 重新配对 |
| 429 | `pair_rate_limited` | 配对过于频繁 | 读 `Retry-After` |

---

## 3. 端点清单

前缀 `/api/v2`；响应统一含 `ok`；`只读`=不改变服务端状态；`上传授权`=是否可能触发图像出境到云端 VLM。

### 3.1 读端点

| 方法 路径 | 用途 | 请求 | 响应 | 幂等 | 错误码 | 只读 | 上传授权 |
|---|---|---|---|---|---|---|---|
| `GET /health` | 存活/版本/体检 | — | §1.2（现有 `[C] findy/refactor/api.py:70-72`） | ✅ | 500 | ✅ | 否 |
| `GET /status` | 汇总状态 | — | `{ok, architecture, worker, capture, jobs, objects, pending, observations, upload_authorized}`（现有 `[C] findy/refactor/runtime.py:58-67`） | ✅ | 500 | ✅ | 否 |
| `GET /captures` | 抓拍列表 | `limit≤100` | `{ok, captures:[{id, captured_at_utc, image_url, thumbnail_url, detections_count}]}`（现有 `[C] findy/refactor/api.py:169-187`） | ✅ | 500 | ✅ | 否 |
| `GET /captures/{id}` | 抓拍详情 | — | `{ok, capture, vision, observations, detections}`（现有 `[C] findy/refactor/api.py:189-240`） | ✅ | 404 | ✅ | 否 |
| `GET /captures/{id}/image` | 打码整图 | `thumb, enhanced` | `image/jpeg`（现有 `[C] findy/refactor/api.py:242-259`） | ✅ | 401/404 | ✅ | 否 |
| `GET /events` | **新增** 事件列表 | `state, camera_id, since, until, cursor, limit≤100` | `{ok, events[], next_cursor, has_more}` | ✅ | 400 | ✅ | 否 |
| `GET /events/{event_id}` | **新增** 事件详情 | — | `{ok, event}`（§4.1） | ✅ | 404 | ✅ | 否 |
| `GET /events/{event_id}/before` | **新增** 变化前帧 | — | `image/jpeg`（必打码） | ✅ | 401/404 | ✅ | 否 |
| `GET /events/{event_id}/after` | **新增** 变化后帧 | — | `image/jpeg`（必打码） | ✅ | 401/404 | ✅ | 否 |
| `GET /observations` | 观察列表 | `object_uid, identity_status, limit≤500, before_id` | `{ok, items[], count}`（现有 `[C] findy/refactor/api.py:475-492`） | ✅ | 500 | ✅ | 否 |
| `GET /observations/{uid}/crop` | 打码裁剪图 | — | `image/jpeg`（现有 `[C] findy/refactor/api.py:261-274`） | ✅ | 401/404 | ✅ | 否 |
| `GET /pending` | 身份待确认队列 | `limit≤500` | `{ok, items[], count, source}`（现有 `[C] findy/refactor/api.py:502-506`） | ✅ | 500 | ✅ | 否 |
| `GET /objects` | 物品列表 | `status, limit≤2000` | `{ok, objects[], count}`（现有 `[C] findy/refactor/api.py:578-585`） | ✅ | 500 | ✅ | 否 |
| `GET /objects/{uid}/timeline` | 物品时间线 | `limit≤2000` | `{ok, object_uid, timeline[]}`（现有 `[C] findy/refactor/api.py:622-627`） | ✅ | 404 | ✅ | 否 |
| `GET /settings` | **新增** 读配置（脱敏） | — | `{ok, settings{vision,privacy,capture,upload}}`（旧版仅 `/api/vision/settings` `[C] findy/api.py:617-645`） | ✅ | 500 | ✅ | 否 |
| `GET /backups` | **新增** 备份列表 | — | `{ok, backups[], keep}`（旧版 `/api/backup/list` `[C] findy/api.py:1612-1614`） | ✅ | 500 | ✅ | 否 |
| `GET /migration/status` | 迁移状态 | — | `{ok, version, status, stats?}`（现有 `[C] findy/refactor/api.py:672-674`、`[C] findy/refactor/migrate.py:40-46`） | ✅ | 500 | ✅ | 否 |
| `GET /export` | **新增** 导出档案 JSON | `object_uid?` | `application/json` 下载（只含元数据，不含原图） | ✅ | 404 | ✅ | 否 |

### 3.2 写端点

| 方法 路径 | 用途 | 请求 | 响应 | 幂等 | 错误码 | 只读 | 上传授权 |
|---|---|---|---|---|---|---|---|
| `POST /captures` | 立即抓拍 | query `authorize_cloud, process, retain_original`（现有 `[C] findy/refactor/api.py:79-99`） | `{ok, capture, vision?}` | ❌（需 key） | 401/503 | ❌ | **是**（`authorize_cloud=true`） |
| `POST /captures/upload` | 外部节点传图 | multipart `file, source_type≤(upload\|android), device_id, authorize_cloud`（现有 `[C] findy/refactor/api.py:101-140`） | `{ok, capture, privacy, vision?}` | ❌ | 400/401/413 | ❌ | **是** |
| `POST /events` | **新增** 外部节点上报事件（§8.2） | §4.1 事件 JSON + `dedupe_key` | `201 {ok, event}`；重放 `200` | ✅（dedupe_key + Idempotency-Key） | 400/409/422 | ❌ | **是** |
| `POST /events/{id}/retry` | **新增** 重试上传 | — | `202 {ok, job}` | ✅（同 job） | 404/409/507 | ❌ | **是** |
| `POST /events/{id}/archive` | **新增** 归档 | `{archive:true}` | `{ok, event_id, state}` | ✅ | 404 | ❌ | 否 |
| `POST /vision/authorize` | 切换上传授权 | `{enabled:bool}`（现有 `[C] findy/refactor/api.py:154-167`） | `{ok, authorized, persisted}` | ✅ | 400 | ❌ | 否（影响后续） |
| `POST /observations/{uid}/claim` | 认领/新建物品 | `{name, object_uid, description, backfill}`（现有 `[C] findy/refactor/api.py:508-533`） | `{ok, object_uid, ...}` | ❌ | 404/409 | ❌ | 否 |
| `POST /observations/{uid}/reject` | 拒绝观察 | — | `{ok, ...}`（现有 `[C] findy/refactor/api.py:535-542`） | ✅ | 404/409 | ❌ | 否 |
| `POST /candidates/{uid}/accept` | 接受候选 | — | `{ok, object_uid}`（现有 `[C] findy/refactor/api.py:544-553`） | ✅ | 404/409 | ❌ | 否 |
| `POST /candidates/{uid}/reject` | 拒绝候选 | `{reason}`（现有 `[C] findy/refactor/api.py:555-562`） | `{ok, ...}` | ✅ | 404/409 | ❌ | 否 |
| `PATCH /objects/{uid}` | 改名/描述/类目 | `{name, description, category}`（现有 `[C] findy/refactor/api.py:596-609`） | `{ok, object}` | ❌ | 404 | ❌ | 否 |
| `POST /objects/{uid}/archive` | 归档/恢复 | `{archive:bool}`（现有 `[C] findy/refactor/api.py:611-620`） | `{ok, object_uid, status}` | ✅ | 404 | ❌ | 否 |
| `POST /objects/{uid}/merge\|split` | 合并/拆分 | 合并 `{source_object_uid}`；拆分 `{observation_uids[], name}`（现有 `[C] findy/refactor/api.py:643-663`） | `{ok, ...}` / `{ok, new_object_uid}` | ❌ | 404/409 | ❌ | 否 |
| `POST /service/{start\|stop\|pause\|resume}` | 采集控制 | — | `{ok, ...}`（现有 `[C] findy/refactor/api.py:452-472`） | ✅（目标态） | 409/503 | ❌ | 否 |
| `PUT /settings` | **新增** 写配置白名单 | `{vision?,privacy?,capture?,upload?}` | `{ok, settings}` | ✅（整体替换） | 400/422 | ❌ | 否 |
| `POST /device/pair/start` | **新增** 生成配对码 | —（**仅 loopback**） | `{ok, pairing_code, expires_at}` | ❌ | 403 | ❌ | 否 |
| `POST /device/pair/claim` | **新增** 用码换令牌 | `{code, client_name, client_pubkey?}` | `{ok, device_token, token_id, expires_at}` + Set-Cookie | ✅（一码一次） | 401/429 | ❌ | 否 |
| `DELETE /device/tokens/{token_id}` | **新增** 吊销令牌 | — | `{ok, revoked:true}` | ✅ | 404 | ❌ | 否 |
| `POST /migration/run` | 影子迁移 | `confirm=YES`（现有 `[C] findy/refactor/api.py:676-684`） | `{ok, run_id, backup}` | ❌（`done` 后 skipped `[C] findy/refactor/migrate.py:49-52`） | 400/500 | ❌ | 否 |
| `POST /backups` | **新增** 创建备份 | `{label?}` | `{ok, backup{path, manifest}}`（旧版 `/api/backup` `[C] findy/api.py:1604-1610`、`[C] findy/backup.py:59-105`） | ❌ | 503 | ❌ | 否 |

> `POST /captures?process=true` 现状**同步**执行 VLM `[C] findy/refactor/api.py:97-99`；Pi 目标态改为 `process=false` + job（同步路径标 `Deprecated`，前端是否依赖同步返回 `NOT VERIFIED`）。

---

## 4. 事件对象与错误结构

### 4.1 事件对象

```json
{"event_id": "evt-7f3c2a9d1b4e", "camera_id": 1, "state": "confirmed",
 "dedupe_key": "c1|desk_left|appear|1740000000|a1b2c3d4", "trigger_reason": "reference_diff",
 "confidence": 0.78, "scores": {"motion": 0.041, "reference_diff": 0.62, "detector_delta": 0.5},
 "change_regions": [{"bbox_norm": [0.12, 0.44, 0.38, 0.71], "kind": "appear", "score": 0.81}],
 "before": {"capture_id": 30112, "taken_at_utc": "2026-11-27T11:59:48Z", "sha256": "9f2c...c41", "image_url": "/api/v2/events/evt-7f3c2a9d1b4e/before"},
 "after":  {"capture_id": 30119, "taken_at_utc": "2026-11-27T12:00:03Z", "sha256": "3ab7...90d", "image_url": "/api/v2/events/evt-7f3c2a9d1b4e/after"},
 "privacy": {"status": "passed", "methods": ["yolo_person", "face_haar"], "raw_retained": false,
             "verified_at_utc": "2026-11-27T12:00:04Z", "regions": [{"kind": "person", "bbox_norm": [0.60, 0.10, 0.98, 0.95]}]},
 "upload": {"authorized": true, "job_uid": "job-1a2b", "attempts": 0},
 "created_at_utc": "2026-11-27T12:00:02Z", "updated_at_utc": "2026-11-27T12:00:09Z"}
```

| 字段 | 类型 | 必填 | 约束 |
|---|---|---|---|
| `event_id` | string | ✅ | `evt-`+12 hex，DB 唯一 |
| `camera_id` | int | ✅ | → `cameras.id` |
| `state` | enum | ✅ | `suspected/confirming/confirmed/queued/uploaded/failed/skipped/archived` |
| `dedupe_key` | string | ✅ | ≤128 字符，活动态唯一 |
| `trigger_reason` | enum | ✅ | `motion/reference_diff/detector_delta/schedule/manual/cooldown_override` |
| `confidence` | number | ✅ | 0–1 综合置信度 |
| `scores` | object | ✅ | 允许扩展子键 |
| `change_regions` | array | ✅ | 每项 `bbox_norm`(4×0–1)、`kind`、`score`；空数组合法 |
| `before`/`after` | object\|null | ✅ | `capture_id` 必须存在、同相机、**已打码** |
| `privacy` | object | ✅ | `status=passed` 才允许 `uploaded`；`raw_retained` 恒 `false` |
| `upload` | object | ⚠️ | 未授权时 `authorized:false` |
| `created_at_utc`/`updated_at_utc` | string | ✅ | ISO-8601 UTC，`Z` 结尾 |

隐私硬约束：`before/after` 端点返回的**必须**是打码图；事件对象**不得**出现 `file_path`/`original_path`/本地绝对路径（现有 capture 返回含路径类字段，事件投影必须剔除）`[D]`。

### 4.2 统一错误结构

现状 FastAPI 默认 `{"detail": "..."}`，前端同时读 `data.error` 与 `data.detail` `[C] web/static/app.js:846,4443,509,788`；故目标结构**保留两个字符串字段**再加结构化字段：

```json
{"ok": false, "error": "事件不存在", "detail": "事件不存在", "code": "not_found",
 "retryable": false, "request_id": "req-9a8b7c", "details": {"event_id": "evt-000000000000"}}
```

| `code` | HTTP | 语义 | 客户端动作 |
|---|---|---|---|
| `invalid_argument` | 400 | 参数非法 | 修正后重试 |
| `unauthenticated` / `pairing_invalid` | 401 | 未认证/配对失败 | 重新配对 |
| `forbidden_origin` / `insufficient_scope` | 403 | 来源/权限不足 | 不改配置，联系用户 |
| `not_found` | 404 | 资源不存在 | 不重试 |
| `conflict` / `token_revoked` | 409 | 状态冲突 | 重新拉取后决定 |
| `legacy_removed` | 410 | 旧接口下线 | 切 `/api/v2` |
| `validation_failed` | 422 | schema 校验失败 | 展示 `details.errors` |
| `rate_limited` | 429 | 限流 | 按 `Retry-After` 退避 |
| `internal_error` | 500 | 未预期异常 | 带 `request_id` 报障 |
| `camera_offline` / `vlm_unavailable` / `degraded` | 503 | 依赖不可用 | 退避 + 读 `health` |
| `disk_full` | 507 | 磁盘满 | 停止上传，提示清理 |

---

## 5. 幂等与去重

### 5.1 三层幂等

| 层 | 键 | 作用域 | 现状 |
|---|---|---|---|
| HTTP 幂等 | `Idempotency-Key`（客户端 UUID） | 所有 POST/DELETE，24 h | **新增**（表 `request_idempotency`：key+token_id+body_sha256+response_json） |
| 领域去重 | `dedupe_key` | 事件活动态 | **新增**（架构文档 §6.1） |
| 存储幂等 | `captures(camera_id, device_seq)`、`vision_jobs.capture_id UNIQUE` | 采集/任务 | **现有** `[C] findy/schema.sql:87,684`、`[C] findy/db.py:677-725`、`[C] findy/refactor/store.py:562-572` |

### 5.2 重复提交返回语义

| 场景 | HTTP | 响应头 | Body |
|---|---|---|---|
| 同 key + 同 body（24 h） | 200/201（原码） | `Idempotent-Replay: true` | 原响应原文 |
| 同 key + 不同 body | 409 | — | `{ok:false, code:"conflict", error:"Idempotency-Key 已用于不同请求"}` |
| 写请求缺 key | 400 | — | `{code:"invalid_argument", error:"写操作必须提供 Idempotency-Key"}` |
| `dedupe_key` 命中活动态 | 200 | `X-Dedupe: hit` | 同一 `event_id`（`created:false`） |
| `dedupe_key` 命中已归档事件 | 201 | `X-Dedupe: archived-hit` | 新 `event_id`（历史已归档，允许再来一次） |

### 5.3 非幂等端点（必须带 key）

`/objects/{uid}/backfill`、`/merge`、`/split`、`/observations/{uid}/reassign`、`/captures`、`/backups`、`/migration/run` 重复调用会产生重复审计或重复作业。`/service/*` 目标态幂等（重复调用返回当前状态）。

---

## 6. 分页、限流、超时、重试与图片缓存

### 6.1 分页

- 统一 `?limit=&cursor=`，返回 `next_cursor`（不透明）+ `has_more`。
- 兼容：`/observations` 现有 `before_id` 保留为 `cursor` 别名 `[C] findy/refactor/api.py:476-489`。
- 上限：事件/抓拍 100；观察/待确认 500；物品/时间线 2000；超出 → 400，不静默截断。

### 6.2 限流（按令牌）

| 类别 | 配额 | 超限 |
|---|---|---|
| 读列表 | 120 次/分 | 429 + `Retry-After` |
| 写操作 | 30 次/分 | 429 |
| 图片端点 | 60 次/分 | 429 |
| 配对 | 5 次/5 分 | 401 `pairing_invalid` |
| 触发视觉/重试 | 6 次/分 | 429（防云端费用失控） |

响应头 `X-RateLimit-Limit / Remaining / Reset`（秒）。

### 6.3 超时与重试

| 项 | 值 | 说明 |
|---|---|---|
| 服务端 handler 预算 | ≤5 s | 超预算一律转 job（`202`），不同步等 VLM |
| VLM 调用超时 | 90 s（默认 `[C] findy/config.py:174`） | 后台 worker 承担，与 HTTP 解耦 |
| 客户端连接/读取 | 5 s / 30 s（图片 60 s） | — |
| 客户端重试 | 仅 GET 与带 key 的 POST；1/2/5/15 s + 抖动 | 4xx 除 429 外不重试 |

### 6.4 图片端点鉴权与缓存

- **鉴权**：`/captures/{id}/image`、`/observations/{uid}/crop`、`/events/{id}/before|after`、`/device/preview` 全部要求会话或 Bearer；现状**无鉴权** `[C] findy/refactor/api.py:242-274`。
- **缓存**：已归档/已上传 → `Cache-Control: private, max-age=86400, immutable` + `ETag`（sha256 前 16 位）；进行中 → `private, no-store`；一律 `Vary: Cookie, Authorization`；**禁止** `public`/CDN 缓存；支持 `If-None-Match` → 304；不支持 `Range`（返回完整 JPEG 200）；响应不得带本地路径头。

---

## 7. 向后兼容与双轨迁移

### 7.1 现状：两套接口并存

| 面 | 现状 | 证据 |
|---|---|---|
| `/api/v2/*` | v8 正式面，45 个路由 | `[C] findy/refactor/api.py:67-749` |
| 旧 `/api/*` | 仍全量注册（约 119 个路由） | `[C] findy/api.py:558-2790` |
| 旧写接口 | 410 只覆盖 6 个前缀 + 少量路由内守卫 | `[C] findy/api.py:273-294,328-333` |
| 开关 | `legacy_api_enabled` 默认 True，本机 yaml 设 False | `[C] findy/config.py:197`、`[C] config/findy.yaml:80` |

### 7.2 现有页面真实依赖（保留否则页面坏）

| 旧端点 | 调用点 | 处置 |
|---|---|---|
| `GET /api/status` | `[C] web/static/app.js:356,2323` | 保留（内部转发 v2 status） |
| `POST /api/objects` | `[C] web/static/app.js:2352` | 先迁 v2 等价端点再下线 |
| `POST /api/objects/{id}/logs` | `[C] web/static/app.js:1940` | 保留（用户内容） |
| `GET/PUT /api/memory/storage` | `[C] web/static/app.js:4997,5100,5117,5123` | 保留（存储配额 UI） |
| `POST /api/backup`、`GET /api/backup/list` | `[C] web/static/app.js:5141,5157` | 迁 `/api/v2/backups` 后下线旧版 |
| `POST /api/query` | `[C] web/static/app.js:1175` | 保留或迁 v2 |
| `/api/logs/*`、`/api/vlm/providers*` | `[C] web/logs.html:135,155`、`[C] web/vlm_config.html:132-161` | 保留（运维/配置，Pi 上只读展示） |
| `/api/history/*`、`/api/record/*`、`/api/long-observe`、`/api/observe/items`、`/api/devices/register` | `[C] web/lab.html:86-162`、`[C] web/static/app.js:932,961,3732,4112`、`[C] web/mobile.html:358` | 实验/历史链路，随页面下线 |

### 7.3 未封死的写入口（目标态必须补齐）

`legacy_api_enabled=false` 时中间件只拦 6 个前缀 `[C] findy/api.py:277-284`，以下写端点**仍可执行**且无路由内守卫：

| 端点 | 证据 |
|---|---|
| `POST /api/objects` | `[C] findy/api.py:1290` |
| `POST /api/objects/{id}/logs`、`PATCH/DELETE /api/logs/{id}` | `[C] findy/api.py:1776,1928,1944` |
| `PUT /api/memory/storage` | `[C] findy/api.py:1703` |
| `POST /api/backup` | `[C] findy/api.py:1604` |
| `POST /api/query`、`/api/tracks/merge`、`/api/devices/register` | `[C] findy/api.py:1262,1567,1439` |
| `POST /api/service/pause\|resume\|stop` | `[C] findy/api.py:2457,2466,2487`（仅 `/service/start` 在中间件前缀内） |
| `POST /api/vlm/providers/{name}` | `[C] findy/api.py:569` |

目标态：410 判定从"前缀白名单"改为"**默认拒绝所有 `/api/*` 写方法**，仅显式保留清单放行"，并逐条加路由内守卫 `[D]`。其中 `service/pause|resume|stop` 可静默停采集，安全影响最大。

### 7.4 双轨计划

```mermaid
flowchart LR
    A["阶段0 当前<br/>v2 + 旧 /api 全量"] --> B["阶段1<br/>旧写默认 410 + 保留清单"]
    B --> C["阶段2<br/>页面逐个切 v2"]
    C --> D["阶段3<br/>旧读只读兼容 + Deprecation 头"]
    D --> E["阶段4<br/>下线旧面，保留 410 + 迁移指南"]
```

- 必须保留：`/api/status`、`/api/logs/*`、`/api/memory/storage`、`/api/query`、`/api/vlm/providers`（只读）、`/api/objects/{id}/logs`。
- 可下线：`/api/capture`、`/api/observe`、`/api/identity/*`、`/api/tracks/*`、`/api/unknown/*`、`/api/history/*`、`/api/record/*`、`/api/long-observe`、`/api/acceptance/*`、`/api/links/*`。
- 原则：**先有 v2 等价端点，再 410 旧端点**；每个下线项在本文档与架构文档同步登记。

---

## 8. 契约速查与示例

### 8.1 一句话契约表

| 领域 | 一句话契约 |
|---|---|
| 健康 | `GET /health` 永远 200，返回 `architecture + schema_version + capture.state`，客户端以它做版本门禁 |
| 采集 | 抓拍是事件源而非业务对象；只有事件值得上传，`/captures` 仅人工触发与排障 |
| 事件 | 事件是唯一可上传单位；`state` 决定可做什么；`before/after` 必为打码图 |
| 观察 | Observation 可永久 `unresolved`；只有用户动作或高置信自动链接才产生 Object `[C] findy/refactor/observations.py:1-6` |
| 身份 | 候选/认领/拒绝全部显式可撤销；模型不得自封身份 `[C] findy/refactor/identity.py:193-275` |
| 服务 | start/stop/pause/resume 幂等返回当前状态；任何写都不改历史证据 |
| 配置 | 读脱敏、写白名单；密钥字段永不回显 `[C] findy/vlm_ui.py:100-140` |
| 配对 | 码只在 Pi 本地生成、一次性、限速；令牌只存哈希 |
| 备份/导出 | 备份不含大图 `[C] findy/backup.py:25`；导出只含档案元数据 |
| 迁移 | `confirm=YES` 才执行，已 `done` 自动 skipped `[C] findy/refactor/migrate.py:49-52` |

### 8.2 示例一：事件上报（外部节点 → Pi）

```bash
curl -X POST http://pi.local:8765/api/v2/events \
  -H "Authorization: Bearer $FINDY_DEVICE_TOKEN" -H "Content-Type: application/json" \
  -H "Idempotency-Key: 5f0c9b2e-1d3a-4c77-9b1e-0a2d3c4b5e6f" \
  -d '{"camera_id":1,"dedupe_key":"c1|desk_left|appear|1740000000|a1b2c3d4",
       "trigger_reason":"manual","confidence":0.71,
       "change_regions":[{"bbox_norm":[0.10,0.40,0.35,0.70],"kind":"appear","score":0.71}],
       "before_capture_id":30112,"after_capture_id":30119,"privacy_status":"passed"}'
```

```json
{"ok": true, "created": true,
 "event": {"event_id": "evt-7f3c2a9d1b4e", "state": "confirmed",
           "before": {"capture_id": 30112, "image_url": "/api/v2/events/evt-7f3c2a9d1b4e/before"},
           "after": {"capture_id": 30119, "image_url": "/api/v2/events/evt-7f3c2a9d1b4e/after"}}}
```

同 key 同 body 重放 → `200` + `Idempotent-Replay: true` + `created:false` + 同一 `event_id`；同 key 不同 body → `409 conflict`。

### 8.3 示例二：对象时间线

```bash
curl "http://pi.local:8765/api/v2/objects/obj-3c9d/timeline?limit=2" \
  -H "Authorization: Bearer $FINDY_DEVICE_TOKEN"
```

```json
{"ok": true, "object_uid": "obj-3c9d",
 "timeline": [
   {"at_utc": "2026-11-27T10:12:00Z", "kind": "moved", "from_region": "desk_left",
    "to_region": "desk_right", "evidence": {"observation_uid": "obs-8a1f", "capture_id": 30098,
    "crop_url": "/api/v2/observations/obs-8a1f/crop"}},
   {"at_utc": "2026-11-27T08:03:00Z", "kind": "first_seen", "region": "desk_left",
    "evidence": {"observation_uid": "obs-77bc", "capture_id": 30001}}],
 "next_cursor": "30001", "has_more": true}
```

时间线只由**已链接 Observation 与 object_moves** 生成 `[C] findy/refactor/memory.py:24-42,75-116`；无区域证据时 `position_unknown:true`，不得编造位置。

### 8.4 示例三：配对

```bash
curl -X POST http://127.0.0.1:8765/api/v2/device/pair/start          # Pi 本机
# → {"ok":true,"pairing_code":"482913","expires_at":"2026-11-27T12:05:00Z"}

curl -X POST http://pi.local:8765/api/v2/device/pair/claim \          # 桌面端
  -H "Content-Type: application/json" \
  -d '{"code":"482913","client_name":"DESKTOP-01","client_pubkey":"base64..."}'
# → {"ok":true,"device_token":"v1.eyJ...","token_id":"tok-2f9a","expires_at":"2027-05-26T12:00:00Z"}
#    Set-Cookie: findy_session=...; HttpOnly; SameSite=Strict; Path=/
```

失败统一 `401 {"ok":false,"code":"pairing_invalid","error":"配对码无效或已过期"}`（不区分原因，防枚举）；第 6 次起 `429 pair_rate_limited`。

---

## 9. 本契约明确不覆盖（本期不实施）

1. 不实现鉴权中间件、不建 `device_tokens`/`request_idempotency`/`change_events` 相关端点。
2. 不改 `findy/refactor/api.py` 任何路由；不新增 `/api/v3`。
3. 不改造现有页面（方案 A 的前提是零改动）。
4. 不定义 WebSocket/SSE（现状无 WS，通知用轮询）`[C] findy/refactor/api.py:169-187`；不做多 Pi 联邦；不做上传断点续传/分片（现状整文件 ≤20 MB `[C] findy/refactor/api.py:117-118`）。

---

## 10. 未决项

| # | 项 | 标记 | 处置 |
|---|---|---|---|
| 1 | 前端是否依赖 `POST /captures?process=true` 的同步返回 | `NOT VERIFIED` | 上线前 grep + 手测；依赖则保留同步但加超时 |
| 2 | Pi 上 `/docs`、`/openapi.json` 是否关闭 | `BLOCKED`（暴露面） | 上线前关闭或加鉴权 |
| 3 | 令牌有效期/滑动续期策略 | 待定 | `AWAITING USER INPUT`：安全强度偏好 |
| 4 | 自签 TLS / 外部节点上报 scope | 待定 | 默认 WireGuard/Tailscale，需确认网络环境；建议新增 `events:write`，默认只读令牌 |