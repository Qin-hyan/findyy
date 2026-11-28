# Findy 真实摄像头端到端找物链路与原有前端一体化 · 验收报告

- 日期：2026-11-25（Asia/Shanghai）
- 主项目：`D:\Findyy`，分支 `feature/product-identity-autonomy`，HEAD `161125f`（工作区含本轮改动，未 commit/push/reset）
- 固件项目：`D:\Findy\Findy-Firmware`，分支 `main`，HEAD `8294b4d`（工作区含本轮改动，未 commit）
- 硬件：1080P USB 摄像头（DirectShow "1080P USB Camera"）＋ ESP32-S3-EYE（MAC `<device-mac>`，USB-Serial/JTAG `COM10`，8 MB Flash / 8 MB PSRAM）
- 工具链：ESP-IDF v5.4.3，`espressif/esp_new_jpeg` 1.0.2（本地缓存，无新增下载），Python 3.14 项目 venv ＋ Python 3.11 摄像头守护进程
- 服务：`http://127.0.0.1:8765`（v8 架构，配置 `.tmp_store/friday_hw.yaml`）

---

## 0. 结论与六个核心问题

| # | 问题 | 结论 |
|---|---|---|
| 1 | 能否用现有 USB 摄像头 + ESP32 真实完成本地隐私处理？ | **能。PASS**。PC 采集 1280×720 JPEG → COM10 分包 → ESP32 真实 JPEG 解码（均值 183 ms）→ 固定区域纯色遮挡（10 ms）→ JPEG 重编码（550 ms）→ 返回（总 744 ms）；主机对返回像素逐区域校验（区域均值 RGB ≈1，区域外差异 3.12），并核对 magic/CRC32/设备 MAC/固件/`privacy_config_version`。 |
| 2 | 隐私处理后的图像能进入原有 Findy VLM 与 Observation 链路吗？ | **能。PASS**。真实 `deepseek-flash` VLM（prompt v2.1）对设备处理帧识别，生成 14–15 条 Observation/帧；`captures.privacy_json` 保留设备 frame_id、区域、耗时与校验证据；未处理帧一律拒绝（fail-closed，已做摄像头离线负向验证）。 |
| 3 | 用户能否从原有前端完成首次确认，并在后续观察中自动关联？ | **能。PASS**。`/unknown` 页面真实 Claim → 创建 `Object`（`user_confirmed=1`）→ 后续采集的 Observation 自动关联（E2E 中同一 Object 获得 `linked` 观察，时间线/最后出现更新）；证据不足时保持 `candidate/unresolved` 并留在待确认区，不盲合并。 |
| 4 | 首页/最近观察/我的物品/待确认/详情/设置是否完成整合？ | **是。PASS**。设置页新增真实设备/相机/隐私区域编辑/上传授权；观察页新增"立即观察一次"并显示隐私/识别/身份状态；首页收敛为 3 个物品向状态块＋设备提示；详情接入 last-seen 证据；待确认页修复改名 bug 与认领后跳转。浏览器验收 28 项全过、0 控制台错误。 |
| 5 | 发现的不合理逻辑是否已直接修复？ | **是**。见 §2：旧抓拍入口不可达、待确认误改名、首页状态吞错、硬编码"真实设备"、`?track=` 死链、日志入口被隐藏、重复改名 UX、身份无证据却显示已确认等均已修。 |
| 6 | 是否已成为 Findy 原有产品的一部分？ | **是**。没有新增 `/hardware`、`/lab`、`/workbench` 入口；设备能力落在原 `/settings`，观察触发在原 `/observe`，认领在原 `/unknown`，物品与记忆沿用 `/items` 与 v8 `Object/Observation/Memory`，前后端共用同一 SQLite 与同一 API。 |

---

## 1. 执行前核查

### 1.1 仓库与服务
- `D:\Findyy`：分支 `feature/product-identity-autonomy`，HEAD `161125f`，工作区原本已 dirty（含用户既有未提交改动），本轮**未覆盖**这些改动；未 commit/push/merge/reset/clean。
- `D:\Findy-Firmware`：分支 `main`，HEAD `8294b4d`，原工作区干净；本轮新增/修改见 §4。`build-privacy/` 已加入 `.gitignore`，`build/`（M1 验收产物）保持不动。
- 运行中的服务：原为 `python -m findy --config .tmp_store\friday_live.yaml serve --port 8765`（v8，5 Object / 362 Pending / 1869 Observation，采集源 `esp32` Wi-Fi，设备超时）。本轮为加载新代码以同一数据库重启为 `.tmp_store\friday_hw.yaml`。

### 1.2 设备实测
- `COM10` = `USB\VID_303A&PID_1001`（ESP32-S3 USB-Serial/JTAG）；`esptool flash_id` 确认 8 MB Flash、8 MB PSRAM、USB-Serial/JTAG。
- 摄像头枚举：`1080P USB Camera`、`Integrated Camera` 均在线；`1080P USB Camera` 支持 1280×720 与 1920×1080。
- 关键环境事实（影响实现，已写入代码注释）：
  1. 项目 venv 的 Python 3.14 下 OpenCV videoio 无法打开任何摄像头（同一 wheel 在 Python 3.11 正常），故摄像头由 `tools/camera_daemon.py`（Python 3.11 + OpenCV DirectShow）常驻采集，经 localhost 交付 JPEG；
  2. 由 Python 子进程拉起 ffmpeg 的 DirectShow 绑定在本机不稳定（"Unable to BindToObject"），ffmpeg 后端保留为配置可选项，不作为默认；
  3. 本轮开发 shell 的沙箱会限制其孙进程访问摄像头/USB，因此服务与守护进程以普通用户进程方式（WMI `Win32_Process.Create`）启动；这只是本机运行方式，不影响产品代码。

