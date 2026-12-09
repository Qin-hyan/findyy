# 真实 ESP32 联调记录（2026-11-17）

- 设备：ESP32-S3-EYE v2.2 + OV2640，USB Serial/JTAG `COM10`
- 固件：先发现设备运行 `wakenet_realtime`（语音唤醒，无摄像头/Wi‑Fi/HTTP）；经用户授权后烧录
  `D:\Findy-Firmware\build\findy-m1-camera.bin`（960,032 B，`Hash of data verified`）。
  烧录后启动：OV2640 PID=0x26/VER=0x42，SVGA 800×600，JPEG q10，NTP 同步，HTTP 80。
- 设备 IP/MAC：只在本地记录；本文档与仓库证据已脱敏为 `<device-ip>` / `E0:72:A1:AF:**:**`。
- 采集链路：本机 `findy serve` 使用 `capture.source=esp32`（临时配置，未改仓库默认 replay），
  真实设备 `POST /api/capture` → `GET /api/photo?seq=N` → 本地质量检测/OWLv2/DINOv2 → SQLite → 网页。
- 原始图像/截图包含私人桌面与人物，仅保存在本机 `.tmp_store/real_device/`、`.tmp_store/real_esp32/data/`，
  **未提交仓库、未上传云端或第三方**。

## 真实结果（PASS，有 DB/网页证据）

| 项目 | 结果 |
|---|---|
| 真机抓拍 | 3 次（seq 1–3），`source_kind=esp32`，时间同步 |
| 检测 | 26 个检测（3 帧；最新帧 10 个检测），OWLv2 本地 CPU |
| 物品档案 | 13 个 tracks |
| 身份关联 | 12 matched / 13 new / 1 ambiguous（pending） |
| 待确认 | 1 条：手表，best 0.7398 / second 0.5362 / margin 0.2036，未强行合并 |
| 网页 | `/observe` 显示“真实设备采集 · ESP32-S3-EYE”“ESP32 真机”，10 个检测框与待确认提示 |
| 质量 | 最新帧过曝 10.3%、亮度 86.9、清晰度 832.9，`usable=true`，有质量提示 |

证据（脱敏元数据）：`docs/evidence/real_device_20261117.json`。
浏览器截图（私密，未提交）：`.tmp_store/real_device/observe_after.png`、`items_real.png`。

## 已知缺陷（FAIL 范畴，未修复）

1. **同一物品重复建档仍未解决**：3 帧 26 次检测产生 13 个档案；手表、鼠标、钥匙等小物品/位置变化时新建
   （例如红色手表出现两个 track，鼠标出现两个 track）。大物品（手机、笔记本、两把键盘）可稳定 matched。
2. 小物品检测置信度低（钥匙 0.20，手表 0.33–0.38），区域/颜色先验导致同类不同物品分数接近。
3. 过曝环境降低外观区分度；尚未做真实 GT，Precision/Recall/Recall@1 仍 **NOT VERIFIED**。

## 本轮新增：疑似重复审计（只提示，不自动合并）

用真实 DB 运行 `findy.duplicates.find_duplicate_candidates`，得到 3 对候选：
键盘 5/7（0.6062，medium）、鼠标 11/8（0.5877，medium）、手表 9/2（0.5345，low）。
证据 `docs/evidence/real_duplicates_20261117.json`；用户可在物品库“疑似重复档案”面板确认合并，
合并走既有 `/api/tracks/merge`。浏览器隔离验收 48/48 PASS。

## 未验证

- 长时间稳定运行、断网重连、设备重启后的 seq/身份连续性（本轮只 ~3 分钟）。
- 云端同步真实链路（本轮 `cloud.enabled=false`）。
- 真机取景长期固定、遮挡/夜间/同款多件等场景。
- 身份匹配精度（无人工 GT；只有 matched/pending 行为证据）。

## 小目标保护（2026-11-17 01:00，已用真机验证）

- 新增 `matching.small_object_area_ratio=0.02` + `small_object_uncertain_threshold=0.50`：
  小面积目标本会 new、best_score ≥0.50 时改判灰区挂起（不新建档案、不自动合并）。
- 第 5 次真机抓拍（7 个检测）：**4 matched / 2 ambiguous / 1 new**；手表、耳机进入 pending，
  不再新建手表/钥匙档案。仍有一件“黑色手机”新建（track 21，0.668），属于类别外观差异，
  留给用户确认/合并。tracks 20→21，pending 2→4。
- 这是真实设备验证，不是回放；但仍无人工 GT，无法给出 duplicate rate 的统计置信度。

## 稳定性 / 重启（2026-11-17 01:05，短时）

- 采集/传输 soak（短）：**8/8 成功，0 错误**，seq 6→13 单调；端到端中位 **1.02 s**，最大 4.03 s；
  默认**不保存图像**（隐私）。
- 采集/传输 soak（约 10 分钟）：**20/20 成功，0 错误**，seq 4→24 单调（设备内部跳过 seq 9，未导致失败），
  中位 **1.32 s**，最大 **4.21 s**；仍不保存图像。见 `docs/evidence/esp32_soak_20261117.json`。
- 硬复位（esptool 触发 RTS reset）：设备自动重启，17 s 后 `/api/status` 显示 Wi‑Fi 已连接（RSSI −29），
  `captures` 计数器归零；重启后抓拍 **2/2 成功**，seq 从 **1** 重新开始。说明固件开机自启动正常，
  但 **seq 会复位**（服务端不能把 seq 当全局唯一键）。
- 重启后再次跑 pipeline：4 次抓拍共 40 检测 / 20 tracks；最新帧 6 matched / 7 new / 1 ambiguous；
  大物品（鼠标、键盘、笔记本）仍能匹配，小物品（手表、钥匙、钱包）继续新建。
- **长稳 30–60 分钟、Wi‑Fi 断开/恢复、云端链路仍未验证**。

## 复现

```powershell
# soak（不保存图像，避免私人画面落盘）
.\.venv314\Scripts\python.exe -X utf8 tools\esp32_soak.py --url http://<device-ip> --cycles 8 --interval 15
# 硬复位后检查
esptool.py -p COM10 chip_id
```

## 真机取景说明

- 第一次抓拍（00:35:36）大部分为暗背景，仅左下角有物品；第二次（00:36:04）已对准桌面。
  原始照片含私人桌面/人物，只保存在本机 `.tmp_store/device_check/`，未提交、未上传。

## 复现（旧小节保留）

```powershell
# 设备在线后（IP 会变；用 /api/status 的 wifi.ip 或串口日志确认）
.\.venv314\Scripts\python.exe -m findy --config .tmp_store\real_esp32.yaml capture
# 或启动真实源服务：
.\.venv314\Scripts\python.exe -m findy --config .tmp_store\real_esp32.yaml serve --port 8766
```
