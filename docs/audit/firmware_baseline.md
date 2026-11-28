# ESP32-S3-EYE 固件真实能力基线审计

- **审计时间**：2026-11-16（Asia/Shanghai）
- **审计对象**：`D:\Findy-Firmware`（独立固件仓库，分支 `main`，HEAD `8294b4d`）
- **关联系统**：主仓库 `D:\Findyy`（分支 `dev/esp32-mainline`，HEAD `da8f951`）中的 `findy/sources.py::Esp32Source` 与验收工作台
- **审计方式**：静态源码审计 + 本机真实抓拍图像/数据库/历史验收记录复核 + 只读脚本实测；**本轮未连接真实设备、未上电、未烧录、未打开串口**
- **判定口径**：
  - `PASS`：本轮可从源码、配置或本机离线数据直接复核的事实；
  - `FAIL`：已能证明存在的实现/契约缺陷；
  - `NOT VERIFIED`：需要真实设备上电、联网或烧录才能确认的行为；**本轮一律不判 PASS**，仓库中的历史验收记录只作为“历史证据”引用；
  - `DEMO_SIMULATED`：模拟/回放数据。本轮固件侧未发现模拟成分。

> 重要前提：本报告不把 `D:\Findy-Firmware\docs\M1_RESULTS.md` 中“2026-10-26 100/100 实机通过”当作本轮结论。该记录属于历史证据；本轮只能确认其 JSON 证据内部自洽，不能确认“当前设备仍可复现”。

---

## 0. 结论摘要

1. **固件范围与 README 一致**：只有 OV2640 JPEG 单帧抓拍、Wi-Fi STA、SNTP 时间同步、HTTP 网页/接口四件事；没有设备端推理、追踪、云台、SD 卡、数据库、云端上报、OTA、设备认证或 TLS。
2. **相机能力是真实且参数明确的**：JPEG、SVGA 800×600、quality=10、`fb_count=3`、帧缓冲在 PSRAM、`CAMERA_GRAB_LATEST`；抓拍路径带 60 ms 固定等待、互斥锁、一次重试和 JPEG SOI/EOI 校验（`main/camera_app.c:52-54, 133-139, 238-288`）。
3. **历史实测抓拍很快**：100 次连续抓拍设备端 `latency_ms` 为 60/60.7/62 ms（min/avg/max），客户端完整请求-下载中位数 437 ms；但其中固定包含 60 ms 的 `vTaskDelay`，推算真实取帧约 0–2 ms。
4. **真实抓拍图像质量存在明显波动**：本机 12 张真实 JPEG（其中 11 张属于 04:25–06:00 UTC 验收窗口）中，3 张 Laplacian 方差仅 43 左右（模糊），2 张过曝像素（Y≥250）占 5.67%–7.45%；数据库里这 3 张模糊图恰好都是 0 检测。图像全部无 EXIF（无拍摄时间/方向元数据）。
5. **发现 1 个确定性契约 FAIL**：固件 `/api/status` 用 `"captures"` 返回拍摄统计，主仓库 `summarize_device_status()` 读的是 `"stats"`，导致真实运行导出数据中的 `capture_stats` 为 `{total: null, ok: null, fail: null}`（证据：`data/acceptance_workbench/real_20261029_122456/local_only/findy-acceptance-run-3.json:50-53`）。主仓库测试之所以没发现，是因为测试桩也用了 `"stats"`（`tests/test_acceptance.py:162`）。
6. **安全与运维边界明确**：HTTP 80 明文、无鉴权/无 TLS/无设备身份；无 OTA（分区表只有 factory）；无配置持久化/无 AP 配网；Wi-Fi 断线立即重连但**无退避/无上限**；相机异常无自动恢复路径；设备重启后 `seq` 归零且固件不提供 boot_id（主仓库 `findy/db.py:182-210` 已做兜底）。
7. **仓库敏感信息卫生合格**：26 个跟踪文件通过 `tools/check_no_secrets.py`；`sdkconfig`、`build/`、`managed_components/` 均被 `.gitignore`；git 历史扫描仅见占位符。但本机 `sdkconfig` 确实含明文真实 SSID/密码（未打印），且会被编进二进制，属于部署前必须处理的风险。
8. **证据口径提醒**：任务背景称“固件仓库 5 个提交 / 11 张真实抓拍”，实测为 **10 个提交**、**12 张 JPEG**（10 条入库 + 2 条未入库）；详见 §1、§3.1。

---

## 1. 审计对象、版本与证据清单