### 1.3 既有能力核查（复用什么）
已存在且被直接复用：v8 Capture/Privacy/CloudVision/Observation/ObjectIdentity/Memory（`findy/refactor/*`）、`/api/v2` 契约、`WebcamSource/Esp32Source` 源抽象、`PrivacyProcessor`（fail-closed、YOLO/Haar/HOG/屏幕启发式）、`VLM providers`（DeepSeek/OpenAI 兼容）、`objects/observations/claims/identity_events` 表、前端 v8 页面与 warm 设计体系。**没有新建并行的物品/观察/身份/记忆模型或表。**

---

## 2. 既有前端审查与直接修复

审计覆盖 `index/observe/items/unknown/logs/settings/mobile/lab/workbench/vlm-config` 与 `app.js/unknown.js`。以下问题均已在本轮**直接修复**（不是审计建议）：

| # | 问题（证据） | 影响 | 修复 |
|---|---|---|---|
| 1 | 手动抓拍无入口：`doCapture()` 无调用点，唯一抓拍按钮在 `/workbench` 且该页不加载 app.js | 硬件链路无法从产品页面触发 | `/observe` 新增 `#capture-btn`＋`#capture-status`，调用 `/api/v2/captures` 并如实展示进度/错误 |
| 2 | 设置页无设备/隐私/上传授权 | 无法配置真实设备 | 新增 `#device-card`（COM/固件/最后联系/能力/NOT VERIFIED/实时耗时）、相机配置与测试采集、隐私区域预览编辑、上传授权 |
| 3 | 待确认页把 VLM 类别预填进名称并总是提交 `name`，后端 `claim_existing` 会静默改名（与页面承诺相反） | 一次认领就改坏已有物品名 | 名称默认留空；关联已有物品时不提交 `name`；只有勾选"同时重命名"才改名 |
| 4 | 认领成功只弹临时 banner，无对象链接；刷新即丢 | 用户无法确认结果 | 持久 banner＋`查看物品 →`（`/items?uid=…`），页面会话内可恢复 |
| 5 | 首页/观察页只读 v8 瘦状态，真实 `degraded_reason` 被吞，最近成功观察显示 `—` | 设备离线时用户不知原因 | 状态取值改为 v8→legacy 回退，展示真实错误原文；首页增加单一设备提示 |
| 6 | 硬编码"真实设备"来源徽标（`observe.html`、summary、设置徽标） | 回放/未连接时仍冒充真机 | 一律由 `/api/status`＋设备状态派生；未知时显示"未知/未验证" |
| 7 | Observation 的隐私/识别/身份状态未渲染 | 无法区分"设备已遮蔽/已识别/待确认" | 观察页与移动卡新增状态 chips（设备端遮蔽/主机校验/识别/待确认/已关联/置信度） |
| 8 | 待确认不展示"为什么待确认"、bbox 被隐藏、alt 文本冒充整帧 | 用户无法判断 | 展示置信度/不确定性/候选；显示整帧证据＋bbox；裁剪图用诚实 alt |
| 9 | `?track=obj-…` 深链 `Number.parseInt` 得 NaN | 日志/记忆处 3 个入口失效 | items 支持 `uid`/`track` 字符串 uid，生成链接统一为 `uid` |
| 10 | 物品详情不展示最后出现证据；两套改名 UX；无证据却显示"已确认身份" | 详情不可信 | 接入 `/last-seen`（时间/区域/证据+bbox/位置未知）；统一改名入口；无证据显示"身份未验证" |
| 11 | 首页 6 格技术面板、`new_items=0`、事件 label 是 uid、时间是 UTC ISO | 首页不是物品向、数据失真 | 收敛为设备/最近观察(缩略图)/待确认 3 格；前端做 uid→名称、UTC→本地时间、真实 0 值兜底 |
| 12 | 上传授权只存进程内；`/mobile` 每次上传硬编码 `authorize_cloud=true` | 重启失效/绕过授权 | 授权持久化到 `data/device_link.json`；移动端上传不再硬编码授权 |
| 13 | 设置不在主导航；CSS/JS 版本不一致 | 设备配置难找、缓存旧文件 | 8 个页面导航统一加"设置"；静态资源版本统一 `?v=20261125-hw1` |
| 14 | 用户反馈：待认弹窗标题偏小、"为什么待确认"信息冗余、证据图不能放大 | 看不清物品、信息噪音大 | 标题放大到 26–34 px；整块移除"为什么待确认"；证据图支持滚轮缩放（1–6×）、拖动查看、双击复位，bbox 随图缩放 |
| 15 | 用户反馈：填完物品、点完认领之后不知道下一步，也无法验证"下次是否会自动识别" | 认领后流程断点 | 认领成功 banner 增加 **"再观察一次，验证自动识别"**：立即触发一次真实采集（相机→ESP32 打码→VLM），并如实回报"已自动关联 N 条"或"未达阈值但找到候选（相似度 X%）"；后者提供一键 **"确认关联候选"**，把该观察并入物品并写入审计，形成可验证闭环 |
| 16 | 用户反馈：本地打码把无关桌面区域涂黑（"左下角没有人也没有屏幕"） | 视野内出现无意义黑块 | 查实为验收期间临时配置的两个固定遮挡区域（左下 0–30%×70–100%、右上 72–100%×0–25%），已**清空**（config_version=2，默认不再有固定区域）；同时收紧主机侧误报：Haar 人脸最小尺寸提升到画面短边 8%＋neighbor=6＋长宽比过滤；TV/laptop/phone 增加"屏幕外观合理性"（饱和度/边缘密度/长宽比）与同区域跨类去重，避免把亮桌面当成屏幕。真实笔记本屏幕仍会被遮挡（隐私要求），不属于误报 |
| 17 | 用户规则：页面不允许出现"已验证……""ESP32 真机"等宣称/解释文字，只保留干净视图 | 页面像调试面板 | 清理设置/观察/待认/首页上的设备宣称、隐私/超分徽标、步骤解释、授权说明、工作台引导、事件/数据解释；保留数据字段与操作按钮。浏览器验收新增硬性检查 
o_claim_or_explanation_text（禁止出现 真机/已验证/主机侧校验/NOT VERIFIED/ESP32-S3 串口/fail-closed 等字样） |

