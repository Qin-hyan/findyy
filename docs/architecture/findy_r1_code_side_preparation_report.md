# Findy R1 代码侧准备报告（不依赖真实硬件）

> 阶段：**R1 代码侧准备**（用户 2026-11-27 指令："先做代码侧准备"）
> 执行时间：2026-11-27 20:30 – 20:55（Asia/Shanghai）
> 范围：Pi 5 采集 Source、独立采集服务、`change_events` schema、单元测试、与 v8 业务链兼容性
> 明确边界：**未登录 Pi、未安装 Pi 依赖、未改硬件配置、未启动真实摄像头、未调用云端、未改数据库结构**
> 测试性质：本轮全部为 **Mock / 合成帧** 测试，**不代表任何真实硬件验证结果**。

---

## 0. 结论摘要

| 项 | 结果 |
|---|---|
| Pi 采集 Source 代码结构 | ✅ 新增 `findy/edge/sources.py`（Picamera2 / V4L2 / Mock 三实现） |
| Camera Service ↔ v8 业务系统接口边界 | ✅ `findy/edge/contracts.py`（CameraSource / CaptureSink 两个 Protocol）+ `V8CaptureSink` 适配器 |
| 独立采集服务 | ✅ `findy/edge/service.py` + `findy/edge/__main__.py`（可脱离 FastAPI/Windows 运行，含退避重连） |
| `change_events` schema | ✅ 新增 `schema_change_events.sql` + `migrations.py`（**显式应用，启动不自动执行**） |
| 单元测试 | ✅ 新增 24 例（sources 6 / service 7 / schema 7 / guard 4）全部通过；v8 回归 27 例通过 |
| 现有业务链兼容性 | ✅ 未改 Observation/Identity/Object/Memory；仅在上传准备路径插入 1 处隐私守卫 |
| 生产库影响 | ✅ 无：真实库仍 `user_version=8`、43 表、无 `change_events`（dry-run 已核对） |
| 真实硬件验证 | ❌ 未做 —— 见 §6 `NOT VERIFIED` 清单 |

---

## 1. 交付文件

| 文件 | 类型 | 作用 |
|---|---|---|
| `findy/edge/__init__.py` | 新增 | 包导出 |
| `findy/edge/contracts.py` | 新增 | `CameraInfo`、`CameraSource`、`CaptureSink`、`EdgeCaptureResult`；复用 `findy.sources.Frame/CaptureMeta` |
| `findy/edge/sources.py` | 新增 | `PiCamera2Source`（CSI）、`V4L2Source`（USB UVC）、`MockCameraSource`（测试）、`create_edge_source()` 工厂 |
| `findy/edge/service.py` | 新增 | `EdgeCaptureService`（采集循环/状态机/退避重连/pause-resume/状态）+ `V8CaptureSink` 适配器 + `build_default_service()` |
| `findy/edge/__main__.py` | 新增 | `python -m findy.edge probe|status|once|serve` 独立入口 |
| `findy/edge/schema_change_events.sql` | 新增 | `change_events` + `reference_frames` DDL（含索引/唯一/CHECK） |
| `findy/edge/migrations.py` | 新增 | `apply_edge_schema()` / `edge_schema_status()` / `event_contract()`；**不被启动路径调用** |
| `findy/privacy_guard.py` | 新增 | 受保护原图运行期守卫（R0 方案 A 的代码侧落点） |
| `findy/refactor/capture.py` | **1 处最小修改** | `prepare_for_vision()` 在上传准备前调用 `assert_not_uploadable()` |
| `tests/test_edge_sources.py` | 新增 | 6 例：Mock 帧/元数据、耗尽与故障注入、工厂、V4L2 读失败、Picamera2 缺依赖提示 |
| `tests/test_edge_service.py` | 新增 | 7 例：单次成功/失败计数、sink 失败、退避上限、start/stop、hook、pause/resume、源类型拒绝 |
| `tests/test_change_events_schema.py` | 新增 | 7 例：建表/版本、幂等与 dry-run、dedupe 唯一、CHECK、FK、before/after 可空、契约字段 |
| `tests/test_privacy_guard.py` | 新增 | 4 例：路径判定、拒绝上传、状态统计、v8 路径拦截 |

---

## 2. 接口边界设计

