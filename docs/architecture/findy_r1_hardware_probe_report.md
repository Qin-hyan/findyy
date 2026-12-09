# R1 实机探测报告：Raspberry Pi 5

> 探测时间：2026-11-28 01:10–01:20（Asia/Shanghai）
> 方式：SSH 只读命令（未安装任何软件、未修改配置、未启动采集服务）
> 凭据：由用户提供；**不记录在本仓库**（用户名 `findy`，主机地址与凭据见用户侧记录）
> 结论：**硬件可用，但有两个缺口**：① CSI 摄像头未被识别；② Python OpenCV（cv2）未安装。

---

## 1. 访问方式

| 项 | 值 |
|---|---|
| 主机名 | `findy-pi` |
| IPv4 | `172.28.116.244`（手机热点网段，网关 172.28.116.56） |
| MAC | `2c:cf:67:xx:xx:xx`（Raspberry Pi OUI，末三字节已脱敏） |
| SSH | 端口 22 开放，密码认证可用，`systemctl is-active ssh` = active |
| 登录用户 | `findy`（uid 1000），所属组含 `sudo`、`video`、`gpio`、`i2c`、`spi`、`render` |
| sudo | **需要密码**（非免密） |
| 发现过程 | 首轮扫描只见到 ESP32（172.28.116.63，M1 固件页面）；Pi 在 15 秒后出现在 172.28.116.244 |

> 备注：`172.28.116.63` 是 **ESP32-S3-EYE**（页面标题「Findy M1 · 固定摄像头采集」，端口 80），不是 Pi。两者同时在线时不要混淆。

## 2. 硬件与系统

| 项 | 实测值 | 判断 |
|---|---|---|
| 型号 | `Raspberry Pi 5 Model B Rev 1.1` | ✅ 与用户描述一致 |
| OS | `Debian GNU/Linux 13 (trixie)` | ✅ 与 HailoRT 4.23（Trixie + Py3.13）路线匹配 |
| 内核 | `6.18.50+rpt-rpi-2712 #1 SMP PREEMPT ... aarch64` | ✅ 64 位 |
| 内存 | 总 8050 MB，已用 437 MB，可用 7613 MB，Swap 2 GB（zram） | ✅ 8GB，余量充足 |
| 存储 | SD 卡 `mmcblk0` 59.5G（`/` 58G，已用 5.2G / 10%） | ⚠️ SD 卡；长期运行建议换 USB SSD |
| CPU 频率 | `2400027136` Hz（2.4 GHz） | ✅ 满速 |
| 温度 | 空闲 50.5–51.6 °C | ✅ 正常（未触发降频） |
| 降频标志 | `throttled=0x0` | ✅ 无降频/无欠压 |
| 负载 | load average 0.00 | ✅ 空闲 |
| 运行时长 | up 54 min | — |

## 3. 摄像头

### 3.1 USB 摄像头：✅ 已识别

```
lsusb : Bus 001 Device 002: ID 2bdf:0289 SN0002 1080P USB Camera
v4l2  : 1080P USB Camera: 1080P USB Cam (usb-xhci-hcd.0-2)  → /dev/video0
```

支持的格式（`v4l2-ctl --list-formats-ext`）：

| 格式 | 分辨率 | 帧率 |
|---|---|---|
| MJPG（压缩） | **1920×1080** | **30 / 25 fps** ✅ |
| MJPG | 1280×960 / 640×480 | 30 / 25 fps |
| YUYV（未压缩） | 1920×1080 | 仅 5 fps |
| YUYV | 1280×720 | 10 fps |
| YUYV | 640×480 / 640×360 | 30 fps |

**结论**：R1/R2 目标「1080p30」在 **MJPG** 下成立。必须显式选 MJPG，否则 YUYV 1080p 只有 5fps。
`findy/edge/sources.py::V4L2Source` 目前用 `cv2.VideoCapture(index, CAP_V4L2)` 未指定 FOURCC → **需补 `CAP_PROP_FOURCC='MJPG'`**，否则会被 OpenCV 默认成 YUYV（5fps）。这是本轮新发现的代码缺口。