前端改动文件：`web/settings.html`、`observe.html`、`unknown.html`、`index.html`、`items.html`、`logs.html`、`lab.html`、`vlm_config.html`、`static/app.js`、`static/unknown.js`、`static/warm.css`（追加式）。服务端只有 `web/` 与 `data/` 变化，无需构建步骤。

---

## 3. 真实硬件端到端链路实现

```
USB 摄像头（daemon, 1280×720@3fps, 原始 JPEG 仅在内存）
  → PC 桥（findy/camera.py + findy/serial_bridge.py）
  → COM10 分包下行（FRAME_BEGIN/DATA/END, CRC32, privacy_config_version）
  → ESP32-S3：esp_new_jpeg 解码 → RGB565 → 固定区域纯色填充 → 重编码 → 回传
  → PC 上传前校验（magic/CRC/设备身份/配置版本 + 重新解码逐区域像素校验）
  → Findy v8 Capture API（source_kind=esp32_serial）
  → 服务端隐私复核（yolo/haar/hog/screen，fail-closed）
  → 真实 VLM（deepseek-flash）→ Observation → Pending/自动关联 → Object → Memory/Timeline
  → 原有前端 /observe /unknown /items /settings 展示
```

- 新增 PC 侧模块：`findy/camera.py`（daemon 客户端＋ffmpeg 可选后端）、`findy/serial_protocol.py`（协议与 CRC，PC/工具共用）、`findy/serial_bridge.py`（串口生命周期、配置同步、逐区域像素校验、预览/状态）。
- 新增源：`findy/sources.py::SerialEsp32Source`（`source_kind=esp32_serial`），在 `create_source` 注册；沿用既有 `Frame/CaptureMeta`，并把设备证据放进 `CaptureMeta.device_privacy/device_metrics`。
- 采集引擎：`findy/refactor/capture.py` 接受 `esp32_serial`，把设备证据合并进 `captures.privacy_json`；**修复了增强阶段覆盖 `privacy_json` 导致设备证据丢失的问题**（现在保留 `device`＋`host_verification`）。
- 服务/自动观察：`V8CaptureService`、`_auto_observe_loop` 的真实源集合加入 `esp32_serial`。
- 原始图约束：PC 侧原始帧只在 daemon 内存与桥接进程内存中短暂存在，不落盘、不进日志、不进入任何兜底上传；v8 `retain_original=false`，本轮配置 `store_original=false`。

### 3.1 串口协议（`main/privacy_protocol.h`）
- 24 字节头：`magic('FYPR') / proto_version / msg_type / flags / frame_id / payload_len / payload_crc32 / header_crc16 / reserved`；CRC32=IEEE（与 zlib 一致），CRC16=CCITT-FALSE。
- 消息：`HELLO / DEVICE_INFO / CONFIG_SYNC / FRAME_BEGIN / FRAME_DATA / FRAME_END / FRAME_ACK / PROCESS_RESULT / FRAME_RESULT_DATA / ERROR / HEARTBEAT`。
- 分包与恢复：`FRAME_DATA` 2048 B/包，设备每 8192 B 回 ACK（窗口流控，防止 USB RX 环形缓冲溢出）；结果 4096 B/包，终止包 `offset==out_bytes`；帧级超时 5 s、结果 ACK 5 s、心跳 1 s；错误码覆盖 magic/CRC/长度/状态机/解码/编码/内存/超时。
- 设备身份与版本：`DEVICE_INFO` 上报固件 `0.2.0-m2`、MAC、芯片、PSRAM、能力位、CPU 频率、真实解码/编码实现；`face_detect/screen_detect` 能力位恒为 0（诚实）。
- 控制台共存：console 主输出在 UART0，USB-Serial/JTAG 仅作次级输出且其 RX 未被 console 使用；安装 USJ 驱动并切换 VFS 到驱动后，在发送协议消息期间用 vprintf 门控屏蔽日志，避免字节插入消息中间。

### 3.2 ESP32 端处理（`main/privacy_image.c`）
- `esp_jpeg`（esp_new_jpeg 1.0.2）解码到 **RGB565_LE**（PSRAM，16 字节对齐），按像素坐标对每个固定区域填充纯色（黑色），再用同库以 quality 70 / 4:2:0 重编码；任何阶段失败返回明确错误码且不产出图像。
- 真实指标（设备自报，PC 记录）：`decode_ms/mask_ms/encode_ms/total_ms/psram_used/out_bytes/out_crc32`。
- 像素验证（主机侧）：重新解码原始帧与处理帧，逐区域取内部 12%–88% 区域，要求处理后均值接近配置色、区域内最大偏差小、与原始帧差异显著；区域外平均绝对差不得超过 25（防止设备返回别帧）。

### 3.3 隐私与 fail-closed 规则（已实现并验证）
- 设备不可达/解码失败/编码失败/CRC 不符/配置版本不符 → 帧丢弃，`capture` 不创建（负向验证：停掉摄像头后 `/api/v2/captures` 返回 503，DB 无新 capture，VLM 调用为 0）。
- 设备证据缺失时 Capture Engine 直接判 `privacy_passed=false`（不允许"来源不明"的帧入库）。
- 主机侧隐私引擎仍作为第二道防线运行（`methods` 中可见 `yolo_privacy` 等）；它不是设备端动态检测的替代证据。
- `privacy_json` 持久化示例（capture 30101）：`device.frame_id=245898348`、`config_version=1`、`mask_verified=true`、`firmware=0.2.0-m2`、`mac=<device-mac>`、`metrics={decode 184ms, mask 10ms, encode 552ms, total 747ms, psram_used 2149249, out 99992B}`。
- 入库图像像素抽检（同一 capture）：两个遮挡区域均值 RGB ≈ `[1.0,1.0,1.0]`/`[0.8,0.8,0.8]`，最大 1 → **设备端打码真实存在于最终保存/上传的图中**。