```mermaid
graph LR
    subgraph PI["Raspberry Pi 5（Edge Core，新增）"]
        SRC["CameraSource（Protocol）<br/>Picamera2 / V4L2 / Mock"]
        SVC["EdgeCaptureService<br/>循环 / 退避 / 状态"]
        SINK["V8CaptureSink<br/>适配器"]
        EDGEAPI["Edge API（R1 之后接入）"]
    end
    subgraph CORE["Existing v8 Business Core（未改）"]
        CAP["V8CaptureEngine<br/>隐私 → 质量 → 落盘 → 入队"]
        PIPE["V8VisionPipeline<br/>VLM → Observation → Identity → Memory"]
        DB[("SQLite 43 表<br/>user_version=8")]
    end
    SRC -->|"Frame(jpeg, CaptureMeta)"| SVC
    SVC -->|"CaptureSink.capture(jpeg, meta)"| SINK
    SINK -->|"engine.capture(..., enqueue=True)"| CAP
    CAP --> DB
    CAP -->|"vision_jobs"| PIPE
    PIPE --> DB
    SVC -.->|"status()"| EDGEAPI
```

**边界规则**

1. 摄像头差异只在 `sources.py`；业务层看不到 Picamera2/V4L2 细节。
2. `EdgeCaptureService` 只做“取帧 + 交付 + 状态”，**不写业务表**（`V8CaptureEngine` 负责）。
3. 下游失败按“采集失败”计数并回退，不抛出到主循环之外。
4. 变化检测（R2）通过 `pre_capture_hook` 注入，不改执行器契约。
5. 现有 `create_source()` 未改动：`esp32` / `esp32_serial` / `replay` 链路保持原样；Edge 源通过独立工厂创建。

---

## 3. `change_events` schema 评审（对照 R0 数据契约，避免重复设计）

先核对 R0 已确定契约（`docs/architecture/pi5_desktop_target_architecture.md` §DB 归属、
`pi5_desktop_api_contract.md` 事件对象、`findy_r0_baseline_and_migration_readiness.md` §11），
本 schema 与之一致，并补足了契约中“状态/重试/隐私/审计”细节：

| 契约要求 | Schema 落点 | 说明 |
|---|---|---|
| 事件唯一标识 | `event_uid TEXT UNIQUE` | 格式 `evt-<UTCstamp>-<rand>`（API 层生成） |
| 状态机 | `state` + CHECK（10 态） | `suspected→confirming→confirmed→queued→uploading→uploaded`；旁路 `skipped/failed/expired/archived` |
| before/after 关键帧 | `before_capture_id` / `after_capture_id`（FK captures）+ `before_path` / `after_path` | ID 用于关联 v8 证据，路径冗余用于媒体轮转后追溯 |
| 参考帧引用 | `reference_frame_id` → `reference_frames(id)` | 参考帧独立成表，每相机一行 + 历史版本 |
| 时间戳 | `started_at_utc` / `confirmed_at_utc` / `created_at_utc` / `updated_at_utc` / `archived_at_utc` | 区分“观测到”“确认”“入库”三个时刻 |
| 事件去重 | `dedupe_key` + **UNIQUE INDEX** | 同物理变化跨重启只允许一条；与 API `idempotency_key` 分工：前者内容级、后者请求级 |
| 处理状态 | `processing_status`（6 态）+ `processing_error` + `upload_attempts` + `next_retry_at_utc` | 支持失败重试与退避调度 |
| 变化区域/评分/触发原因 | `regions_json` / `scores_json` / `confidence` / `trigger_reason` | 与变化检测引擎输出对齐（R2 填充） |
| 隐私 | `privacy_status` / `privacy_json` / `upload_authorized` | 默认 `unknown` / `0`，fail-closed |
| 审计 | `vision_job_id` / `vision_result_uid` / `prompt_version` | 可追溯到具体 VLM 结果与 prompt 版本 |

**与 R0 契约的差异（均为补充，不改变原字段语义）**：新增 `reference_frame_id`、
`upload_attempts`、`next_retry_at_utc`、`privacy_status/privacy_json`、`prompt_version`、
`processing_status/processing_error`、`archived_at_utc`。已在迁移模块 `event_contract()` 中导出给 API/桌面端生成类型。

**迁移策略**：`apply_edge_schema()` 幂等、显式调用；真实库 dry-run 结果为
`{"user_version":8,"applied":false,"missing_tables":["change_events","reference_frames"]}`，
即**未改动生产库**（复核见 §5.3）。

---

