# Findy 现场检查一页纸：长稳 + 人工 GT

> 目的：用最少操作定位 ESP32 30 分钟 FAIL 的原因，并产出可用的 GT。
> 只改硬件/网络和数据集，不改代码；每步只勾选实际情况，不猜。

---

## A. ESP32 长稳现场检查（约 10 分钟）

### A1. 供电
- [ ] 用 **5V/2A 独立电源**（或质量好的 USB 口），不要接劣质 Hub/扩展坞
- [ ] 数据线短且稳定；换一根线再试
- [ ] 断电 10 秒 → 重新上电，确认串口/网页能起来
- [ ] 记录：电源型号/接口、线缆、是否仍失败

### A2. 网络
- [ ] 路由器为 **2.4GHz**（ESP32 不支持 5GHz）
- [ ] 关闭 **AP 隔离/客户端隔离**
- [ ] ESP32 与电脑在同一网段；记录两端 IP
- [ ] 设备离路由器不超过约 5 米、少隔墙

### A3. 现状记录（不改代码）
浏览器打开 `http://<ESP32-IP>/api/status`，记录：
```text
uptime_ms=
wifi.connected=
wifi.disconnect_count=
wifi.last_disconnect_reason=
captures.total / ok / fail=
memory.free_internal=
```
再手动点 5 次抓拍，确认是否立即出现失败。

### A4. 把结果告诉我
- 供电/路由器是否调整、是否仍复现；
- 是否允许我读取 **COM10 串口日志**；
- 是否允许我在必要时**重新烧录固件**（目前未改固件）。

> 我先用 10 分钟短测 → 30 分钟复测；只有真实成功才标 PASS。

---

## B. 人工 GT 标注（约 30–60 分钟）

### B1. 启动本地标注工具
```powershell
cd D:\Findyy
.\.venv314\Scripts\python.exe tools\label_tool.py
```
浏览器打开 `http://127.0.0.1:8777`。工具只读本地图，不上传。

### B2. 标注规则
- [ ] 每张图框出物品；类别从 `config/objects.yaml` 选
- [ ] **同一件实物**跨帧用同一个 `instance_id`（如键盘 A = `kb-a`）
- [ ] `identity_id` 只在确属同一用户长期物品时填；不确定留空
- [ ] 遮挡/光照/距离按实际填；不确定就不要勾 `verified`
- [ ] 不标合成/回放图；不标看不清的物品

### B3. 优先顺序（针对重复建档）
1. 键盘（真实数据出现 4 个档案）
2. 钥匙（4 个档案）
3. 手机（5 个档案）
4. 手表（3 个档案）
5. 其余物品

### B4. 保存与重建
- 每张保存后版本自动递增；**不要手改 manifest**
- 全部完成后运行：
```powershell
.\.venv314\Scripts\python.exe tools\dataset_manifest.py
.\.venv314\Scripts\python.exe tools\eval_dataset.py --check
```
- 目标：至少把现有 **6 张 AI 初标**逐张核对为 `verified`；能到 12 张更好
- 没有 verified GT 时，检测/身份精度只能写 **NOT VERIFIED**

### B5. 可选：把最近真实帧加入数据集
- 如果你同意，我可以把最近 8 帧 ESP32 图加入 `datasets/real_esp32_m1` 并预标；
- 你只需核对预标，不需要自己找文件。

---

## C. 你回复我时只需三行

```text
A 长稳：电源/路由器是否调整= ；是否仍复现= ；允许读串口/烧录= 
B GT：已 verified 张数= ；预计完成时间= 
云端：现在能填 checklist 吗= 
```

完成后我继续：长稳复测 → 重复候选用 GT 校验 → 云端真实链路（若已授权）。