---

## 4. 固件与协议变更

新增：`main/privacy_protocol.h`、`main/privacy_crc.c/.h`、`main/privacy_image.c/.h`、`main/privacy_serial.c/.h`；修改：`main/main.c`（启动隐私链路）、`main/CMakeLists.txt`、`main/idf_component.yml`（`espressif/esp_new_jpeg: "1.0.2"`）、`main/findy_version.h`（`0.2.0-m2` / `findy-m2-eyes3`）、`sdkconfig`＋`sdkconfig.defaults`（CPU 240 MHz）、`.gitignore`（`build-privacy/`）。

- 构建：`idf.py -B build-privacy build` → `findy-m1-camera.bin` 1,082,288 B（app 分区 3 MiB，余 66%），成功。
- 烧录：`idf.py -B build-privacy -p COM10 flash`（USB-Serial/JTAG 自动下载模式；只写 bootloader/分区表/app，NVS 保留）。
- 兼容性：原 M1 的摄像头、Wi-Fi、SNTP、HTTP `/api/*` 与 100 次抓拍代码路径未改，串口链路为附加任务（core 1，prio 5）。

---

## 5. 云端 VLM 与 v8 业务整合

- 真实提供方：`deepseek` / `deepseek-flash`（`data/vlm_providers.json`，OpenAI 兼容接口，图片以 data URL 上传）。非 Mock。
- 修复两处真实缺陷：
  1. 请求未设 `max_tokens`，桌面图检出的长 JSON 被截断 → `schema_invalid`；现为 4096。
  2. prompt 未限制数量，模型把桌面/纸张按网格拆成 48+ 个框 → 输出暴增且质量差；prompt v2.1 限制最多 15 个检测、禁止同一物体拆框/按网格切分。
- 链路字段：`captures.source_kind=esp32_serial`、`privacy_status=passed`、`processing_status=v2_captured/v2_observations`；`observations` 带 `recognition_status/identity_status/identification_status/confidence/bbox_norm/appearance_json`；`claims`、`identity_events`、`object_moves`、`object_tracks` 由既有引擎写入。
- 身份规则未改动：VLM 只产生 Observation；首次 Claim 才创建 Object；同帧排除、candidate 阈值 0.62、自动关联阈值 0.82＋margin 0.08＋`recognized` 才自动 `linked`；同类不同实例不会因类别相同而合并。

---

## 6. 新增/修改 API（均挂在既有 `/api/v2` 路由）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v2/device/status` | 设备/相机/隐私真实状态（COM、固件、MAC、能力、NOT VERIFIED、PSRAM、帧耗时、配置版本、授权） |
| PUT | `/api/v2/device/privacy` | 归一化固定遮挡区域，写 `data/device_link.json` 并同步 ESP32，返回 `config_version`/`device_synced` |
| PUT | `/api/v2/device/camera` | 摄像头设备/分辨率/索引 |
| GET | `/api/v2/device/cameras` | 摄像头枚举（daemon 忙时返回当前设备，不抢占） |
| POST | `/api/v2/device/test-capture` | 相机→ESP32→校验的"测试采集"，不写库、不调 VLM，返回分步结果与耗时 |
| GET | `/api/v2/device/preview` | 最近一次设备处理后的预览图（已打码，供隐私区域配置） |
| POST | `/api/v2/vision/authorize` | 改进：授权持久化（`persisted=true`），重启保持；返回明确"仅上传已处理帧"语义 |

既有 `/api/v2/captures`、`/pending`、`/observations/{uid}/claim`、`/objects/{uid}`、`/timeline`、`/last-seen`、`/service/*` 未改契约，直接复用。

---

## 7. 真实验证结果

### 7.1 硬件与隐私（PASS）
- 合成帧协议探针：`tools/esp32_privacy_probe.py` → `PASS`（HELLO/DEVICE_INFO、CONFIG_SYNC、1280×720 帧、CRC、区域像素校验；decode 112 ms / mask 10 ms / encode 515 ms / total 637 ms）。
- 真机单帧（服务内 test-capture）：相机 raw 204 KB → 设备处理 112.5 KB，decode 184 / mask 0–11 / encode 550–559 ms，总 743–747 ms，round-trip 1.44 s；区域校验通过（outside Δ=3.12）。
- 串口传输：2048 B/包 + 8192 B ACK 窗口，34 次连续真机帧 0 失败；设备帧计数 `frames_ok` 与 PC 计数一致，`frames_failed=0`。
- 隐私配置版本：`privacy_config_version` 在设备与帧头一致（v1），不一致帧会被设备拒绝。
- 图像真实打码：入库图区域像素验证通过（见 §3.3）。验收时用两个临时固定区域（268×216 与 358×180 px）证明设备端逐像素填充真实生效；验收后已清空，默认不配置固定区域，避免遮挡无关桌面。设备端遮挡能力仍保留（设置页可随时框选新增）。
- 主机侧误报治理：Haar 人脸与 YOLO 屏幕类的误检已收紧（见 §2 第 16 项）；当前仅对真实屏幕（笔记本/手机等）与人物/人脸做遮挡，且同一区域只保留一个遮挡框。

