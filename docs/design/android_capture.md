# Android 手机采集端（P0/P1 实现记录）

- 日期：2026-11-17
- 定位：Android 是统一采集架构中的另一种图像来源，不另建识别/身份系统。
- 代码：`web/mobile.html`（手机前台采集页）、`findy/api.py`（`/api/observe` 接受 `source_type`/`device_id`、`/mobile` 页面）、`findy/schema.sql`/`findy/db.py`（`captures.device_id`）、`findy/pipeline.py`（统一处理链路）。
- 测试：`tests/test_android_capture.py`（3 项）、`tests/test_devices.py`（3 项）；手机页面浏览器验收 **19/19 PASS**（Android 412×915 模拟，非真实手机）。截图：`docs/evidence/android/mobile_capture_emulated.png`（模拟数据，标 DEMO_SIMULATED）。

## 1. P0 设备核实结果（诚实）

| 项目 | 结果 | 证据/说明 |
|---|---|---|
| 手机型号 | **NOT VERIFIED** | 本机无 `adb` 设备（WeChat 自带 adb 显示无设备）；Windows 蓝牙设备名显示 `mobile-hotspot Reno14 Pro`，只能作为候选，未通过系统/ADB 确认 |
| Android 版本 | **NOT VERIFIED** | 未连接 USB 调试，无法读取 `ro.build.version.release` |
| 相机能力（前后置/分辨率） | **NOT VERIFIED** | 未在真实设备打开采集页；页面会读取浏览器实际能力，但尚未执行 |
| 是否安装 App / Root / 恢复出厂 | 均未做 | 采用浏览器页面，不安装 APK、不 Root、不影响日常使用 |

> 不能把“荣耀 80”或“mobile-hotspot Reno14 Pro”直接写成已确认设备；需用户确认型号或开启 USB 调试后再补 P0。

## 2. 实现方式与原因

当前环境没有 Android SDK/ADB 可用设备，且用户要求不影响日常使用、不安装高风险程序。最小可用方案是**手机浏览器采集页**：

- 打开 `http://<PC-IP>:<端口>/mobile`；
- 通过系统相机/相册选择照片（`<input type="file" capture="environment">`），无需安装 APK、无需 Root；
- 浏览器端压缩（最长边 1600px、JPEG 0.85），显示尺寸/大小；
- 用户点击“上传到 Findy”才提交，**不会自动/后台拍照**；
- 可暂停、退出；页面进入后台会停止实时相机（不会伪造后台运行）；
- 设备 ID 本地生成并持久化（`android-<时间>-<随机>`），可填写设备备注；页面会自动登记到本地 `devices` 清单（仅登记，**不是认证**，不签发 token）。

**限制（如实说明）：**

1. 手机通过局域网 HTTP 访问时，浏览器不允许网页直接调用摄像头（非 secure context）；此时用系统相机拍照后上传仍可用。
2. 实时相机仅在 HTTPS 或 localhost 可用；本轮**未提供 HTTPS 证书**，真实手机实时相机未验证。
3. **定时拍摄/后台采集未实现**：没有可靠 Android 后台权限，不伪造“后台运行成功”；P2 需要原生 App/Foreground Service 时再单独评估。
4. 手机型号/Android 版本/相机规格仍未核实。

## 3. 统一协议（复用现有观测接口）

`POST /api/observe`（multipart）：

| 字段 | 必填 | 说明 |
|---|---|---|
| `file` | 是 | JPEG/PNG，≤20MB |
| `source_type` | 否 | `upload`（默认）或 `android`；其他值 400 |
| `device_id` | 否 | Android 设备 ID（≤64 字），写入 `captures.device_id` |
| `captured_at_utc` | 否 | 客户端拍摄时间（ISO UTC）；缺失则 `time_synced=0`，不伪造 |
| `captured_at_local` | 否 | 本地时间字符串，仅用于展示 |