| 项目 | 实测值 | 证据/命令 |
|---|---|---|
| 固件仓库分支 | `main` | `git -C D:\Findy-Firmware status -b` |
| 固件 HEAD | `8294b4d docs: refresh M1 acceptance evidence from final HEAD build` | `git -C D:\Findy-Firmware log --oneline -1` |
| 提交数 | **10**（不是背景中的 5） | `git -C D:\Findy-Firmware rev-list --count HEAD` |
| remote | 无输出（无远端） | `git -C D:\Findy-Firmware remote -v` |
| 工作区 | 干净（无 tracked/untracked 变更） | `git status --porcelain=v1 -b` |
| 源码与历史构建一致性 | `ed91aaa..HEAD` 对 `main/`、`partitions.csv`、`sdkconfig.defaults`、`CMakeLists.txt` 无 diff；HEAD 只改了 `docs/` | `git diff --stat ed91aaa..HEAD -- main/ partitions.csv sdkconfig.defaults CMakeLists.txt` |
| 构建产物 | `build/findy-m1-camera.bin` 960,032 B（0xea620），mtime 2026-10-26 10:55:12 | `Get-Item D:\Findy-Firmware\build\findy-m1-camera.bin` |
| 构建环境 | ESP-IDF 5.4.3、target esp32s3、esp32-camera 2.1.8、esp_jpeg 1.3.2 | `dependencies.lock`（本地、被 gitignore）、M1_RESULTS |
| 主仓库分支 | `dev/esp32-mainline`，HEAD `da8f951` | `git -C D:\Findyy status -b` |
| 主仓库 C/H 源码 | **0 个跟踪的 `.c/.h/.cpp`**（证实固件不在主仓库） | `git -C D:\Findyy ls-files '*.c' '*.h' '*.cpp'` |
| 真实图像目录 | `D:\Findyy\data\acceptance_workbench\real_20261029_122456\images\2026\10\29\` | 12 个 `.jpg` |
| 真实裁剪图目录 | 同目录 `crops\` | 17 个 `.jpg` |
| 真实数据库 | 同目录 `findy.sqlite`（**只读打开**） | `mode=ro` URI |
| 图像质量脚本 | `D:\Findyy\.tmp\audit\image_quality.py`（临时、gitignore 下，可复用） | 见 §8 |

固件仓库关键文件与行号（后文引用）：

- `main/camera_app.c`、`main/camera_app.h`
- `main/capture_service.c`、`main/capture_service.h`
- `main/web_server.c`、`main/web_server.h`
- `main/wifi_app.c`、`main/wifi_app.h`
- `main/time_sync.c`、`main/time_sync.h`
- `main/main.c`、`main/findy_version.h`、`main/Kconfig.projbuild`
- `partitions.csv`、`sdkconfig.defaults`、`CMakeLists.txt`、`main/CMakeLists.txt`、`main/idf_component.yml`
- `tools/check_no_secrets.py`、`tools/verify_100_captures.py`、`tools/apply_local_wifi_config.py`
- `docs/M1_RESULTS.md`、`docs/capture_100_results_20261026_105542.json`

---

## 2. 固件逐项审计

### 2.1 启动模型与“开机自启”的真实语义

| 检查 | 结论 | 证据 |
|---|---|---|
| 启动入口 | `app_main()` 由 ESP-IDF 启动流程在二级 bootloader 之后调用 | `main/main.c:60-90` |
| “自启”含义 | 不是 Linux/systemd 意义上的“开机服务”，而是**烧录到 factory 分区的应用被 bootloader 默认加载并执行 `app_main`**；上电/复位即自动运行，无开关、无手动启动步骤 | `partitions.csv:3-5`（只有 `factory, app`），`CMakeLists.txt` |
| 启动顺序 | NVS → PSRAM 检查 → 相机初始化（失败不阻断启动）→ capture service → Wi-Fi STA → HTTP server → 1 s 轮询的后台任务 | `main/main.c:60-90` |
| 相机失败时的启动 | **继续启动**，网页可达并报告 `camera.ready=false`；抓拍接口会返回 503 | `main/main.c:73-77`，`main/web_server.c:220-226` |
| Wi-Fi 失败时的启动 | 仍启动 HTTP server，但没有 IP，局域网不可达；**无 AP 配网/无回退热点** | `main/wifi_app.c:66-122` |
| 是否有 OTA 启动选择 | 无。分区表没有 `otadata` / `ota_0` / `ota_1`，只可能启动 factory | `partitions.csv:3-5` |
| 运行期自动任务 | 只有 `findy_app` 每 1 s 检查 Wi-Fi，首次连接后启动 SNTP；不自动抓拍 | `main/main.c:25-47` |

**判定：PASS（静态/配置）。** 上电后是否真的自动运行、以及各失败路径的真实表现，本轮 **NOT VERIFIED**。

### 2.2 相机：参数、耗时、内存、失败处理

#### 2.2.1 实际使用的相机参数（源码常量，不是 README 推断）

| 参数 | 值 | 证据 |
|---|---|---|
| 传感器 | OV2640（PID 0x26；代码支持识别 OV2640/OV7670/OV5640/OV7725） | `main/camera_app.c:61-79`；历史串口 `PID=0x26 VER=0x42` |
| 像素格式 | `PIXFORMAT_JPEG`（**不是 RGB565**） | `main/camera_app.c:133` |
| 分辨率 | `FRAMESIZE_SVGA` = 800×600 | `main/camera_app.c:52, 134` |
| JPEG quality | `10`（0–63，越小质量越高） | `main/camera_app.c:53, 135` |
| 帧缓冲数量 | `fb_count = 3` | `main/camera_app.c:54, 136` |
| 帧缓冲位置 | PSRAM（`CAMERA_FB_IN_PSRAM`） | `main/camera_app.c:137` |
| 取帧模式 | `CAMERA_GRAB_LATEST`（只取最新帧） | `main/camera_app.c:138` |
| XCLK | 20 MHz | `main/camera_app.c:51` |
| 引脚 | PWDN42/RESET48/XCLK15/PCLK13/VSYNC6/HREF7/SDA4/SCL5/D0–D7=11,9,8,10,12,18,17,16 | `main/camera_app.c:34-49` |
| 传感器调参 | 白平衡开、AEC 开、AEC2 开、AEC value 300、AGC 开、gainceiling=0、WPC/LENC/raw gamma 开、无镜像/翻转、无 colorbar | `main/camera_app.c:167-187` |
| 自动对焦 | 无（OV2640 定焦；代码未使用 AF API） | 无 AF 调用 |
| 缩放/裁剪 | `set_dcw(0)` 关闭 downscale；固件不做裁剪/缩放 | `main/camera_app.c:186` |

> `CONFIG_CAMERA_JPEG_MODE_FRAME_SIZE_AUTO=y`（`sdkconfig.defaults:41`）会让 esp32-camera 按 `width*height/5` 计算每帧 JPEG 接收缓冲：800×600/5 = **96,000 B/帧**（`managed_components/espressif__esp32-camera/driver/cam_hal.c:586-596`）。3 帧共约 **288,000 B PSRAM**。这与历史运行“启动后 free PSRAM 8,096,536 B（总 8,388,608 B，已用约 292 KB）”量级一致（`docs/M1_RESULTS.md:26-27, 67-70`）。

#### 2.2.2 抓拍流程与耗时

`camera_app_capture()`（`main/camera_app.c:225-296`）的实际步骤：

1. 取相机互斥锁，超时 **5 s** → 失败返回 `ESP_ERR_TIMEOUT`（`camera_app.c:238-241`）。
2. **固定等待 60 ms**（注释：settle time）→ `camera_app.c:247`。
3. `esp_camera_fb_get()`；失败则等 100 ms 再试一次；仍失败返回 `ESP_FAIL`（`camera_app.c:249-259`）。
4. 校验 `format == JPEG` 且 `len > 0`（`camera_app.c:262-266`）。
5. 把 JPEG 复制到 PSRAM（失败则回退内部 RAM）→ 调用方接管（`camera_app.c:269-282`）。
6. 记录 `latency_us = t_end - t_start`，释放帧缓冲与互斥锁（`camera_app.c:285-288`）。

因此历史实测 60–62 ms 中，**固定包含 60 ms 等待**；由测量分布推算真实 `fb_get` 约 0–2 ms（相机自由跑 + GRAB_LATEST 已有帧）。若去掉该等待，设备端抓拍时间可降到毫秒级；但历史数据没有做过对照实验，**“0–2 ms”是代码+测量推断，不是独立实测**。

| 指标 | 实测/推算值 | 证据与口径 |
|---|---|---|
| 设备端 `latency_ms`（100 次） | min **60** / avg **60.7** / max **62** ms | `docs/capture_100_results_20261026_105542.json`，本轮重新统计一致 |
| 其中固定等待 | 60 ms | `main/camera_app.c:247` |
| 客户端完整请求耗时（POST+下载） | min **172** / median **437** / avg **442.5** / max **1,563** ms | 同 JSON `client_ms` 字段，本轮重新统计 |
| 100 次总耗时 | 44.2 s（约 **2.26 次/s** 串行） | 同 JSON；与 M1_RESULTS 的 45 s 吻合 |
| 真实场景单张大小 | **20,269–53,287 B**（中位 44,220 B） | 本机 12 张真实 JPEG |
| 历史 100 次单张大小 | **24,310–29,600 B**（avg 26,882.4） | 历史 JSON；场景更简单，不能代表复杂场景带宽 |

> 真实场景 JPEG 比历史 100 次大约 1.5–2 倍，直接含义：按 2.26 次/s 连续抓拍时，上行/下载带宽约 **45–120 KB/s**；如果未来改成连续采集，需按 50–60 KB/帧估带宽，而不是按 26 KB/帧。

#### 2.2.3 内存占用

- 设备上报（历史 100 次后）：`free_internal=210,140 B`、`min_free_internal=190,412 B`、`free_psram=8,070,080 B`（`docs/M1_RESULTS.md:67-70`）。
- 启动时 free PSRAM 8,096,536 B（`docs/M1_RESULTS.md:26-27`）；100 次后差值 26,456 B，与常驻“最近一帧 JPEG”（seq=100 为 26,433 B）一致，未观察到持续下降。
- 推导占用：3 个 96 KB JPEG 帧缓冲 ≈ 288 KB PSRAM；最近一帧复制件 20–53 KB；`capture_service` 的最近 100 条记录环形数组常驻内部 RAM（`main/capture_service.h:21`，`main/capture_service.c:22-30`）。
- 风险：抓拍瞬时峰值 = 驱动帧缓冲 + 复制件（最多约 96 KB + 53 KB）；若未来把分辨率升到 UXGA，单帧接收缓冲变为 1600×1200/5 = 384,000 B，3 帧约 1.15 MB，仍在 8 MB PSRAM 内，但复制峰值会翻数倍。

**判定：参数和代码路径 PASS（静态）；当前设备内存水位 NOT VERIFIED。**

#### 2.2.4 失败处理

| 失败场景 | 固件行为 | 证据 |
|---|---|---|
| 相机初始化失败 | 记录日志，**继续启动**；`camera.ready=false`；抓拍返回 503 | `main/main.c:73-77`，`main/web_server.c:220-226` |
| 抓拍拿不到帧 | 等 100 ms 重试 1 次；再失败 → `ESP_FAIL` → 记录统计，最新图不更新 | `main/camera_app.c:249-259`，`main/capture_service.c:98-114` |
| 帧不是 JPEG / 空帧 | `ESP_FAIL`，记录 `camera_capture_failed` | `main/camera_app.c:262-266`，`main/capture_service.c:79-91` |
| JPEG 头尾不合法（无 SOI/EOI） | 单帧判失败 `invalid_jpeg`，不把坏图当最新图 | `main/camera_app.c:208-216`，`main/capture_service.c:71-72` |
| 并发抓拍 | 相机互斥锁 5 s；超时返回 `capture_busy`（HTTP 500） | `main/camera_app.c:238-241`，`main/capture_service.c:83-84` |
| 复制内存不足 | 先 PSRAM 再内部 RAM；都失败返回 `ESP_ERR_NO_MEM`，错误 `no_memory` | `main/camera_app.c:269-275` |
| 失败后自动重初始化相机 | **没有**。相机驱动异常后需要重启设备；无健康检查/无 `esp_camera_deinit/init` 重试 | 源码无相关调用 |
| 抓拍失败后 photo seq 语义 | `seq` 仍递增，但 `s_state.photo` 不更新，`/api/photo?seq=新seq` 会返回 404 `photo_expired`，可防止拿旧图冒充新图 | `main/capture_service.c:98-114`，`main/web_server.c:244-263` |

**判定：PASS（静态）。** 实际硬件故障注入/恢复 **NOT VERIFIED**。

### 2.3 HTTP 接口清单与语义

服务器：端口 **80**，`stack_size=8192`，`lru_purge_enable=true`，最多 8 个 URI handler，**未显式设置超时/认证/TLS/CORS**（`main/web_server.c:341-377`）。

| 接口 | 方法 | 成功响应 | 错误响应 | 语义与风险 |
|---|---|---|---|---|
| `/` | GET | 200 `text/html; charset=utf-8`，内嵌 `index.html` 13,703 B，`Cache-Control: no-store` | — | 单页状态/手动拍照界面（`main/www/index.html`） |
| `/api/status` | GET | 200 JSON：`device/firmware/build/uptime_ms/wifi/time/camera/captures/memory` | 无显式错误分支 | 静态 2,560 B 缓冲区；当前字段量级安全，但无长度上限保护（`appendf` 截断后可能输出非法 JSON） |
| `/api/capture` | POST | 200 JSON：`capture`（单次记录）+ `stats`（累计） | 503 摄像头未就绪；500 其他抓拍失败 | **同步**执行一次真实抓拍；不读请求体；无鉴权、无限流 |
| `/api/photo?seq=N` | GET | 200 `image/jpeg` + `X-Capture-Seq: <seq>` + no-store | 404 `no_photo`（还没拍过）；404 `photo_expired` + `available_seq`（seq 不匹配） | `seq` 仅在 `>0` 时校验；**缺省/0/负数直接返回最新图**（宽松语义）；发送期间持有全局照片锁，慢客户端会阻塞后续抓拍/状态查询 |
| `/api/captures?limit=N` | GET | 200 JSON：`count` + `records`（最新在前） | 500 内存不足 | `limit` 夹在 1..100；最多 100 条 RAM 记录 |
| 任意未注册路径 | — | — | 404 `{"error":"not_found"}` | 自定义 404 handler |

补充事实：

- **seq 校验**：`want_seq > 0 && want_seq != view.seq` → 404，并返回 `available_seq`；成功响应带 `X-Capture-Seq`（`main/web_server.c:252-270`）。
- **超时/重试**：固件应用层**没有** HTTP 超时/重试配置；抓拍互斥锁 5 s、`fb_get` 重试 1 次是仅有的重试；HTTP server 收发超时使用 ESP-IDF 默认值（代码未覆盖）。
- **错误码**：失败时 HTTP 500/503 + JSON `error` 字符串；照片 seq 不匹配 404；不存在 401/403/409/429。
- **无认证、无 TLS、无 CORS**：同一局域网内任何主机可拍照、读图、读状态；`POST /api/capture` 可以被任意网页跨站触发（简单请求，不需要预检）。
- **返回实现细节**：`photo_handler` 发送 404 JSON 后返回 `ESP_FAIL`，客户端已收到响应，但 httpd 可能记录一次 handler 失败日志（`main/web_server.c:248-263`）。

**判定：接口语义 PASS（静态代码）；真实 HTTP 响应/超时/并发行为 NOT VERIFIED。**

### 2.4 Wi-Fi 连接与断线重连

| 检查 | 实现 | 证据 |
|---|---|---|
| 模式 | 仅 STA（无 AP/APSTA） | `main/wifi_app.c:112-114` |
| 认证门槛 | `WIFI_AUTH_WPA2_PSK`（最低 WPA2-PSK，不支持开放/WEP） | `main/wifi_app.c:100-104` |
| 凭据来源 | 编译期 `CONFIG_ESP_WIFI_SSID/PASSWORD`，真实值只放本地 `sdkconfig` | `main/Kconfig.projbuild:1-22`，`main/wifi_app.c:105-110` |
| 占位符检测 | SSID=`YOUR_WIFI_SSID` 或密码=`YOUR_WIFI_PASSWORD` 或空 SSID → `configured=false`，不发起关联 | `main/wifi_app.c:27-32, 68-74` |
| 连接流程 | `STA_START` 后 `esp_wifi_connect()`；`GOT_IP` 后记录 IP/connected | `main/wifi_app.c:34-59` |
| 断线处理 | 每次 `STA_DISCONNECTED`：`disconnect_count++`、记录 reason、置 IP=0.0.0.0、**立即 `esp_wifi_connect()`** | `main/wifi_app.c:42-51` |
| 退避/上限 | **无**指数退避、无最大重试次数、无延迟；密码错误/无 AP 时会形成快速重连循环 | 源码无 backoff/计数上限 |
| IP 丢失事件 | 只处理 `GOT_IP`，未处理 `IP_EVENT_STA_LOST_IP` | `main/wifi_app.c:52-58` |
| 状态暴露 | `configured/connected/ip/rssi_valid/rssi/mac/disconnect_count/last_disconnect_reason` | `main/wifi_app.c:134-148`，`main/web_server.c:139-145` |
| mDNS/主机名 | 无 mDNS 服务；仅 `CONFIG_LWIP_LOCAL_HOSTNAME="findy-m1"`（页面按 IP 访问） | `sdkconfig.defaults:30` |
| 静态 IP | 无，DHCP | 源码无 static IP 配置 |

**判定：代码存在断线重连且状态可见 PASS（静态）；真实路由器重启/断线恢复/重连风暴 NOT VERIFIED，且无退避是明确风险。**

### 2.5 SNTP 时间同步与“未同步”标记

| 检查 | 实现 | 证据 |
|---|---|---|
| 启动时机 | 后台任务检测到 Wi-Fi 已连接后启动一次 SNTP（`sntp_started` 只置一次） | `main/main.c:31-46` |
| 服务器 | `ntp.aliyun.com` + `pool.ntp.org`（两个） | `sdkconfig.defaults:50-51`，`main/time_sync.c:106-107` |
| 时区 | POSIX `CST-8`（UTC+8），仅用于展示 | `sdkconfig.defaults:52`，`main/time_sync.c:100-101` |
| 合理性校验 | epoch 必须在 2025-01-01 至 2100-01-01 之间，否则拒绝该次 NTP 回复 | `main/time_sync.c:29-33, 35-40` |
| 首次等待 | 20 s 等待任务；超时且尚未同步则 `wait_timed_out=true` | `main/time_sync.c:62-81` |
| 未同步标记 | `time.synced=false`、`epoch_s/local/utc=null`、`note` 文案；每条抓拍 `time_synced=false` 且 `epoch_s=null`、`local_time=null`，只保留 `uptime_ms` | `main/web_server.c:147-169`，`main/capture_service.c:73-78` |
| 重试/再同步 | 应用层**没有**显式重同步周期；依赖 ESP-IDF SNTP：本机 `sdkconfig` 实测 `CONFIG_LWIP_SNTP_UPDATE_DELAY=3600000`（1 h）、`CONFIG_LWIP_SNTP_STARTUP_DELAY=y` / `MAXIMUM_STARTUP_DELAY=5000` | 本机 `sdkconfig`（未入库） |
| 时钟被再次破坏时 | `time_sync_is_synced()` 只看 `s_synced`；`time_sync_get_status()` 会再次校验 `wall_clock_sane` 并可能返回 `synced=false`。抓拍记录先用前者，可能得到 `time_synced=true` 而 `epoch_s=0` 的不一致组合（需系统时钟被外部改坏才触发，概率低） | `main/time_sync.c:126-179`，`main/capture_service.c:73-77` |
| NTP 认证 | 无（SNTP 本身无认证，可被中间人/DNS 投毒影响） | 协议事实 |

**判定：未同步“明确标记、不伪造”的语义 PASS（静态代码）；真实同步/断网/时区显示 NOT VERIFIED。** 历史 M1_RESULTS §5 曾验证“不可达 NTP → null 标记”，但本轮不连接设备，不据此判 PASS。

### 2.6 “是否真的没有”清单（AI/追踪/云台/云/SD/DB/OTA/身份认证/TLS）

| 能力 | 结论 | 证据 |
|---|---|---|
| 设备端物体识别/推理 | **没有** | 源码无模型/推理调用；`main/idf_component.yml` 只有 `espressif/esp32-camera`；无 TensorFlow/ESP-DL 依赖 |
| 手部/目标追踪 | **没有** | 无跟踪状态机、无坐标/轨迹代码 |
| 云台/舵机 | **没有** | 无 PWM 输出/舵机代码；LEDC 仅被相机驱动用作 XCLK（`main/camera_app.c:131-132`） |
| 云端上传 | **没有** | 无 HTTP client / MQTT / WebSocket；固件只做 HTTP **server** |
| SD 卡/文件归档 | **没有** | 分区表无 FAT/SPIFFS 数据分区；`main/CMakeLists.txt` 未依赖 `fatfs`/`sdmmc` |
| 数据库 | **没有** | 只有 RAM 内 100 条环形记录 + 最新 JPEG；重启即失 |
| OTA | **没有** | 分区表只有 `factory`，无 `otadata/ota_0/ota_1`；无 OTA 代码/配置 |
| 设备身份认证 | **没有** | 无 token/证书/签名；HTTP 无鉴权；状态里只有 MAC 和固定设备名 `findy-m1` |
| TLS | **没有实际使用** | 应用无 `esp_tls`/HTTPS 调用；HTTP 80 明文。`CONFIG_ESP_TLS_USING_MBEDTLS=y` 只是 IDF 默认库配置，不代表应用启用了 TLS |
| 摄像头 RTSP/视频流/连续采集 | **没有** | 只有按请求的单帧抓拍；无 `/stream`、无定时采集任务 |
| 图像 EXIF/拍摄元数据 | **没有** | 12 张真实 JPEG 全部无 EXIF（见 §3） |

**判定：PASS（静态 + 依赖/分区表证据）。**

### 2.7 仓库敏感信息与卫生

| 检查 | 结果 | 证据 |
|---|---|---|
| `.gitignore` 覆盖 | `build/`、`managed_components/`、`dependencies.lock`、`sdkconfig`、`sdkconfig.old`、`*.bin/elf/map`、`*.csv`、`*.log` 等 | `.gitignore:1-28` |
| 跟踪文件密钥扫描 | **PASS**：26 个 tracked 文件，无真实 Wi-Fi 凭据、无 build 产物 | `D:\Findyy\.venv314\Scripts\python.exe tools/check_no_secrets.py` |
| git 历史扫描 | 仅出现 `YOUR_WIFI_SSID`/`YOUR_WIFI_PASSWORD` 占位符 | `git log -p --all -- sdkconfig sdkconfig.defaults ...` 过滤后统计 |
| 本地 `sdkconfig` | **存在真实明文 SSID/密码**（本轮只检查“非占位符/长度”，未打印值）；文件被 gitignore/未跟踪 | 本机 `D:\Findy-Firmware\sdkconfig` |
| 编译产物中的凭据 | 真实凭据会以字符串形式进入 `build/findy-m1-camera.bin`；`build/` 被忽略但磁盘上存在 | 构建机制事实；`build/findy-m1-camera.bin` 存在 |
| 设备地址泄漏 | 固件仓库文档/JSON 使用 `<device-ip>` 脱敏；未发现内网 IP | `docs/capture_100_results...json`、`README.md`、`M1_RESULTS.md` |
| 本地工作台地址 | 验收数据库/日志里存在真实内网地址（本机数据，非固件仓库提交） | `findy.sqlite` 的 `acceptance_runs.source_ref`、`server*.err.log` |
| 凭据工具 | `apply_local_wifi_config.py` 只读源 sdkconfig、不回显密码、写前检查 `.gitignore`；`check_no_secrets.py` 只输出规则名 | `tools/apply_local_wifi_config.py:84-121`，`tools/check_no_secrets.py:30-57` |

**判定：PASS（仓库卫生）。** 风险：明文凭据进二进制、无安全配网/无 NVS 加密；任何人拿到设备或构建目录即可提取 Wi-Fi 密码。

### 2.8 构建与烧录历史证据（非本轮复验）

- `dependencies.lock`：ESP-IDF **5.4.3**、`esp32-camera **2.1.8**`、`esp_jpeg **1.3.2**`、target `esp32s3`。
- `build/findy-m1-camera.bin` = **960,032 B (0xea620)**；构建日志有 `findy-m1-camera.bin binary size 0xea620 ... 0x2159e0 bytes (69%) free`。
- 烧录日志有 `Hash of data verified.`（`build/log/idf_py_stdout_output_178164`）。
- `docs/M1_RESULTS.md` 记录：PSRAM 8,388,608 B、OV2640 PID 0x26/VER 0x42、Wi-Fi 获得 IP、启动后约 6.1 s 完成 NTP、HTTP server 80、100/100 抓拍。
- **本轮未重新构建、未烧录、未连接设备**；上述只能说明“历史证据存在且自洽”，不能说明当前机器/当前 HEAD 可复现。

---

## 3. 真实抓拍图像质量实测

### 3.1 数据口径：为什么是 12 张、不是 11 张

本机 `data/acceptance_workbench/real_20261029_122456/images/2026/10/29/` 下实际有 **12 个 JPEG**：

- **11 张**落在 04:25:41–06:00:34 UTC 的主验收窗口内（对应背景中的“11 张”）；
- **第 12 张** `20261029T172030Z_93f8fe2f.jpg` 拍摄于 17:20:30 UTC，晚约 11 小时；数据库中它的 `device_seq_raw=1`，而同表内其他记录 `device_seq_raw` 为 1–9，说明**设备中途重启、seq 归零**；主仓库 `findy/db.py:182-210` 把它重新分配为 `device_seq=10` 并保留 raw=1。
- 数据库 `captures` 共 **10 行**；12 个文件中有 **10 个**能按 `sha256` 对上（见 §3.3 的 DB 列）。未入库的 2 个文件是 `20261029T052427Z_ca934bd4.jpg`、`20261029T052442Z_40427e9e.jpg`，拍摄于 05:23–05:24 同一场景连续抓拍之间；数据库中无对应行（可能被上游去重/未入库，原因需主仓库侧确认，本报告不臆测）。
- 17 张 `crops/` 裁剪图与数据库 17 条 `detections` 对应：10 条入库抓拍中 7 条有检测，共 17 个检测。

因此：**图像质量主表按 12 张给出，统计同时给“11 张主窗口”和“12 张全量”两组**，避免把第 12 张混入验收窗口的统计。

### 3.2 方法与阈值（可复现）

脚本：`D:\Findyy\.tmp\audit\image_quality.py`（只读；不修改图片/数据库；临时目录已 gitignore，可复用）。

```powershell
cd D:\Findyy
& .\.venv314\Scripts\python.exe .\.tmp\audit\image_quality.py --json-out - --crop-out -
```

指标定义：

- **亮度均值**：RGB→L（ITU-R 601 luma）后全图平均；
- **过曝比例**：`Y >= 250` 的像素百分比；**欠曝比例**：`Y <= 5` 的像素百分比；
- **清晰度**：4 邻域离散 Laplacian 的方差（`laplacian_var`，越大越清晰；未做 resize，全部原图 800×600）；
- **饱和度**：HSV 的 S 通道均值（0–255）；
- **EXIF**：Pillow `getexif()` 读取 IFD0 + Exif IFD 常用标签。

审计阈值（本轮定义，报告中明确标注，不与“检测准确率”混同）：

| 规则 | 阈值 | 依据 |
|---|---|---|
| 低清晰度 | Laplacian 方差 < **100** | 本批 3 张仅 43 左右，其余最低 339，存在明显断层 |
| 过曝 | `Y>=250` 像素 > **5%** | 本批 2 张为 5.67%/7.45%，其余 ≤4.18% |
| 欠曝 | `Y<=5` 像素 > **5%** | 本批最大 2.868%，无触发 |
| 亮度异常 | 均值 <40 或 >220 | 本批 59.3–112.4，无触发 |
| 低饱和 | 均值 <15（0–255） | 本批 31–63，无触发 |
| 低分辨率 | 宽<640 或 高<480 | 全部 800×600，无触发 |

> 该“可用性”是**质量风险标记**，不是检测器真值：例如过曝的 `052320` 仍被 OWLv2 检出 1 个目标。它用于指出“送进视觉模型前值得关注/重拍/预处理”的帧。

### 3.3 逐张结果（12 张）

分辨率全部 **800×600**，纵横比 **4:3 = 1.3333**，全部通过 JPEG SOI/EOI，全部 **无 EXIF**。

| # | 文件（UTC 时间_短哈希） | 字节 | 亮度均值 | 过曝% | 欠曝% | Laplacian 方差 | 饱和度 | 判定 | 入库 capture |
|---|---|---|---|---|---|---|---|---:|---|
| 1 | 20261029T042541Z_e5a16551 | 42,980 | 112.37 | 1.820 | 0.270 | 339.91 | 55.35 | OK | #1 |
| 2 | 20261029T050838Z_52d46b68 | 43,844 | 110.14 | 2.979 | 0.261 | 356.75 | 56.95 | OK | #2 |
| 3 | 20261029T052320Z_c5796f32 | 47,957 | 77.25 | **7.449** | 0.333 | 554.60 | 51.19 | **过曝** | #3 |
| 4 | 20261029T052427Z_ca934bd4 | 51,435 | 76.07 | 1.831 | 0.416 | 814.88 | 41.78 | OK | 无 |
| 5 | 20261029T052442Z_40427e9e | 53,287 | 86.98 | **5.670** | 0.440 | 907.09 | 42.59 | **过曝** | 无 |
| 6 | 20261029T054721Z_e71d9acc | 20,330 | 59.38 | 0.086 | 0.007 | **43.91** | 31.23 | **低清晰度** | #4 |
| 7 | 20261029T054735Z_3a54f51b | 20,280 | 59.34 | 0.089 | 0.005 | **43.40** | 31.48 | **低清晰度** | #5 |
| 8 | 20261029T054746Z_d50f2c32 | 20,269 | 59.47 | 0.090 | 0.008 | **43.18** | 31.61 | **低清晰度** | #6 |
| 9 | 20261029T055352Z_9018d44b | 51,251 | 73.88 | 1.779 | 0.612 | 867.78 | 58.76 | OK | #7 |
| 10 | 20261029T055954Z_39c1ba5c | 41,123 | 110.88 | 0.578 | 0.304 | 523.28 | 52.70 | OK | #8 |
| 11 | 20261029T060034Z_2b023c7f | 47,199 | 108.07 | 1.445 | 0.242 | 517.38 | 55.96 | OK | #9 |
| 12 | 20261029T172030Z_93f8fe2f | 44,597 | 104.10 | 4.180 | 2.868 | 361.16 | 63.42 | OK | #10（重启后 raw seq=1） |

全量 12 张：**可用 7 张**，低清晰度 3 张、过曝 2 张。
主窗口 11 张：**可用 6 张**，低清晰度 3 张、过曝 2 张。

### 3.4 统计分布

| 指标 | 11 张主窗口 min / median / max / mean | 12 张全量 min / median / max / mean |
|---|---|---|
| 字节 | 20,269 / 43,844 / 53,287 / 39,995.9 | 20,269 / 44,220.5 / 53,287 / 40,379.3 |
| 亮度均值 | 59.34 / 77.25 / 112.37 / 84.89 | 59.34 / 82.12 / 112.37 / 86.49 |
| 过曝% | 0.086 / 1.779 / 7.449 / 2.165 | 0.086 / 1.800 / 7.449 / 2.333 |
| 欠曝% | 0.005 / 0.270 / 0.612 / 0.263 | 0.005 / 0.287 / 2.868 / 0.480 |
| Laplacian 方差 | 43.18 / 517.38 / 907.09 / 455.65 | 43.18 / 439.27 / 907.09 / 447.78 |
| 饱和度（0–255） | 31.23 / 51.19 / 58.76 / 46.33 | 31.23 / 51.95 / 63.42 / 47.75 |

裁剪图（17 张，主仓库生成，不是固件输出）：

| 指标 | min | median | max |
|---|---:|---:|---:|
| 宽×高 | 107×157 | 317×254 | 800×573 |
| 字节 | 5,806 | 19,560 | 69,317 |
| Laplacian 方差 | 231.19 | 679.35 | 1,222.72 |
| 亮度均值 | 55.63 | 119.58 | 192.07 |

### 3.5 与检测结果的相关性（主仓库 DB，真实运行）

- 数据库共 `captures=10`、`detections=17`、`tracks=12`。
- **3 张低清晰度图（DB capture #4/#5/#6，即图像表第 6–8 行的 054721/054735/054746）在 DB 中全部 `detections_count=0`**；其余 7 条入库抓拍均有 1–3 个检测（含 1 张过曝图，DB capture #3，检出 1 个，置信度 0.8626）。
- 检测/处理耗时（主仓库 OWLv2 CPU 侧，不是固件）：`detect_ms` **6,695–14,791 ms**（中位约 10,398 ms），`process_ms` **6,708–15,372 ms**。这说明视觉管线瓶颈在服务端 CPU，不在 ESP32 抓拍（设备端 60 ms 量级）。
- 验收运行历史：run 1 PASS（2 帧）、run 2 NOT_VERIFIED（3 帧全部 0 检测，`detections_count=0`）、run 3 PASS（2 帧）；run 2 的 3 帧正是 DB capture #4–#6 的低清晰度图，页面/验收逻辑把它标成“未验证”而不是“失败/通过”，处理是诚实的。
- 17 张 crops 全部来自主仓库裁剪，固件无裁剪/缩放/ROI 能力。

### 3.6 图像质量结论

1. **分辨率与格式达标**：12/12 为 800×600、4:3、真实 JPEG（SOI/EOI 正确），符合固件配置。
2. **画质不稳定**：同一设备同一参数下，清晰度方差从 43 到 907（约 21 倍差）；3 张低清晰度图在 DB 中 0 检测，是最直接的“抓拍质量影响可用性”证据。
3. **曝光有风险**：2 张过曝（Y≥250 占 5.67%/7.45%），其中一张仍检出 1 个目标；说明过曝不等于必然漏检，但会降低小物体/纹理可用性。
4. **无 EXIF**：所有 JPEG 没有拍摄时间、方向、机型等元数据；时间可信度完全依赖固件返回的 `epoch_s/time_synced` 与主仓库落库逻辑，拿单张图片文件无法自证时间/来源。这对“证据链”是结构性弱点，阶段 2/3 应补（至少落库时记录 sha256 + 设备序列 + boot_id）。
5. **图像尺寸波动**：20–53 KB 的差异主要来自场景复杂度/纹理，不是分辨率变化；带宽和存储估算要按 50–60 KB/帧留余量。

---

## 4. ESP32-S3-EYE 硬件/固件“能做到 / 不能做到”

### 4.1 当前能做到（有代码/实测证据）

| 能力 | 证据强度 |
|---|---|
| 上电自动启动并初始化 OV2640，输出真实 JPEG（800×600，q=10） | 代码 PASS；设备运行 NOT VERIFIED（历史 100/100 为历史证据） |
| 手动/按请求单帧抓拍；失败不返回旧图冒充新图（seq 校验） | 代码 PASS |
| 设备端抓拍 60–62 ms（含 60 ms 固定等待）、客户端中位 437 ms | 历史证据 PASS（数字可复核），本轮设备 NOT VERIFIED |
| Wi-Fi STA 连接、DHCP 取 IP、RSSI/MAC/断线计数 | 代码 PASS；实网 NOT VERIFIED |
| SNTP 真实时间同步；未同步时明确 null，不伪造 | 代码 PASS；实网/断网 NOT VERIFIED |
| HTTP 5 个接口 + 内嵌网页（状态/手动拍照/最近记录） | 代码 PASS；真实响应 NOT VERIFIED |
| 最近 100 条抓拍记录驻留 RAM、最近一帧 JPEG 驻留 PSRAM | 代码 PASS；重启丢失（设计如此） |
| 失败可观测：HTTP 500/503、`camera.ready`、`stats.fail`、`error` 字符串 | 代码 PASS |
| 明确的最小范围：无 AI/追踪/云台/云/SD/DB/OTA/TLS/认证 | 静态 PASS |

### 4.2 当前不能做到（明确边界）

| 不能做到 | 影响 |
|---|---|
| 像素级/目标级识别、检测、分类、手部/物体追踪 | 所有视觉智能必须在主仓库 CPU 侧完成；设备只是“相机+HTTP” |
| 云台/舵机控制、自动构图/跟随 | 无 PWM/舵机/云台代码 |
| 视频流/RTSP/MJPEG 连续流 | 只有单帧抓拍，无 `/stream` |
| 定时/周期自动采集（无人值守抓拍） | 没有定时任务；只能外部 HTTP 触发 |
| SD 卡归档、数据库、断电后保留照片/统计 | 全部在 RAM；重启即丢 |
| 云端上传/MQTT/设备影子 | 无客户端网络代码 |
| OTA/回滚/双分区 | 只有 factory，升级必须重新烧录 |
| HTTPS/TLS、鉴权、限流、设备身份/证书 | HTTP 80 明文，任意局域网主机可拍照/读图 |
| AP 配网/首次配置/配置持久化 | 无 AP/无 captive portal；首次必须编译期写入凭据或串口烧录 |
| 相机异常自动恢复/看门狗自愈 | 无重初始化；相机卡死需重启 |
| 图像质量门控/自动重拍/EXIF | 无质量评估、无 EXIF；由主仓库事后判断 |
| 多客户端并发安全 | 照片发送持锁、抓拍持锁；慢客户端/并发抓拍会阻塞或 500 |
| 24×7 长稳承诺 | 只有 100 次验收；Wi-Fi/NTP/相机长稳未验证 |

---

## 5. 阶段 2/3 固件改造点清单（优先级、工作量、风险）

> 工作量按“1 名熟悉 ESP-IDF 的工程师”估算，单位为人日；含自测，不含硬件采购/长期稳定性测试排队时间。风险指引入回归或现场故障的概率。

### P0（阶段 2 视觉升级，先做）

| # | 改造点 | 理由/证据 | 估时 | 风险 |
|---|---|---|---:|---|
| 1 | **提高有效分辨率/画质可配置**：SVGA→UXGA（1600×1200）或 1024×768，`jpeg_quality` 12–15 可调；保留 800×600 默认 | 800×600 对键盘按键/小物体偏小；真实图 20–53 KB，UXGA 帧缓冲约 1.15 MB PSRAM（公式推算），8 MB PSRAM 可容纳；需实测带宽/延迟 | 1–2 | 中：延迟/带宽上升，需回归主仓库 OWLv2 检测率与耗时 |
| 2 | **曝光/白平衡/增益策略复核**：当前固定 `aec_value=300`、`gainceiling=0` 等参考参数，需在亮/暗/逆光场景实测；优先保证 AEC 收敛，必要时按场景曝光补偿 | 2 张过曝（5.67%/7.45% 像素饱和）；固定参数可能不适合高动态场景 | 1–2 | 中：改参可能让现有场景变差，需固定场景集 A/B |
| 3 | **抓拍质量门控**：设备侧或主仓库侧对 Laplacian 方差/过曝比例/亮度做阈值校验，低质量自动重拍（最多 N 次）并标记 | 3 张低清晰度图 0 检测；当前无质量门控，坏帧直接进入视觉管线 | 1（服务端）/ 2–3（固件侧） | 低：阈值误杀需调参；固件侧算力/内存开销小（可先下采样算） |
| 4 | **参数与状态扩展**：`/api/status.camera` 暴露可在 Kconfig 配置的 framesize/quality/fb_count；支持 `POST /api/capture` 可选 `framesize/quality` 参数（带白名单） | 目前参数编译期硬编码，换场景必须重烧 | 1 | 低 |
| 5 | **图像元数据/溯源**：抓拍记录增加 `boot_id`（随机数/计数器）、设备 ID、固件版本；服务端保存 sha256 + boot_id + raw seq | 设备 seq 重启归零（DB 已兜底但依赖启发式）；图片无 EXIF，单图无法自证时间/来源 | 0.5–1（固件）+ 0.5（主仓库） | 低 |

### P0（阶段 3 持续运行可靠性，先做）

| # | 改造点 | 理由/证据 | 估时 | 风险 |
|---|---|---|---:|---|
| 6 | **Wi-Fi 重连状态机 + 指数退避 + 上限 + 日志限流** | 当前断线立即 `esp_wifi_connect()`，无退避/上限；密码错误会快速循环；真实路由器重启未验证 | 1–2 | 低 |
| 7 | **相机健康检查与自动恢复**：抓拍连续失败 N 次 → `esp_camera_deinit()` + 重新 `camera_app_init()`；失败计数暴露到 status；必要时重启 | 当前相机失败无自动恢复，需人工重启；历史出现初始化期 `NO-SOI` 日志 | 2–3 | 中：重初始化可能失败/竞态，需加锁和退避 |
| 8 | **并发/背压修复**：`/api/photo` 发送前复制或引用计数，发送时不持全局照片锁；抓拍与状态查询拆分锁；设置 HTTP send/recv 超时 | 当前慢客户端会阻塞抓拍/状态；多客户端可能 500 `capture_busy` | 1–2 | 中：内存峰值增加（一帧副本），需评估 PSRAM |
| 9 | **NTP 再同步策略**：显式配置 `CONFIG_LWIP_SNTP_UPDATE_DELAY`（如 10–30 min）、IP 变更后重新解析服务器、同步失败告警；统一 `time_sync_is_synced()` 与 `get_status()` 的判定 | 本机默认 1 h；`renew_servers_after_new_IP` 未开启；抓拍记录存在 `time_synced=true` 但 `epoch_s=0` 的边缘不一致 | 0.5–1 | 低 |
| 10 | **长稳测试自动化**：1000+ 次连续抓拍（含真实场景）、Wi-Fi 断连/路由器重启、NTP 不可达、并发 photo/capture、内存水位与异常日志 | 现有证据只有 100 次；M1_RESULTS §8 已列“未验证”项 | 3–5（含排队） | 低：主要是时间成本 |

### P1（阶段 3 安全与可运维，随后做）

| # | 改造点 | 理由/证据 | 估时 | 风险 |
|---|---|---|---:|---|
| 11 | **设备身份 + 鉴权**：每台设备唯一 ID + 预共享 token/证书；HTTP 至少加 token/HMAC，后续换 mTLS | 当前无任何认证，局域网任意主机可拍照/读图 | 3–5 | 高：密钥 provisioning/轮换、时钟依赖 |
| 12 | **TLS/HTTPS**：设备端 HTTPS server 或反向代理；若仅局域网可先加 token+HMAC 降低复杂度 | 当前 HTTP 80 明文 | 2–4 | 中：证书管理、握手内存/耗时 |
| 13 | **OTA + 双分区/回滚**：改分区表 `otadata+ota_0+ota_1`，加签名校验/回滚 | 当前只有 factory；升级必须重新烧录 | 3–5 | 高：变砖风险，需回滚验证 |
| 14 | **配网与配置持久化**：NVS 保存 Wi-Fi/设备参数；AP 配网/captive portal；凭据加密存储；无凭据时进入配网模式而不是“无 IP 静默” | 当前首次无凭据只能靠编译期/串口 | 2–3 | 中 |
| 15 | **凭据安全**：不再把 Wi-Fi 密码编进二进制；使用 NVS 加密/安全分区；发布固件前确认 `build/` 与 `sdkconfig` 不外发 | 本机 `sdkconfig`/二进制含明文密码 | 1–2 | 中：与配网方案耦合 |

### P2（可选/后续）

- 定时抓拍/连续采集 API（如 `POST /api/capture?interval_ms` 或内部定时器）——2–4 人日，需先解决并发与带宽。
- MJPEG/低帧率预览流——3–5 人日，需评估 Wi-Fi 带宽与相机缓冲。
- 断电/看门狗/温度/电源监控——1–3 人日（硬件相关）。
- 设备端轻量预处理（ROI、缩放、质量评分）——3–5 人日，需评估 ESP32-S3 算力。

---

## 6. 与主仓库的模型/接口契约一致性

主仓库适配器：`D:\Findyy\findy\sources.py:59-141`（`Esp32Source`）。它调用 `POST /api/capture`，读 `capture` JSON，再 `GET /api/photo?seq=N`，校验 `X-Capture-Seq`、JPEG、字节数。

**模型契约**：主仓库 `Owlv2Detector` 使用 `AutoProcessor` 处理输入（`findy/detector.py:110-120`），会自动 resize/归一化，**不要求固件输出固定分辨率**；800×600 与模型输入兼容，不构成契约不一致。800×600 对小物体（如键帽）的检测质量限制属于 §3/§5 的画质议题，不是接口问题。

| 契约项 | 固件实际 | 主仓库使用 | 判定 |
|---|---|---|---|
| `/api/status` 拍摄统计字段名 | `"captures": {total, ok, fail, last}`（`web_server.c:180`） | `summarize_device_status()` 读 `status.get("stats")`（`acceptance.py:124`），输出 `capture_stats`（`acceptance.py:150-154`） | **FAIL**：真实运行导出 `capture_stats` 全为 null（`local_only/findy-acceptance-run-3.json:50-53`）；主仓库测试桩恰好用 `"stats"`（`tests/test_acceptance.py:162`），所以测试未发现 |
| `POST /api/capture` 响应字段 | `capture{seq,ok,jpeg_valid,bytes,width,height,latency_ms,uptime_ms,time_synced,epoch_s,local_time,error}` + `stats` | 读 `capture.ok/jpeg_valid/seq/bytes/time_synced/epoch_s/local_time/uptime_ms` | PASS（字段齐全、类型一致） |
| HTTP 状态码 | 成功 200；相机未就绪 503；其他失败 500 | `HTTPError` → `SourceError`，外层重试 1 次 | PASS（语义可接受） |
| `GET /api/photo` 成功头 | `content-type: image/jpeg`、`X-Capture-Seq: <seq>`、no-store | 读 `X-Capture-Seq`（存在才比较）、校验 SOI/EOI、比较字节数 | PASS（大小写不敏感；`sources.py:113-125`） |
| `GET /api/photo?seq=N` seq 不匹配 | 404 `{"error":"photo_expired","available_seq":N}` | 抛 `SourceError`，上层重试整个抓拍（`retries=1`） | PASS（能发现旧图）；风险：重试会再拍一张，可能产生额外抓拍 |
| `seq` 缺省/0 | 返回最新图（宽松） | 永远传正 seq | 无实际影响，但语义不够严格 |
| 抓拍超时 | 相机互斥锁 5 s；失败 500 `capture_busy` | `timeout_seconds=8 s`，重试 1 次 | 基本对齐；并发慢客户端时仍可能触发 500 |
| `time.utc` 格式 | `"YYYY-MM-DD HH:MM:SS"`（空格分隔，无时区后缀，`web_server.c:177-178`） | 只在设备摘要里原样展示，无解析 | 低风险不一致：测试桩用 ISO（`test_acceptance.py:160`），与真实格式不同；当前无消费者解析，暂不判 FAIL |
| 设备重启后 seq | 归零；无 boot_id | `findy/db.py:182-210`：同 seq 不同 sha → 分配 DB 内唯一 seq，保留 `device_seq_raw` | PASS（已兜底）；证据：capture #10 `device_seq=10, device_seq_raw=1`。残余风险：同 seq 同 sha 的极端重复帧会被当幂等 |
| 设备 URL/端口 | 固定 HTTP 80 | `normalize_base_url` 只接受 host（可带端口） | PASS |
| 设备名/版本 | `findy-m1` / `0.1.0-m1` / `__DATE__ __TIME__` | 摘要展示，无硬编码断言 | PASS |
| 抓拍失败时 photo seq | `seq` 递增但最新图不更新 → `/api/photo?seq=新seq` 404 | `Esp32Source` 先校验 `ok/jpeg_valid`，失败直接抛错，不会去取 photo | PASS（失败语义安全） |
| 认证/TLS | 无 | 主仓库直连 HTTP，无 token | 一致（但共同的安全缺口） |

**契约修改建议（P0）**：二选一，优先改主仓库兼容（不重烧设备）：

- 主仓库 `summarize_device_status()` 同时接受 `status.get("captures") or status.get("stats")`；
- 或固件在 `/api/status` 同时输出 `"stats"` 别名（新固件）；
- 同时把测试桩改成**真实固件原始 JSON**（`captures`），并加一条“录制真实 `/api/status` 响应”的契约回归测试，避免测试夹具继续掩盖真实差异。

---

## 7. 状态判定汇总

### 7.1 PASS（本轮可复核）

| # | 事项 | 证据 |
|---|---|---|
| P1 | 相机参数：OV2640、JPEG、800×600、q=10、fb_count=3、PSRAM、GRAB_LATEST | `camera_app.c:52-54,133-139` |
| P2 | 抓拍流程：60 ms settle、互斥锁 5 s、fb_get 重试 1 次、SOI/EOI 校验、失败分类 | `camera_app.c:238-296`，`capture_service.c:71-91` |
| P3 | 5 个 HTTP 接口及错误码/seq 语义 | `web_server.c:119-377` |
| P4 | `X-Capture-Seq` 输出与主仓库校验逻辑 | `web_server.c:265-270`，`sources.py:110-125` |
| P5 | Wi-Fi STA、凭据来源、断线重连（无退避） | `wifi_app.c:27-148` |
| P6 | SNTP 双服务器、合理区间校验、未同步明确 null | `time_sync.c:29-179`，`web_server.c:147-169` |
| P7 | 无 AI/追踪/云台/云/SD/DB/OTA/认证/TLS | 依赖/分区表/源码扫描（§2.6） |
| P8 | 仓库敏感信息：26 tracked 文件扫描 PASS；sdkconfig/build 被忽略；历史仅占位符 | `check_no_secrets.py`、`.gitignore`、git log |
| P9 | 开机自启语义（factory + `app_main`） | `main.c:60-90`，`partitions.csv:3-5` |
| P10 | 真实图像质量实测（12 张分辨率/大小/EXIF/亮度/曝光/清晰度/饱和度） | §3；脚本 `image_quality.py` |
| P11 | 图像-数据库映射与检测相关性（10/12 入库；3 张模糊 0 检测） | 只读 `findy.sqlite` 查询 |
| P12 | 历史 100 次证据内部自洽（100 条记录、seq 连续、latency/bytes 与汇总一致、CSV=JSON） | `capture_100_results...json/csv` 重算 |
| P13 | 主仓库 `Esp32Source` 适配器 mock 单测通过 | `pytest tests/test_sources.py -q` → **7 passed** |

### 7.2 FAIL（可证明的缺陷）

| # | 事项 | 证据 | 影响 | 修复 |
|---|---|---|---|---|
| F1 | `/api/status` 拍摄统计键名不一致：固件 `captures` vs 主仓库 `stats` → `capture_stats` 全 null | `web_server.c:180`；`acceptance.py:124,150-154`；真实导出 `local_only/findy-acceptance-run-3.json:50-53`；测试桩 `test_acceptance.py:162` | 当前仅影响设备摘要的统计展示/导出；若后续代码依赖 `capture_stats` 做验收/告警会出现静默空值 | 主仓库兼容读取 `captures` 或固件加 `stats` 别名；契约测试用真实 JSON |

### 7.3 NOT VERIFIED（必须上电/联网/烧录才能确认，本轮未做）

| # | 事项 |
|---|---|
| N1 | 当前 HEAD/当前 bin 在真实 ESP32-S3-EYE 上启动、相机初始化成功、网页可达 |
| N2 | 当前固件真实抓拍延迟、JPEG 字节数、`ok/jpeg_valid`、memory 水位 |
| N3 | Wi-Fi 实际关联、RSSI、断线重连行为、路由器重启恢复、重连风暴是否发生 |
| N4 | SNTP 实际同步、断网时 `synced=false/null` 行为、再同步周期 |
| N5 | 各 HTTP 接口真实响应、404/500/503 触发、并发/超时/慢客户端行为 |
| N6 | 相机故障/拔插/异常后的行为与是否需要重启 |
| N7 | 1000+ 次长稳、内存泄漏、Wi-Fi/NTP 长时间漂移 |
| N8 | 当前固件是否与历史 100/100 验收完全一致（源码无 diff、bin 存在，但未重烧复验） |
| N9 | 真实设备图像质量分布是否与 2026-10-29 本机数据一致（光照/场景不同） |

### 7.4 DEMO_SIMULATED

| 项 | 结论 |
|---|---|
| 固件侧模拟数据/假时间/假抓拍 | **未发现**；未同步时明确 null，不伪造时间 |
| 主仓库 Replay/回放源 | 属于主仓库的演示/回归路径（`sources.py:148-244`），不是固件能力；本审计未把它当作真实设备证据 |
| 验收工作台 | 本轮引用的真实抓拍/DB 均来自 `real_20261029_122456`，`acceptance_runs.mode=real_device`；其中 run 2 为 NOT_VERIFIED（不是模拟通过） |

**计数：PASS 13 项、FAIL 1 项、NOT VERIFIED 9 类、固件侧 DEMO_SIMULATED 0 项。**

---

## 8. 可复现命令与证据索引

### 8.1 固件仓库检查

```powershell
git -C D:\Findy-Firmware status --porcelain=v1 -b
git -C D:\Findy-Firmware log --oneline -n 12
git -C D:\Findy-Firmware rev-list --count HEAD
git -C D:\Findy-Firmware remote -v
git -C D:\Findy-Firmware diff --stat ed91aaa..HEAD -- main/ partitions.csv sdkconfig.defaults CMakeLists.txt
Get-Item D:\Findy-Firmware\build\findy-m1-camera.bin
D:\Findyy\.venv314\Scripts\python.exe D:\Findy-Firmware\tools\check_no_secrets.py
```

### 8.2 历史 100 次证据复核

```powershell
cd D:\Findyy
& .\.venv314\Scripts\python.exe -c "
import json, statistics
p=r'D:\Findy-Firmware\docs\capture_100_results_20261026_105542.json'
d=json.load(open(p,encoding='utf-8')); r=d['records']
print(len(r), all(x['ok'] and x['jpeg_valid'] for x in r))
lat=[x['latency_ms'] for x in r]; print(min(lat), statistics.mean(lat), max(lat))
print(min(x['bytes'] for x in r), statistics.mean(x['bytes'] for x in r), max(x['bytes'] for x in r))
"
```

### 8.3 真实图像质量实测

```powershell
cd D:\Findyy
& .\.venv314\Scripts\python.exe .\.tmp\audit\image_quality.py --json-out - --crop-out -
```

（脚本只读；`--json-out -` 将 JSON 打印到 stdout，避免本机沙箱对 `.tmp` 子进程写入的限制。数字见 §3。）

### 8.4 真实数据库映射/检测相关性（只读）

```powershell
cd D:\Findyy
& .\.venv314\Scripts\python.exe .\.tmp\audit\db_detections.py
```

（`sqlite3.connect("file:...\findy.sqlite?mode=ro", uri=True)`，未写库。）

### 8.5 契约 FAIL 的最小复现

```powershell
cd D:\Findyy
& .\.venv314\Scripts\python.exe -c "
from findy.acceptance import summarize_device_status
fw={'device':'findy-m1','captures':{'total':10,'ok':10,'fail':0}}
print(summarize_device_status(fw)['capture_stats'])
"
# 输出: {'total': None, 'ok': None, 'fail': None}
```

### 8.6 主仓库适配器测试

```powershell
cd D:\Findyy
& .\.venv314\Scripts\python.exe -m pytest tests/test_sources.py -q
# 7 passed
& .\.venv314\Scripts\python.exe -m pytest tests/test_acceptance.py -q
# 17 passed（注意：测试桩用 status["stats"]，所以未发现 F1）
```

### 8.7 证据文件索引

| 证据 | 路径 |
|---|---|
| 固件源码/配置 | `D:\Findy-Firmware\main\*`、`partitions.csv`、`sdkconfig.defaults`、`CMakeLists.txt` |
| 固件历史结果 | `D:\Findy-Firmware\docs\M1_RESULTS.md`、`docs\capture_100_results_20261026_105542.json`（CSV 本地未入库） |
| 真实图像（12 张） | `D:\Findyy\data\acceptance_workbench\real_20261029_122456\images\2026\10\29\*.jpg` |
| 真实裁剪图（17 张） | `...\real_20261029_122456\crops\**\*.jpg` |
| 真实抓拍数据库 | `...\real_20261029_122456\findy.sqlite`（只读） |
| 验收运行导出 | `...\real_20261029_122456\local_only\findy-acceptance-run-3.json` |
| 服务器日志 | `...\real_20261029_122456\server.err.log`、`server_after_fix.err.log` |
| 图像质量 JSON | `D:\Findyy\.tmp\audit\image_quality.json`、`crop_quality.json`（临时/未跟踪） |
| 审计脚本 | `D:\Findyy\.tmp\audit\image_quality.py`、`db_peek.py`、`db_map.py`、`db_detections.py`（临时/未跟踪） |

---

### 审计限制声明

- 本轮**没有**连接真实设备、**没有**上电/烧录/串口操作，**没有**启动 8765 端口服务，**没有**写 `data/findy.sqlite`（只读 URI），**没有** `git add/commit/push`，**没有**修改主仓库已跟踪文件。
- 所有需要设备在线/上电的结论均为 **NOT VERIFIED**；`docs/M1_RESULTS.md` 与 `capture_100_results...json` 仅作为历史证据引用。
- 图像质量阈值是本轮为审计定义的启发式规则，不是检测器真值，也不是产品验收标准；统计数字由本机脚本实测，命令见 §8。
- 对 2 张未入库图像的“可能被去重/未入库”只是现象描述，未臆测上游具体原因；需主仓库侧确认。

---

## 9. 待办清单（按优先级）

1. **[P0][契约] 修复 `/api/status` 统计键名不一致（F1）**：主仓库 `summarize_device_status` 兼容 `captures`；或固件同时输出 `stats` 别名。把 `tests/test_acceptance.py` 的测试桩改为真实固件结构（`captures`），并加“录制真实 `/api/status`”契约回归测试。
2. **[P0][设备] 做一次当前 HEAD 的真机回归**：上电 → 启动日志 → `GET /api/status` → `POST /api/capture` → `GET /api/photo?seq` → 连续 100 次；记录延迟/字节/内存/失败；确认 `camera.ready`、`time.synced`。本轮所有 N1–N4 项必须在有设备时补测。
3. **[P0][画质] 用本报告的 12 张/更多真实场景做 A/B**：验证 q=10、SVGA 是否足够；优先解决 3 张低清晰度（对焦/遮挡/光照）和 2 张过曝；确定阶段 2 的 framesize/quality 默认值和重拍阈值。
4. **[P0][长稳] 1000+ 次连续抓拍 + 故障注入**：Wi-Fi 断连/路由器重启、NTP 不可达、并发 photo/capture、慢客户端、相机异常；记录 free internal/PSRAM 最小水位与恢复行为。
5. **[P1][可靠性] Wi-Fi 重连退避/上限/日志限流**；**NTP 再同步与 IP 变更处理**；统一 `time_sync_is_synced()` 与 `get_status()` 判定，消除 `time_synced=true/epoch_s=0` 边缘。
6. **[P1][可靠性] 相机健康检查与自动重初始化**；考虑任务看门狗与失败计数暴露。
7. **[P1][并发] 重构 `/api/photo` 发送不持全局照片锁**（复制/引用计数），为抓拍/状态查询拆分锁；设置 HTTP send/recv 超时。
8. **[P1][溯源] 增加 `boot_id` + 设备唯一 ID + 固件版本到抓拍记录与落库**；修复/确认设备重启 seq 归零的兜底逻辑（当前 `db.py:182-210` 已可用，但依赖 sha 启发式）。
9. **[P1][配网] NVS 保存配置 + AP 配网/回退**；避免“无凭据 = 无 IP 静默”。
10. **[P2][安全] 设备鉴权（token/HMAC，后续 mTLS）**；发布前确认 `sdkconfig`/`build/` 不随固件包外发，评估把 Wi-Fi 凭据从编译期搬入受保护 NVS。
11. **[P2][升级] OTA 双分区 + 签名/回滚**；上线前做断电/回滚演练。
12. **[P2][画质/带宽] 评估 UXGA/更高分辨率对 OWLv2 检测率、延迟与 Wi-Fi 带宽的影响**；按 50–60 KB/帧留带宽余量。
13. **[P3][文档] 修正审计素材口径**：固件仓库实际 10 个提交（非 5）；图像实际 12 张（11 张主窗口 + 1 张重启后）；说明 CSV 未入库、图片无 EXIF；在 README/M1_RESULTS 标明“历史证据、非当前复验”。
14. **[P3][安全] 轮换/收敛本机明文 Wi-Fi 凭据暴露面**（`sdkconfig`、`build/`、本机工作台 DB/日志中的内网地址均为仅本机数据）；不要把本机验收工作台目录打包给外部。

---

## 10. 后续修复记录（Lead，2026-11-16）

- **F1 已修复**（提交 `04bc222`）：`findy/acceptance.py` 的 `summarize_device_status()` 改为优先读取真实固件的 `captures`，回退兼容 `stats`；`tests/test_acceptance.py` 的测试桩改为真实固件契约（`captures`），并新增 3 个契约回归测试（真实固件键、旧 stats 兼容、captures 优先）。`pytest tests/test_acceptance.py` → 20 passed。
- 本报告第 7.2 节的 FAIL 状态保留为“发现时的基线记录”，其修复证据以本记录与 git 提交为准。