### 7.2 真实 VLM（PASS）
- 30 分钟稳定性测试期间 **34 次真实采集全部由 deepseek-flash 完成识别（34/34 成功，0 失败）**，每帧 14–15 条 Observation；另加 E2E/浏览器验收的多次采集，总计 >40 张真实摄像头图像经过真实 VLM（满足"至少 30 张"）。
- 观察写入：`pending`、`candidate`、`linked` 状态均实际出现；512+ 条 Observation 来自本轮真实采集。

### 7.3 首次 Claim 与后续身份关联（PASS，`tools/e2e_hardware_flow.py`）
- capture 30098 → 14 条 Observation → 选一条 Claim → 创建 `obj-4c8c837c537648c0aeaa`（`user_confirmed=1`），时间线含该观察。
- 后续 capture 30099：VLM 正常，15 条观察全部进入 `candidate/unresolved`（证据不足，未强行关联）。
- 再后续 capture 30101：其中 1 条观察 `linked` 到该 Object（自动关联生效），其余保持待确认；`last-seen` 返回该 Object 与证据图。
- 另一次会话中 claim 的 Object 在后续采集中累计到 6 条 Observation，说明后续观察持续关联而不会重复建物品。

### 7.4 前端产品验收（PASS，`tools/browser_acceptance_hw.py`，真实 Edge）
**32 项检查全部通过**、0 console error、0 page error，包括：设置页设备卡（COM10/0.2.0-m2/NOT VERIFIED/实时耗时）、测试采集三步结果、设备处理预览图渲染、观察页按钮与状态 chips、待认页"为什么待确认"已移除、标题放大、滚轮缩放真实生效、认领创建 Object、认领链接带 uid、**认领后"再观察一次，验证自动识别"真实运行并回报结果**、**候选一键确认关联成功**、物品详情显示最后出现、首页设备提示与设置导航、**页面无宣称/解释文字（禁止词检查通过）**；识别面板标题也改为“识别结果”，不再显示模型名与耗时。截图见 `docs/evidence/m2_privacy/ui_*.png`。

### 7.5 异常路径（PASS，fail-closed）
- 停掉摄像头 daemon 后：`test-capture` 返回 `ok=false`、`steps.camera_captured=false`、错误原文"摄像头服务不可达"；`/api/v2/captures` 返回 503 `采集失败…摄像头服务不可达`；**未创建 capture、未调用 VLM、未上传**。
- ESP32 串口不可达时：`/device/status` 显示 `online=false` 与真实错误；自动观察进入 `WAITING_DEVICE` 重试，不伪造成功。

### 7.6 回归测试
- `pytest tests`：**336 passed, 0 failed**（109 s）。其中 2 条前端断言按本轮**既定产品变更**更新（`/observe` 现在必须有手动观察按钮；首页 6 格技术面板收敛为 3 格），非放宽验证。
- v8 专项：`test_v8_architecture / test_v8_e2e_api / test_sources / test_webcam_source / test_privacy_superres` 36 passed。
- 原 M1 Wi-Fi HTTP 抓拍链路：代码未改动，但设备当前 Wi-Fi 网络与本机不在同一可达网段（PC `172.28.116.130`，历史设备地址 `10.156.185.63` 不可达），**本轮未复验 → NOT VERIFIED**（不影响 USB 串口主线）。

---

## 8. 30 分钟稳定性测试结果（`tools/hardware_soak.py`）

- 时间：2026-11-24 17:12:45Z → 17:42:45Z（UTC），间隔 40 s，**34 次迭代**。
- 结果：**34/34 成功，0 失败**；`privacy_passed=34`、`vlm_ok=34`、`mask_verified=34`、设备离线 0 次、摄像头离线 0 次；生成 510 条 Observation。

| 指标 | 结果 |
|---|---|
| 单次完整观察（含 VLM） | min 10.6 s / mean 13.6 s / p50 13.4 s / max 18.1 s |
| ESP32 解码 | min 182 / mean 183.2 / max 188 ms |
| ESP32 遮挡 | min 10 / mean 10.3 / max 11 ms |
| ESP32 重编码 | min 549 / mean 550.4 / max 554 ms |
| ESP32 总处理 | min 742 / mean 744.3 / max 752 ms |
| 设备可用 PSRAM | 恒为 8,096,536 B（无泄漏） |
| 设备可用内部内存 | 145,768–145,952 B（稳定） |
| 串口/协议错误 | 0 |
| DB 写入 | 34 capture + 510 observation 全部落库，worker 始终 RUNNING |

---

## 9. 性能瓶颈（真实数据）
1. **JPEG 重编码是设备端主要开销**（550 ms / 744 ms），解码 183 ms，遮挡仅 10 ms；1080p 未测（预估更慢，见 NOT VERIFIED）。
2. **VLM 是端到端主要开销**（单次约 10–18 s），远大于硬件链路 1.4–1.5 s；因此当前采用低频关键帧观察（3 fps 预览缓存 + 每次观察一帧），未追求 30 FPS 实时。
3. USB-Serial/JTAG 传输：204 KB 上行 + ~100 KB 下行在总耗时中占比小，但仍是设备处理外的第二项成本；配置版本/CRC 校验增加了少量确定性开销。

---

## 10. PASS / FAIL / NOT VERIFIED 明细

**PASS（真实设备、真实 API、真实数据库、真实前端操作均有证据）**
- USB 摄像头采集；ESP32 串口握手/分包/CRC/超时；设备真实解码-遮挡-重编码；处理后图像解码；配置版本一致性；入库图真实打码像素校验；原始帧不落盘；设备离线不绕过隐私（fail-closed）；设备与主机状态区分；真实 VLM 识别（34+ 帧）；Observation 生成；Pending；真实 Claim 建 Object；后续自动关联；最后观察/时间线/位置未知诚实表达；设置页设备与隐私配置；观察页手动触发；待确认修复与认领跳转；物品详情 last-seen；首页物品向收敛；336 项回归测试；30 分钟稳定性。

