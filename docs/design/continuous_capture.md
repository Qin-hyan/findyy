# 连续拍图记录与推理分离

## 目标

解决“点一次抓拍要等本地模型 + 云端”的高延迟：

```text
采集（快）  →  JPEG + 时间戳 → 本地磁盘（ring buffer）
推理（慢）  →  只处理最新帧/按需，绝不阻塞采集
```

## 已实现

- `findy/recorder.py`：`FrameRecorder`
  - 按间隔从当前采集源抓 JPEG，存到 `data/recordings/YYYY/MM/DD/`；
  - 同时写 sidecar JSON（source/time/seq/bytes）；
  - ESP32 先应用隐私遮罩再落盘；
  - 默认保留最近 300 张（可配置/接口传 `max_frames`）；
  - 最新帧缓存，供网页显示/按需识别。
- API：
  - `POST /api/record/start?interval_seconds=2&max_frames=300`
  - `POST /api/record/stop`
  - `GET /api/record/status`
  - `GET /api/record/latest/image`
  - `POST /api/record/analyze-latest`（本地 OWLv2，按需）
- `/observe` 页面：
  - “开始连续拍图/停止连续拍图”；
  - 显示最新录制帧；
  - “识别最新帧”只对最新帧跑本地检测，不自动调用云端。
- 采集与推理分离：录制循环不调用模型，不会被 OWLv2 阻塞。

## 实测

- 真实 ESP32，2s 间隔：7 秒录制 **4–5 帧**，失败 0；
- 网页启动/停止/最新帧显示正常，无 console error；
- “识别最新帧”：本地 8 个检测，写入正常 capture；
- 全量测试 **261 passed**。

## 边界

- 没有独立推理 worker 队列；`analyze-latest` 还是同步请求，但**不再阻塞录制**。
- 录制源与“立即抓拍”同时使用同一 ESP32 可能冲突；建议二选一。
- ESP32 800×600、约 40–60KB/帧；1 帧/2 秒约 2GB/天，必须有保留上限。
- 没有视频流；ESP32 只有静态 JPEG。USB 摄像头可高频抓拍，但存储更大。
- 云端 VLM 仍只由“立即抓拍”手动触发，不在录制循环里调用。

## 后续

1. 独立推理 worker + 队列深度 1（最新帧覆盖旧帧）；
2. 事件触发（图像差异/质量变化）而不是固定间隔；
3. 录制保留策略 UI/磁盘配额；
4. USB 摄像头 1080p 录制与降采样推理；
5. 录制帧选择/回看/删除。
