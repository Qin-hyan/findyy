# 本地服务 → 云端观测同步（阶段 4 真实链路第一步）

- 日期：2026-11-16（Asia/Shanghai，非高峰窗口）
- 代码：`findy/cloud_sync.py`、`findy/api.py`、`findy/db.py`、`findy/schema.sql`、`findy/config.py`、`config/findy.yaml`
- 测试：`tests/test_cloud_sync.py` 10 项（含与真实 `cloud/` 服务的集成测试）；全量 `pytest tests` = **160 passed**
- 关联：`docs/audit/cloud_baseline.md`（云端骨架）、`cloud/README.md`（云端 API）、`docs/audit/quality_gate.md`（元数据来源含 quality_flags）

## 1. 这次补上了什么

此前云端只有独立服务骨架（`cloud/`，41 测试），**本地服务完全没有向云端上报的代码**。本提交打通第一段真实链路：

```
本地抓拍/上传 → FindyPipeline 检测/关联入库 → CloudSyncClient 构造“仅元数据”观测
  → SQLite 发件箱 cloud_outbox → POST /api/v1/observations（设备令牌）
  → 云端 SQLite 落库（幂等去重）→ 云端 API 可读
```

关键约束（默认即隐私优先）：

| 约束 | 实现 |
|---|---|
| 默认关闭 | `cloud.enabled=false`；未开启时不发任何请求、不入队 |
| 显式授权 | `cloud.consent=true` 且配置 `device_token` 才生效（`configured`） |
| 回放/模拟不上云 | `include_replay=false` 默认；replay 抓拍被跳过，且即使显式允许也在 `meta.source_kind` 如实标注 |
| 只传元数据 | 类别、置信度、归一化 bbox、区域、时间、`source_kind`、关联状态、quality flags、sha256 前缀；**无图像字节/文件名/绝对路径** |
| 失败不阻塞本地 | 入本地 SQLite 发件箱，status=pending/failed，`attempts`+`last_error`，下次抓拍/手动 flush 重试，达到 `max_attempts` 后跳过并保留证据 |
| 可审计 | `/api/status.cloud` 暴露 enabled/configured/consent/base_url/outbox 统计与最近错误；`POST /api/cloud/flush` 手动重试 |
| 云端侧仍强制 | 设备令牌认证、设备-用户绑定、可撤销 `observation.upload` 授权；未绑定/撤销返回 403，本地如实记录失败原因 |

## 2. 实测证据（真实云端服务，非 mock）

`tests/test_cloud_sync.py::test_end_to_end_local_to_cloud` 使用**真实 `cloud.server.create_app`**（临时 SQLite）：

1. 云端：注册设备（服务端签发 device_id/token/pairing_code）→ 创建用户 → 用户绑定设备（自动授予上传授权）；
2. 本地：用该设备令牌构建 `CloudSyncClient`，真实抓拍一帧（MockDetector 合成帧）→ 2 个检测；
3. 同步：2 条观测 `sent=2 / failed=0`；
4. 云端查询：`GET /api/v1/observations`（设备令牌）→ `count=2`；
5. 幂等：同 `client_event_id` 重复上报 → 云端返回 `deduplicated=true`，不重复入库。

另外覆盖：默认关闭/未授权/缺令牌 → 不发请求；replay 默认不上云；HTTP 403（授权撤销）保留 failed + 错误原文；断网异常 → failed，恢复后 flush 成功。

## 3. 诚实边界（当前 NOT VERIFIED / 未实现）

| 项 | 状态 |
|---|---|
| ESP32 真实设备 → 本地 → 云端 | **NOT VERIFIED**：设备本轮未上电；当前集成测试用本地服务 + 合成帧（`upload` 来源） |
| 云端视觉模型/低置信复核 | 未实现 |
| ROI 小图上传（对象存储） | 未实现；当前只有 ROI 元数据（bbox/region） |
| TLS | 未实现；开发环境为 127.0.0.1 明文，生产需外部反代或 mTLS |
| 设备吊销/令牌轮换 UI | 云端有轮换接口；本地未接 |
| 物品档案/日志双向同步 | 未实现（本步只做观测单向上报） |
| 网页读云端数据 | 未实现（网页仍读本机 API） |
| 授权引导 UI | 未实现；需用户显式配置 `cloud.consent` 与令牌 |
| 真实云端部署/监控 | 未实现（只有本地 uvicorn + SQLite） |

**不能宣称**：云端演示闭环已完成。正确表述是：**本地→云端观测上报链路已有真实集成测试；设备端与网页端两段尚未接通。**

## 4. 如何启用（真实环境）

```powershell
# 1) 启动云端（本机）
& .venv314\Scripts\python.exe -m cloud.server --port 8780 --db cloud\data\cloud.sqlite
# 2) 注册设备、创建用户并绑定（拿到 device_token；绑定即授予上传授权）
#    参考 cloud/tests/helpers.py 的 register_device/create_user/bind_device
# 3) 本地配置（建议用环境变量，避免把令牌写进 yaml）
$env:FINDY_CLOUD_ENABLED = "true"
$env:FINDY_CLOUD_CONSENT = "true"
$env:FINDY_CLOUD_DEVICE_TOKEN = "<fdev_...>"
$env:FINDY_CLOUD_BASE_URL = "http://127.0.0.1:8780"
& .venv314\Scripts\python.exe -m findy serve
# 4) 抓拍后检查 /api/status 的 cloud.outbox；失败可手动 POST /api/cloud/flush
```

## 5. 下一步

1. 真实 ESP32 上电后跑一次“真机抓拍 → 本地 → 云端”并保留证据（当前为 NOT VERIFIED）。
2. 网页端读取云端物品/观测（或本地服务代理云端视图），完成“网页读取展示”一段。
3. 物品档案/事件日志双向同步（冲突策略、用户授权、删除传播）。
4. TLS/反代与设备令牌轮换/吊销流程落地。
5. 授权 UI：网页里明确显示“是否上云/上传哪些字段/可撤销”，不再依赖手改配置文件。