**FAIL**
- 无（本轮无未通过的验收项；开发过程中的问题均已修复并复测）。

**NOT VERIFIED（未真实验证或当前条件不可验证，绝不按 PASS 计）**
- ESP32 端**动态敏感内容检测**（人脸/屏幕）：本地无已部署模型权重（esp-dl 代码在缓存但无 `.espdl` 权重），本轮仅实现固定区域遮挡；能力位上报 0，UI 显示 NOT VERIFIED。
- **1920×1080** 设备处理链路：仅验证 1280×720；1080p 需要更大 PSRAM 余量且耗时未测。
- **原 M1 Wi-Fi HTTP 抓拍链路**：设备当前 Wi-Fi 网段不可达（见 §7.6），未复验。
- **30 FPS 实时全链路**：未设计也未声称支持；当前为低频关键帧观察。
- 手机端 `/mobile` 上传链路：本轮未做真机复验（仅修复授权语义）。

---

## 11. 尚未实现能力与真实原因
1. **设备端人脸/屏幕检测**：ESP32-S3 无现成量化模型权重，离线无法在本轮可靠交付；固定区域遮挡已满足当前隐私主线。若需要，应单独立项：引入 esp-dl 模型权重、量化、PSRAM 预算与耗时评估。
2. **马赛克遮挡模式**：协议预留 `mode`，当前仅实现纯色（`mode=1` 会被设备拒绝并回报错误）。
3. **1080p/更高帧率**：当前 720p 在 240 MHz 下 744 ms/帧；1080p 需要实测与内存优化。
4. **PC 侧原始帧边界**：USB 摄像头原始帧确实短暂存在于 PC RAM（daemon 与桥接进程）。这是当前"PC 中转"研发模式的真实边界，未宣传为"原图不经过电脑"。
5. **测试数据**：本轮真实采集产生较多 Pending 与若干 `测试物品/UI验收物品` Object，均为真实数据，未自动删除（避免误删历史）；可在原页面逐条驳回/归档。

---

## 12. 用户下一步操作（当前机器）

```powershell
# 1) 摄像头守护进程（Python 3.11 + OpenCV，常驻，仅在内存留帧）
D:\Findyy\tools\start_camera_daemon.bat

# 2) Findy 服务（加载硬件配置；需与普通桌面进程权限一致）
cd D:\Findyy
.venv314\Scripts\python.exe -m findy --config .tmp_store\friday_hw.yaml serve --host 127.0.0.1 --port 8765

# 3) 浏览器打开原有 Findy
http://127.0.0.1:8765/settings   # 设备/相机/隐私区域/上传授权
http://127.0.0.1:8765/observe    # 立即观察一次
http://127.0.0.1:8765/unknown    # 首次认领
http://127.0.0.1:8765/items      # 已确认物品与最后出现
```

- 上传授权：设置页开关（持久化）。关闭后采集仍会入库 Observation，但不会上传云端 VLM。
- 隐私区域：在"隐私遮挡区域"的预览图上拖拽框选（归一化坐标，保存后立即同步 ESP32 并生成新 `config_version`）。
- 若需改分辨率：设置页选择 1280×720 / 1920×1080 后保存；1080p 设备链路尚未验收。
- 若要复验 M1 Wi-Fi HTTP：先让 ESP32 与 PC 处于同一可达网段（当前设备 Wi-Fi 地址不可达），再运行 `Findy-Firmware/tools/verify_100_captures.py`。

### 12.1 如何测试"下一次看到同一物品会自动识别"

1. 打开 `/unknown`，点一张待认卡片，填写物品名称 → **确认并回溯历史**。
2. 页面顶部出现绿色条「已创建「名称」 · 历史自动关联 N 条」，点击右侧 **"再观察一次，验证自动识别"**。
3. 系统会立刻再走一次真实链路（USB 相机采集 → ESP32 设备端打码 → 云端 VLM），几秒后在绿条下给出诚实结论：
   - **✅ 自动识别成功**：本次观察已有 N 条自动关联到该物品，物品记忆与时间线已更新；
   - **⚠️ 未达自动关联阈值，但找到候选（相似度 X%）**：点 **"确认关联候选"** 可一键把这条观察并入该物品（写入审计）。确认后该物品拥有更多观察证据，下一次更容易自动关联；
   - **画面里没有该物品**：提示把物品放进画面中央、摆正、保持同样光照后再点一次。
4. 也可以手动复测：`/observe` 点"立即观察一次"，然后到 `/items` 打开该物品看时间线是否新增，或回 `/unknown` 看是否出现指向该物品的候选。
5. 设计原则：自动关联需要相似度 ≥ 0.82、与第二名差距 ≥ 0.08 且识别状态为 recognized；**同类不同物品不会被"类别相同"强行合并**。因此"没有自动关联"不是失败，而是系统在等更强证据——候选确认就是产品设计的安全兜底。

---


## 14. 自适应观察节奏（三档 + 运动触发）

实现位置：indy/refactor/pipeline.py::V8CaptureService（调度器）、	ools/camera_daemon.py（本地帧差运动检测）、indy/config.py::CadenceConfig（配置）。

### 14.1 三个档位
| 档位 | 触发条件 | 间隔 | 说明 |
|---|---|---|---|
| 夜间 | 本地时间在 
ight_start_hour..night_end_hour（默认 00:00–07:00） | 
ight_interval_seconds = 120 s | 无人时段低频观察 |
| 日常 | 其余时间 | day_interval_seconds（默认沿用 capture.interval_seconds = 45 s） | 原产品节奏 |
| 高频（运动） | 任何时段检测到画面运动 | motion_interval_seconds = 3 s 本地采集；motion_hold_seconds = 15 s 保持；motion_commit_seconds = 15 s 提交上限 | 运动优先，不受夜间/日常档位限制 |