后端：`source_kind=android`、`device_id` 入库，进入同一检测/身份/记忆/事件链路；
`/api/objects`、`/api/observe` 返回 `source_kind` 与 `device_id`，网页来源徽标显示“手机”。

## 4. 验收结果

| 验收项 | 状态 | 证据 |
|---|---|---|
| 真实手机拍摄 | **NOT VERIFIED** | 尚未在真实手机打开页面 |
| 真实图片上传 | **NOT VERIFIED**（真实手机）；页面/接口 PASS | 手机模拟浏览器 13/13；API 测试 2 项 |
| 后端收到 `source_type=android` | PASS（测试） | `source_kind=android`、`device_id` 入库 |
| `capture_time` 正确 | PASS（测试） | 传入 UTC 时间原样入库，`time_synced=1`；页面显示手机/服务器时钟差，超 120 秒警告，但不擅自改时间 |
| 进入现有处理链路 | PASS（测试） | 生成 capture/detection/quality 字段，可查询 |
| 设备身份登记/绑定 | **PASS（本地登记，非认证）** | `devices` 表 + `POST /api/devices/register`、`GET /api/devices`；手机页自动登记；不签发 token，云端认证仍属阶段 4 |
| 暂停/恢复/退出 | PASS（页面模拟） | 暂停后上传/文件选择禁用，恢复后可用；退出关闭 |
| 不影响手机日常使用 | 设计上满足（浏览器、不安装） | 仍需真实手机确认 |
| 后台采集 | **NOT VERIFIED / 未实现** | Android 限制，不伪造 |

手机页面浏览器验收：页面加载、设备 ID、时钟差、压缩预览、客户端质量、上传成功、来源 android、设备登记、暂停/恢复、后端字段/尺寸、网页来源徽标等 19/19。

## 5. 与 ESP32 对照（未完成，不得提前下结论）

| 维度 | ESP32-S3-EYE | Android | 结论 |
|---|---|---|---|
| 图像清晰度 | 800×600 真实抓拍 | 未采集 | NOT VERIFIED |
| 小物体可见性 | 有真实检测样本 | 未采集 | NOT VERIFIED |
| 遮挡表现 | 未做对照 | 未采集 | NOT VERIFIED |
| 检测/身份关联 | 真实链路已跑通，小物品仍有重复建档 | 未接入真实照片 | NOT VERIFIED |
| 上传耗时 | 抓拍+下载中位 1.02–1.32s（soak） | 未测 | NOT VERIFIED |
| 图像大小 | 约 51–53KB（SVGA q10） | 压缩后约 8KB（纯色测试图） | 不可比 |
| 单次分析成本 | 本地 CPU，成本未计费 | 未测 | NOT VERIFIED |

**不能因为手机像素更高就认定识别更好**；需要同一桌面、同一物品、接近角度/光照下的真实对照。

## 6. 真实手机复现步骤（待执行）

1. 手机与电脑同一 Wi-Fi；
2. 在电脑启动 Findy，监听局域网：`python -m findy serve --host 0.0.0.0 --port 8765`（Windows 防火墙需允许 8765；默认 `127.0.0.1` 手机无法访问）；
3. 手机浏览器打开 `http://<PC-IP>:8765/mobile`；
4. 点击“调用系统相机拍照”，拍照→上传；记录设备型号、Android 版本、照片尺寸/大小、上传耗时；
5. 后端核对 `captures.source_kind=android`、`device_id`、`captured_at_*`；
6. 如需实时相机，需 HTTPS；本轮未提供证书，标 NOT VERIFIED。

## 7. 已知风险

- 手机浏览器页面在 HTTP 下不能实时取景，只能系统相机拍照；这会影响“定时/持续采集”的产品体验。
- 若后续要后台采集，必须开发原生 App + 前台服务/权限说明，并单独评估耗电、隐私和用户可控性；不能把浏览器页面说成后台采集。
- 真实手机型号/能力未核实，不能写入产品文案或验收报告为已确认。