## 4. 与现有业务链的兼容性

| 关注点 | 结论 | 证据 |
|---|---|---|
| 是否重写 Observation/Identity/Object/Memory | **否**，一行未改 | `git diff --stat`（仅 `capture.py` 1 处守卫） |
| 采集结果如何进入业务链 | 复用 `V8CaptureEngine.capture(jpeg, meta, enqueue=True)` | `V8CaptureSink` |
| 是否新增必填字段到老表 | **否**，Edge 表全部新增 | `schema_change_events.sql` 只有 `CREATE TABLE IF NOT EXISTS` |
| 是否改变启动行为 | **否**：`create_app` / `init_schema` 不调用迁移 | `migrations.py` 头部说明 + 真实库校验 |
| 隐私链是否被绕过 | **否**：隐私仍在 `V8CaptureEngine` 内先于落盘/入队；新增的是“上传准备前的原图拦截” | `capture.py::prepare_for_vision` 守卫 |
| 旧链路是否受影响 | **否**：`create_source()` 未改；Edge 服务显式拒绝接管 `esp32` 源 | `_edge_source_kind()` + 单测 |
| 依赖 | **零新增依赖**：Picamera2 为 Pi 系统包（未安装）；`cv2`/`numpy` 已在现有 requirements | `requirements.txt` 未改 |

---

## 5. 测试结果

### 5.1 新增测试（Mock / 合成帧）

```
tests/test_edge_sources.py + test_edge_service.py + test_change_events_schema.py + test_privacy_guard.py
→ 24 passed in 1.91s
```

| 覆盖点 | 断言重点 |
|---|---|
| Mock 帧格式与元数据 | JPEG SOI、`time_source=host`、`device_seq` 单调唯一 |
| 故障注入 | `SourceError` 计数、下一帧恢复、sink 异常不冒泡 |
| 退避 | 1s→2s→4s→上限 5s；失败不杀死循环 |
| 生命周期 | start/stop/pause/resume/hook 调用次数、source.close() |
| schema | 建表、`user_version=9`、幂等、dry-run 不写、dedupe 唯一、CHECK、FK、before/after 可空 |
| 隐私守卫 | 受保护路径拒绝、普通媒体放行、v8 `prepare_for_vision` 返回 `stage=privacy_guard` |

### 5.2 v8 回归（确认未被破坏）

```
tests/test_v8_architecture.py + test_v8_e2e_api.py + test_privacy_superres.py
→ 27 passed in 12.01s
```

### 5.3 运行态与真实库核对

| 检查 | 结果 |
|---|---|
| `python -m findy.edge probe --kind mock` | `ok:true`，`kind=mock`，并显式标注 synthetic |
| `python -m findy.edge probe --kind v4l2` | `ok:false`，错误信息给出 `v4l2-ctl`/权限/占用排查方向（Windows 上预期失败） |
| `python -m findy.edge.migrations --config config/findy.yaml`（dry-run） | `applied:false`、`missing_tables:[change_events,reference_frames]` |
| 真实库 `PRAGMA user_version` / 表数 / `change_events` 是否存在 | **8 / 43 / 否** —— 未被改动 |
| 运行中服务 `GET /api/v2/health` | `ok:true`、`architecture:v8` |

> **声明**：以上全部为 Mock 测试与只读检查；**没有任何一项可被视为 Pi5 硬件验证**。

---

## 6. 尚未验证的硬件事项（`NOT VERIFIED`）

| # | 事项 | 为什么未验证 | 建议在 Pi 上确认的命令/方法 |
|---|---|---|---|
| 1 | Picamera2 实际可导入、API 版本兼容（`create_video_configuration` / `capture_array`） | 未登录 Pi、未安装依赖 | `python3 -c "import picamera2; print(picamera2.__version__)"` |
| 2 | IMX219 枚举与 1080p30 实际能力 | 无设备 | `rpicam-hello --list-cameras`、`rpicam-vid -t 5000 -o test.h264` |
| 3 | USB UVC 在 Pi 上的帧率/曝光/`CAP_V4L2` 行为 | 无设备 | `v4l2-ctl --list-devices`、`v4l2-ctl --list-formats-ext -d /dev/video0` |
| 4 | CSI + USB 双摄能否同时工作 | 官方无明文保证 | 同时开 Picamera2 + `cv2.VideoCapture(0)` 各跑 10 min |
| 5 | 取帧 + JPEG 编码的单帧耗时（Pi 上） | 无设备 | 用 `time.perf_counter` 采样 100 帧取中位数 |
| 6 | 无桌面环境下 `capture_array` 的依赖（libcamera 服务、内存） | 无设备 | `libcamera-hello -t 2000` + `free -m` |
| 7 | systemd 托管 `serve` 的稳定性、退出码、日志 | 未部署 | 见 §7 单元文件草案 |
| 8 | 服务用户是否在 `video` 组、`/dev/video*` 权限 | 未部署 | `id`、`ls -l /dev/video*` |
| 9 | Pi 上 `onnxruntime`/`cv2` 轮子可用性 | 未安装 | `pip install -r requirements.txt`（**需用户授权**） |