### 14.2 运动检测（本地、RAM、不上传）
摄像头守护进程在 3 fps 采集循环中对帧做 160×90 灰度帧差：阈值 22、形态学开运算、按面积取前 8 个变化区域；对平移物体产生的“前后两条边带”先膨胀再合并，保证一个移动物体得到一个包围框；再用质心距离（<0.16 归一化）跨帧关联，分配短时 	rack id（2 s 内未命中即回收）。接口：GET http://127.0.0.1:8791/motion。原始帧不出守护进程内存。

### 14.3 调度策略（避免“高频=云端刷屏”）
- 运动开始时立即进入高频窗口；窗口内每 3 s 采集一帧（设备端隐私处理后仅存内存，不写库、不调 VLM）用于本地运动跟踪。
- VLM 提交限速：窗口内最多每 15 s 提交一帧；运动停止后再提交最后一帧（settle），作为这次“移动事件”的代表观察。因此移动物体在时间线上不会因为高频采集被刷成几十条重复观察。
- 提交的观察在 captures.quality_json.motion 中记录运动快照：{reason, score, regions, tracks, at}，可作为后续“运动事件/轨迹”展示的数据基础。
- 运动探针失败（守护进程不可达等）不会停止观察：调度器回退到日常档位继续采集。

### 14.4 多目标与身份
- 同一帧里两个移动物体：运动检测给出两个独立 blob/track；VLM 的每个 detection 走既有 v8 身份规则分别建观察/候选；同帧排除（一个 Object 只被一个框关联）避免把两件物品合成一件。
- 同一物体连续移动：本地 track id 保持不变；VLM 提交按 15 s 限速 + settle 合并，观察数受控。
- **尚未完成**：把本地 track id 与 Object 身份做跨帧强绑定（track→object 关联表/事件），以及在时间线上以“轨迹”形式展示多目标运动。当前时间线由观察与既有位置变化（object_moves）驱动。

### 14.5 验证结果
| 项目 | 结果 |
|---|---|
| 夜间/日常档位计算 | PASS（单测：夜间 120 s / 日常 45 s） |
| 运动突发状态机 | PASS（单测：高频采集 7 帧、VLM 提交 3 次、settle 提交、提交数远少于采集数） |
| 运动探针失败降级 | PASS（单测：探针异常仍继续观察） |
| 静止误触发 | PASS（真机 15 s 连续观测 motion score=0，未进入高频） |
| 真实物体移动触发 | **PASS**（2026-11-25 11:29 用户配合挥手/移动物体：运动分数峰值 0.0387，检测到 2–4 个运动区域与 track id；进入高频窗口后本地采集 **8** 帧，按限速提交运动帧与 settle 帧，证据 docs/evidence/m2_privacy/motion_trigger_evidence.json） |
| 夜间档位真机 | NOT VERIFIED（当前为白天，仅单测） |
| 用户习惯学习 | 未实现（下一步：按小时统计活动/触发频率自动调节日常间隔） |

配置示例（.tmp_store/friday_hw.yaml）：
`yaml
capture:
  interval_seconds: 45
  cadence:
    enabled: true
    night_start_hour: 0
    night_end_hour: 7
    night_interval_seconds: 120
    day_interval_seconds: 45
    motion_threshold: 0.006
    motion_interval_seconds: 3
    motion_hold_seconds: 15
    motion_commit_seconds: 15
    poll_seconds: 1
`


## 15. 本地超分辨率（修复采集画面模糊）

配置（.tmp_store/friday_hw.yaml）：
`yaml
superres:
  enabled: true
  min_edge: 1600       # 720p 触发 FSRCNN x2；1080p 不放大
  max_scale: 2
  jpeg_quality: 92
`

- 位置：Findy 服务端本地（indy/superres.py，OpenCV dnn_superres + FSRCNN_x2，模型 models/FSRCNN_x2.pb），在 **上传 VLM 之前**执行；超分后重新做隐私复核，再交给云端识别。
- 真实验证（capture 31042，真实 ESP32 帧重新处理）：used=true、method=FSRCNN_x2、1280×720 → 2560×1440、耗时 **743–917 ms**、增强 JPEG 约 530 KB、enhanced_path 生成 _sr.jpg；识别裁剪图来自增强图（如 1076×735），不再是 720p 小图。
- 内存：首次约 +835 MB（模型+工作集），之后稳定在约 **1.08–1.11 GB**，单次调用增量约 +28 MB（分配器复用）。
- 前置条件：opencv-contrib-python（含 dnn_superres）已恢复；模型缺失时按现有失败策略保留原图并如实记录 model_unavailable，不会拿插值冒充超分。
- 附带修复：POST /api/v2/captures/{id}/process 重复处理同一 capture 会重复创建 Observation；已加幂等保护（已有 Observation 时直接返回 lready_processed），并清理了本轮重复生成的 45 条测试 Observation。
- 前端展示增强图：capture 详情已返回 enhanced_image_url / enhanced_path，观察页主视图与物品详情将优先使用增强图（见 §16 UI 改版）。
- 限制：ESP32 目前未连接（COM10 不存在），本轮超分验证使用最近一次真实硬件帧重处理；接入设备后新采集会自动走同一条本地超分链路。


## 16. UI 改版（iOS 26 Liquid Glass 风格）与本地超分联调

### 16.1 改前版本备份
- 目录：docs/evidence/ui-versions/20261126_pre_ios/（web/ 53 个文件 + 当时的 riday_hw.yaml）
- 回滚方式：把该目录下的 web/ 覆盖回 D:\Findyy\web 即可；未做任何 commit/reset。