### 3.2 CSI 摄像头（NoIR Camera V2 / IMX219）：❌ 未识别

```
rpicam-hello --list-cameras → No cameras available!
```

| 已确认 | 状态 |
|---|---|
| `libcamera` 栈已装 | `libcamera0.7 0.7.2+rpt20260817-1`、`libcamera-tools` ✅ |
| `picamera2` 已装 | `0.3.37`（Python 3.13 可导入）✅ |
| `/boot/firmware/config.txt` | `camera_auto_detect=1` ✅（未被禁用） |
| V4L2 节点 | 只有 `pispbe`、`rpi-hevc-dec`、USB 相机；**无 unicam/IMX219 节点** ❌ |

**可能原因（需现场确认，`NOT VERIFIED`）**：
1. 摄像头排线未插 / 未插紧 / 方向反；
2. 15-pin 与 22-pin 排线不匹配（Pi 5 用 22-pin 窄口，Camera V2 是 15-pin，需要 15→22 转接排线）；
3. 插在 CAM1 但需要在 config 中启用；
4. 摄像头模块本身故障。

**需要用户做的物理动作**：断电后重插 CSI 排线（金手指朝正确方向、卡扣压紧），再跑 `rpicam-hello --list-cameras`。

### 3.3 双摄并存

未验证（CSI 未识别，无法测试）。`NOT VERIFIED`。

## 4. AI Kit / NPU

```
lspci : 0001:01:00.0 Co-processor: Hailo Technologies Ltd. Hailo-8 AI Processor [1e60:2864] (rev 01)
         Control: I/O- Mem- BusMaster-        ← 设备未被驱动启用
         Region 0: Memory at 1800000000 [disabled] [size=16K]
dpkg  : 无任何 hailo 包
/dev  : 无 /dev/hailo*
```

| 项 | 结论 |
|---|---|
| 硬件在位 | ✅ PCIe 上检测到 Hailo 协处理器（`1e60:2864`） |
| 驱动/运行时 | ❌ 未安装（无 `hailo-all`，无 `/dev/hailo*`） |
| 可用性 | ❌ 当前不可用 |
| 型号判定 | `lspci` 名称写 "Hailo-8"，但 Hailo-8 与 Hailo-8L 共用该 PCI ID；**需装 `hailortcli` 后 `hailortcli fw-control identify` 才能确定 13TOPS 还是 26TOPS** → `NOT VERIFIED` |
| PCIe 代数 | `lspci -vv` 的 LnkSta 未在本次输出范围内，需补测 → `NOT VERIFIED` |

**与方案的关系**：R1/R2 第一版**不依赖 NPU**（变化检测是传统 CV），因此 NPU 未启用**不阻塞 R1**。

## 5. Python 与依赖

| 项 | 状态 |
|---|---|
| Python | 3.13.5（`/usr/bin/python3`）✅ |
| pip | 25.1.1 ✅ |
| venv | 可用 ✅ |
| numpy | 2.2.4 ✅ |
| **picamera2** | **0.3.37 可导入** ✅（系统包） |
| **cv2（OpenCV Python）** | ❌ `ModuleNotFoundError: No module named 'cv2'` |
| OpenCV C 库 | `libopencv-*410` 已装（4.10），但**没有 Python 绑定** |
| git | 2.47.3 ✅ |

**影响**：`findy/edge/sources.py` 依赖 `cv2` 做 JPEG 编解码，当前在 Pi 上**无法运行**。需安装 `python3-opencv`（apt，约 100MB）或在 venv 里 `pip install opencv-python-headless`。

## 6. 其它环境

| 项 | 状态 |
|---|---|
| 已运行服务 | NetworkManager、avahi-daemon（mDNS 可用）、bluetooth、lightdm（有桌面）、cron、dbus |
| 桌面 | 已装 LightDM + 图形会话（`3 users` 登录） |
| Findy 目录 | **不存在**（`~/findy*`、`/opt/findy*` 均无） |
| 自动启动项 | 仅系统默认（`autotouch/gnome-keyring/lxpolkit` 等），无 Findy |
| 防火墙 | 未见 ufw 启用痕迹（未深入） → `NOT VERIFIED` |

