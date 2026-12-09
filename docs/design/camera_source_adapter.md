# 任意摄像头接入：采集源适配器（2026-11-18）

## 目标

任何采集设备只负责产出 **JPEG + CaptureMeta**，下游检测/身份/记忆/云端保持不变：

```text
ESP32 HTTP / USB-UVC / Android / 上传 / 回放
        ↓ (统一 Frame)
FindyPipeline.observe(jpeg, meta)
        ↓
本地检测/身份/网页/云端 VLM
```

## 当前支持的源

| source | 状态 | 说明 |
|---|---|---|
| `esp32` | 已用真实设备 | Findy M1 固件 HTTP |
| `replay` | 已有 | 本地回放，明确标注 |
| `upload` / `android` | 已有 | 图片/手机页上传 |
| `webcam` | **本次新增** | 本地 USB/UVC 摄像头（OpenCV） |
| RTSP/IP camera | 未实现 | 后续可加 |

## USB 摄像头配置

```yaml
capture:
  source: webcam
  webcam:
    device_index: 0       # 可能是 0/1/2，取决于系统
    width: 1280
    height: 720
    warmup_frames: 5
    jpeg_quality: 92
```

探测接口：

```powershell
curl.exe http://127.0.0.1:8765/api/cameras
```

返回可用 index + 实际分辨率；没有摄像头时返回 `[]`。  
（当前笔记本探测 `max_index=1` 无摄像头，等待明天的 USB 设备。）

## 明天接入步骤

1. 插 USB 摄像头，关闭占用摄像头的会议/相机 App；
2. 打开 `http://127.0.0.1:8765/api/cameras?max_index=5`，记下 index；
3. 用临时配置 `.tmp_store/usb_camera.yaml` 指向 `source: webcam`、该 index、分辨率；
4. 另起临时服务（不要直接覆盖正在演示的 ESP32 服务）：

```powershell
.\.venv314\Scripts\python.exe -m findy --config .tmp_store\usb_camera.yaml serve --host 127.0.0.1 --port 8766
```

5. 抓拍后确认 `source_kind=webcam`，不要标成 ESP32/真实设备；
6. 检查分辨率、对焦、曝光；再做检测/身份/云端。

## 限制

- 本机 USB 摄像头**不是 ESP32**，来源徽标/证据必须区分；
- OpenCV/UVC 驱动依赖系统；某些摄像头只支持 MJPG，需在驱动层确认；
- 同一摄像头通常只能被一个进程占用；
- 高分辨率会增加 OWLv2 CPU 延迟；先用 1280×720 或 1600×1200 测；
- 摄像头可能拍到人/隐私，必须只对桌面并遵守授权；
- 当前没有热插拔 UI/运行时切换；配置切换后需重启服务。

## 后续（“随意接入”完整形态）

1. 采集源注册表 + UI 选择（ESP32/USB/手机/RTSP）；
2. 分辨率/对焦/曝光能力探测；
3. 运行时切换与热插拔；
4. 统一 `source_kind` 与证据标注；
5. 质量门控/分块/ROI 适配不同分辨率。