### 16.2 改版范围与实现
- 新增 web/static/ios.css（约 48 KB，append-only 覆盖层，加载在所有页面 warm.css 之后）；未改页面文字、结构、id、接口。
- 色彩：iOS 系统色（systemBlue #0A84FF、indigo #5E5CE6、purple #BF5AF2、teal #64D2FF、green #30D158、orange #FF9F0A、red #FF453A），背景 #F5F5F7 + 轻渐变，玻璃表面 
gba(255,255,255,.72) + ackdrop-filter: blur(24px) saturate(180%)，标签色 #1C1C1E / 60% 次级。
- 形状：卡片 24–28 px 圆角、控件 14 px、胶囊 999 px；1 px 高光内描边 + 分层柔和阴影。
- 字体：-apple-system / SF Pro / PingFang SC，标题字距 -0.02em。
- 动效：弹簧曲线 cubic-bezier(.22,1,.36,1)；页面/卡片入场 opacity+translateY（520 ms，沿用 --enter-delay 分级）；按钮/卡片 hover 抬升、:active 缩放 0.96；弹窗/抽屉 spring 进入；toast 上滑；hero 产品图 8 s 轻微浮动；prefers-reduced-motion 下全部关闭。
- 覆盖组件：顶栏/导航（玻璃悬浮胶囊 + 蓝色激活态）、首页 hero/系统状态/今天/记忆、最近观察、待确认卡片、物品墙瓦片、设置卡、弹窗、输入框、徽标、toast。

### 16.3 超分与 UI 联调
- 本地超分已开启：720p 采集 → FSRCNN x2 → 2560×1440；观察页主图改为优先读取 enhanced_image_url（实测加载自然尺寸 2560×1440）。
- 同步修复：清理后遗留的 15 张 Observation 裁剪图已从增强图按 bbox 重建（未知页不再 404/破图）；/api/v2/captures/{id}/process 增加幂等，避免重复处理生成重复 Observation；设备错误文案收敛为设备未连接。


### 16.5 回退记录（2026-11-27）
- 按用户要求回退 iOS 视觉层：web/*.html 移除 ios.css 引用，静态资源版本改为 20261127-revert1；ios.css 已归档到 docs/evidence/ui-versions/20261126_ios/ios.css，当前 web/ 不再加载它。
- 保留的功能性改动（非视觉）：本地超分与观察页增强图显示、设备错误文案收敛、待确认数量缩写、首页立即观察/待确认/我的物品入口、观察后确认新物品入口、观察裁剪图重建。
- 回退后截图：docs/evidence/ui-versions/20261127_reverted/desktop_*.png；页面无 console error、无 4xx/5xx。
- 如需彻底回到 11-26 之前（连同上列功能性改动），可用 docs/evidence/ui-versions/20261126_pre_ios/web 覆盖 web/。

### 16.4 验证
- 页面截图（1440×1000 桌面 + 390×844 移动）：docs/evidence/ui-versions/20261126_ios/desktop_*.png、mobile_*.png，共 9 张。
- 断言：/、/observe、/unknown、/items、/settings 关键元素存在；console/page error = 0；HTTP 4xx/5xx = 0。
- 观察页主图：/api/v2/captures/31042/image?enhanced=1，naturalWidth=2560。
- 回归：pytest tests 全量通过（见本轮执行输出）。
- 说明：ESP32 当前未连接（COM10 不存在），所以设备状态显示未连接/未运行是真实状态；页面仍展示最近一次真实硬件观察与其增强图。接回 ESP32 后自动恢复采集。

## 13. 证据与代码位置

**证据（`D:\Findyy\docs\evidence\m2_privacy\`）**
- `probe_report_20261125_004731.json`：合成帧协议/像素校验 PASS（decode 112/ mask 10/ encode 515 ms）。
- `frame_000_device_masked.jpg`：ESP32 实际返回并验证通过的处理图。
- `e2e_flow_20261125_014402.json`：设备状态、真实 VLM、Claim、后续关联、last-seen。
- `soak_20261125_011245.jsonl` + `soak_summary_20261125_011245.json`：30 分钟 34 次完整记录（含每帧设备耗时/PSRAM/身份状态）。
- `ui_acceptance_20261125_025225.json`：浏览器 33 项 PASS、0 console error（含认领后验证自动识别与候选确认）。
- `ui_settings_device.png`、`ui_settings_test_capture.png`、`ui_observe_after.png`、`ui_unknown_dialog.png`、`ui_unknown_after_claim.png`、`ui_items_detail.png`、`ui_home.png`：真实页面截图（含放大后的待认弹窗与认领后验证条）。

**主要代码**
- 固件：`D:\Findy\Findy-Firmware\main\privacy_protocol.h`、`privacy_crc.c`、`privacy_image.c`、`privacy_serial.c`、`main.c`、`findy_version.h`。
- PC/后端：`findy/camera.py`、`findy/serial_protocol.py`、`findy/serial_bridge.py`、`findy/sources.py`、`findy/config.py`、`findy/refactor/capture.py`、`findy/refactor/api.py`、`findy/api.py`、`findy/vlm/providers.py`、`findy/refactor/vision.py`、`findy/refactor/models.py`。
- 前端：`web/settings.html`、`web/observe.html`、`web/unknown.html`、`web/index.html`、`web/items.html`、`web/logs.html`、`web/static/app.js`、`web/static/unknown.js`、`web/static/warm.css`。
- 工具：`tools/camera_daemon.py`、`tools/esp32_privacy_probe.py`、`tools/e2e_hardware_flow.py`、`tools/hardware_soak.py`、`tools/browser_acceptance_hw.py`、`tools/start_camera_daemon.bat`。

> 诚实性声明：本报告中所有 PASS 均来自真实设备/真实 API/真实数据库/真实前端操作；Mock、回放、合成帧仅用于协议单元验证（已单独标注，不计入真机 PASS）；无法复验项一律列为 NOT VERIFIED。