## 7. 与 R1 验收标准的差距

| R1 验收项 | 状态 |
|---|---|
| Pi 5 识别、OS、内核、内存 | ✅ 通过 |
| USB 相机枚举 + 1080p30 能力 | ✅ 通过（需用 MJPG） |
| CSI 相机枚举 | ❌ **未通过**（未识别） |
| Python 依赖可运行 | ❌ **未通过**（缺 cv2） |
| 单帧采集闭环（采集→隐私→落盘→DB） | ⏸ 待依赖安装与代码部署 |
| 连续 30min 取帧丢帧率 <1% | ⏸ 未测 |
| 温度/降频 | ✅ 空闲正常；满载未测 |
| 双摄并存 | ⏸ 未测 |

## 8. 需要用户授权的三步

| # | 事项 | 风险 | 是否阻塞 |
|---|---|---|---|
| A1 | 在 Pi 上 `sudo apt install python3-opencv`（或 venv 内 pip 安装 opencv-python-headless） | 安装约 100–200MB，不改系统配置 | **阻塞**代码运行 |
| A2 | 把仓库部署到 Pi（`~/findy`，不含 `data/`、`models/`） | 新增目录，不改系统 | 阻塞 R1 实机 |
| A3 | CSI 排线重插（物理动作，需用户） | 断电操作，无软件风险 | 阻塞双摄；不阻塞 USB 单摄 |
| A4 | 用 USB 相机跑一次真实单帧采集（启动相机，写 `/tmp` 与 Findy 数据目录） | 会真正打开摄像头 | 非阻塞，但属"启动真实摄像头" |

## 9. 本轮未做（明确声明）

- 未安装任何软件包；
- 未修改 `/boot/firmware/config.txt` 或任何系统配置；
- 未启动摄像头取流（除 `v4l2-ctl --list-formats-ext` 的格式枚举，不产生图像）；
- 未复制仓库到 Pi；
- 未创建 systemd 服务；
- 未在 Pi 上运行任何 Findy 代码。

## 10. 下一步（待授权后执行）

```bash
# A1 依赖（Pi）
sudo apt update && sudo apt install -y python3-opencv
# A2 部署（从开发机推）：rsync -a --exclude data/ --exclude models/ ./ findy@172.28.116.244:~/findy/
# 验证
python3 -m pytest tests/test_edge_sources.py -q      # Mock 路径（无需相机）
python3 -m findy.edge probe --kind v4l2              # 真实 USB 相机探测（需 A4 授权）
python3 -m findy.edge once --config config/findy.yaml
```

---

## 11. 实机验证结果（2026-11-28 01:35–02:20，用户已授权）

### 11.1 依赖与部署

| 步骤 | 结果 |
|---|---|
| 仓库部署 | `~/findy`（41MB，tar over ssh，排除 `data/models/.git` 等）；清理了误带入的本地调研文件 |
| Python 环境 | 独立 venv `~/findy/.venv`（Python 3.13.5） |
| 依赖安装 | ✅ `opencv-contrib-python-headless 4.14.0`（含 `cv2.quality` SSIM）、`onnxruntime 1.32.0`、`numpy 2.5.5`、`pillow 13.0.0`、`fastapi`、`pydantic`、`pyyaml`、`uvicorn`、`httpx` |
| 走过的弯路 | ① `apt install python3-opencv` 会拉 72 个包 / **519MB**（VTK/LLVM/Qt），在热点网络上下载卡死 → 改用 venv + pip 轻量方案；② 同时装了 opencv-python 与 opencv-contrib 导致 `cv2` 半损坏（无 `__version__`）→ 卸载重复包并重装 contrib 修复；③ PyPI 直连超时 → 使用清华镜像 |
| 隐私模型 | 复制 `models/privacy_yolo26s.onnx`（37MB）到 Pi，ONNX 推理可用 |

