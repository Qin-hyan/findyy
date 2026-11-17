# Android 真机采集验收（2026-11-17）

- 设备：**HONOR HJC-AN90**，Android **10**（SDK 29），USB ADB；序列号不记录。
- 方式：系统后置相机拍摄；仅拉取**本次新生成的一张**照片上传；未浏览相册/文件，未安装 App/未 Root。
- 后端：本机 Findy（临时数据目录），`POST /api/observe`，`source_type=android`。
- 证据：`docs/evidence/android_real_20261117.json`（脱敏元数据；原始照片/截图只在本机 `.tmp_store/android_device/`，未提交、未上传）。

## 结果（PASS，真实设备）

| 验收项 | 状态 | 证据 |
|---|---|---|
| 真机拍摄 | PASS | 后置相机，照片 **2064×4608**，2,896,242 B，拍摄时间 2026-11-17 15:07:17 |
| 真机上传 | PASS | `POST /api/observe` 成功，进入统一处理链路 |
| `source_type` | PASS | `captures.source_kind=android`，`device_id=HONOR-HJC-AN90-real` |
| `capture_time` | PASS | UTC `2026-11-17T07:07:17Z`，本地 `2026-11-17 15:07:17`，`time_synced=1` |
| 图像质量 | PASS | 亮度 74.44、过曝 1.92%、清晰度 130.47、`usable=true`（无过曝 flag） |
| 检测链路 | PASS | 8 个检测：笔/笔记本/耳机/钥匙/钱包/键盘×2/鼠标；检测 8.08s，embed 0.62s，总 9.70s（CPU） |
| 手机页面加载 | PASS | `/mobile` 真机加载；`adb reverse` 到 127.0.0.1；安全上下文；时钟差 0 秒 |
| 设备登记 | PASS | `/api/devices` 出现真实 device_id（本地清单，非认证） |
| 暂停/恢复 | PASS | 真机点击“暂停采集”→ 上传禁用；再点“恢复采集”→ 恢复（截图本机） |
| 不影响日常使用 | 设计满足 | 未装 App/未 Root/未恢复出厂；长期使用影响 NOT VERIFIED |
| 后台/定时采集 | NOT VERIFIED | 浏览器前台方案，不伪造后台 |

## 诚实边界

- 真实上传走统一 `/api/observe` 字段（与页面相同的 `source_type/device_id/captured_at_*`），**不是**在真机上点击页面“上传到 Findy”按钮；页面按钮的上传链路已在模拟手机浏览器 19/19 验收。
- ESP32 vs Android **同条件对照 NOT VERIFIED**：拍摄时 ESP32 离线/不可达，且两者机位、角度不同；不能因为手机像素高就判定识别更好。
- 手机 Wi-Fi 与电脑不在同一子网（手机 172.29.12.106，电脑 10.14.162.130），因此真机页面通过 `adb reverse tcp:8766 tcp:8766` + `http://127.0.0.1:8766/mobile` 访问；这要求 USB 连接，不等于无线可用。
- 前置相机实际分辨率、相机传感器型号、真实低光/遮挡表现未验证。