---

## 7. 下一步需要你在 Pi 上执行的操作（R1 实机准备）

> 以下命令**现在不要执行**，等我确认进入 R1 实机阶段、且你允许登录 Pi 后再做。顺序建议：

```bash
# 1) 只读确认系统与相机（不改任何配置）
cat /proc/device-tree/model
cat /etc/os-release | head -3
python3 --version
rpicam-hello --list-cameras
v4l2-ctl --list-devices

# 2) 只读确认 AI Kit（本阶段不用，仅登记）
lspci -vv | grep -A3 -i hailo || true
dpkg -l | grep -i hailo || true

# 3) 部署代码后跑 Mock 冒烟（不接触真实相机）
python3 -m findy.edge probe --kind mock
python3 -m pytest tests/test_edge_sources.py tests/test_edge_service.py -q

# 4) 单帧真实采集（这一步才算硬件验证；需你确认）
python3 -m findy.edge once --config config/findy.yaml
```

**systemd 单元草案**（部署阶段再落盘，`WorkingDirectory` 必须设置）：

```ini
[Unit]
Description=Findy Edge Core (Pi 5)
After=network-online.target

[Service]
WorkingDirectory=/opt/findy
Environment=TZ=Asia/Shanghai
ExecStart=/opt/findy/.venv/bin/python -m findy.edge serve --config /opt/findy/config/findy.yaml
Restart=always
RestartSec=5
WatchdogSec=15

[Install]
WantedBy=multi-user.target
```

---

## 8. 风险与对策

| # | 风险 | 影响 | 对策 |
|---|---|---|---|
| 1 | Picamera2 API 版本差异（Bookworm vs Trixie） | 采集不可用 | 已在封装层集中调用；实机首日先跑 `probe`，失败时按错误提示处理 |
| 2 | 双摄资源冲突（CSI+USB） | 只有一个可用 | Edge 服务设计为**单源单实例**；双摄留到独立进程方案 |
| 3 | 相机断连后重连产生重复帧 | 重复事件 | `captures` 唯一约束 + 后续 `dedupe_key` 双保险 |
| 4 | Edge 服务与旧 `esp32_serial` 链路抢设备 | 采集异常 | `_edge_source_kind()` 显式拒绝旧源；切换需显式改配置 |
| 5 | 配置误开 `retain_original=true` 触发 ACL 拒绝 | 采集失败（按设计失败） | 日志与错误信息明确；R2 只使用已打码关键帧 |
| 6 | 迁移被误执行 | 生产库结构变化 | 迁移只提供显式入口，未接入启动路径；报告与工具均标注 |

---

## 9. 未做（对照用户约束）

- ❌ 未恢复 DINOv2 / OWLv2；
- ❌ 未提前实现 Identity 外观向量；
- ❌ 未重写业务链、未修改无关模块（唯一改动是 `capture.py` 的 1 处隐私守卫）；
- ❌ 未登录 Pi、未安装依赖、未改硬件配置、未启动真实摄像头；
- ❌ 未改变 R0 已固化架构契约（schema 与契约一致，差异仅为补充字段并已记录）；
- ❌ 未改动生产数据库（dry-run 已核对 `user_version=8` / 43 表 / 无 `change_events`）；
- ❌ 未 push。

## 10. 下一步（等素材与授权）

- **R1 实机**：等你在 Pi 上配合（§7 命令）；在此之前 R1 只能用 Mock 证明代码正确，**不能声称硬件可用**。
- **R2**：仍 `BLOCKED / AWAITING USER DATA`，请按 `docs/testing/findy_r2_material_collection_guide.md` 采集素材。
- **R3 起**：在 R1/R2 验收通过前不启动。