### 11.2 真实采集闭环（✅ 通过）

```
python -m findy.edge probe --kind v4l2
→ ok: true, device /dev/video0, 配置 1920x1080, MJPG

python -m findy.edge once --config config/findy.pi.yaml
→ ok: true, capture_id=1, elapsed_ms=1608, queued=true
```

| 校验项 | 实测 |
|---|---|
| 落盘图像 | `data/images/2026/11/27/20261127T174313Z_10d7f985.jpg`，**1920×1080**，48,206 B |
| 数据库 | Pi 上新建 `data/findy.sqlite`：43 表、`user_version=8`、captures=1、vision_jobs=1（status=queued） |
| 隐私处理 | `privacy_status=passed`，`methods=['yolo_privacy']`，**elapsed 680ms**（1080p，Pi CPU） |
| 采集来源标记 | `source_kind='webcam'`（正确） |
| 质量门控 | `usable=false`，flags=`[underexposed, too_dark, blurry, covered_or_black_frame]` —— **因为当时是凌晨、房间无灯**，画面接近全黑；这是"正确的质量判定"，不是采集失败 |

> **重要**：该次采集发生在深夜无照明环境，图像本身不可用于视觉评测。R1 的"采集链路可用"已证明；"图像质量可用"需要白天/开灯复测。

### 11.3 Pi 上实测性能（1080p / USB MJPG）

| 算子 | 实测（中位） | 备注 |
|---|---|---|
| 相机取帧 + JPEG 编码（1280 宽配置） | 31.9 ms | 20 帧统计，max 40.2 |
| JPEG 解码到 BGR（1080p） | 未单独计时 | 包含在分析前处理 |
| `cv2.resize` 1080p → 480×270 | 0.86 ms | — |
| `cv2.absdiff` 480×270 | 0.011 ms | 极快 |
| SSIM 480×270（contrib） | 4.07 ms | — |
| JPEG 编码 1080p q90 | 12.26 ms | — |
| 隐私 YOLO ONNX（1080p） | 675.8 ms | **关键约束**：不能每帧都做 |
| 变化检测 `analyze()` 全流程 | **24.9 ms**（max 30.2） | 40 帧统计；含 resize+SSIM+pHash+相位相关+分块+区域提取 |

**推导**：1 fps 分析 → 单核约 **2.5%**；即使 5 fps 也不到 13%。隐私 676ms/帧 说明**只能对关键帧做隐私**（每小时几十张），这与 R0 设计一致。

### 11.4 变化检测引擎实机冒烟（✅ 无误报）

在 Pi 上用真实 USB 相机连续 40 帧（静态暗场景）跑 `ChangeDetector`：

| 指标 | 修复前 | 修复后 |
|---|---|---|
| `has_change` 次数 | 2（误报） | **0** |
| 分析耗时中位 | 40.5 ms | **24.9 ms** |
| 事件数 | 0 | 0（状态 STABLE） |

修复内容：① 全黑/遮挡画面早退（`too_dark`）；② 分块 z 分数加灰度地板（`abs_floor`），避免平坦区 MAD≈0 把 1–2 灰度噪声放大成 z=50。

> 该结果只证明"静态场景不误报"，**不构成准确率证据**——正常桌面变化的召回/精度必须用真实 GT 视频测（当前 `BLOCKED / AWAITING USER DATA`）。

### 11.5 仍未通过的 R1 项

| 项 | 状态 | 需要 |
|---|---|---|
| CSI 摄像头枚举 | ❌ `No cameras available!` | 用户断电重插排线（15→22pin 转接），或先只用 USB |
| 30min 连续取帧丢帧率 | ⏸ 未测 | 可在无人值守时跑（不阻塞） |
| 白天/开灯画质 | ⏸ 未测 | 需白天或开灯 |
| Hailo NPU | ❌ 驱动未装、设备未启用 | 本轮不需要（v1 纯 CPU） |
| 双摄并存 | ⏸ 未测 | 依赖 CSI 修复 |