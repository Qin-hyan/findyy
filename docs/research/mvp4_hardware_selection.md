# Findy MVP4 硬件选型调研报告（边缘侧：取代「树莓派 + USB 摄像头」）

> 报告类型：硬件选型调研（结论用于后续拍板，不直接采购）
> 编制：DSH（Findy 后端研发负责人）
> 日期：2026-12-16（Asia/Shanghai）
> 分支：`feature/mvp4-hardware-selection`
> 数据来源：每条价格/规格结论均标注来源 URL；无法核实的一律标 `NOT VERIFIED`，禁止编造。
> 约束来源：项目负责人逐项确认（替换范围=两条路线都评估后拍板；6 项约束全选；3 项痛点全选）。

---

## 0. 结论摘要（先看这里）

1. **痛点定位**：当前主线的「树莓派 5 + AI Kit + USB 摄像头」在**软件生态与采集稳定性**上最痛——Hailo-8L NPU 驱动未装、设备未启用（仓库 `findy_r1_hardware_probe_report.md` §4 实测），USB 摄像头不指定 `MJPG` 就掉到 5fps（同 §3.1），CSI 摄像头未识别（同 §3.2）。这些**不是硬件本身跑不动，而是驱动/接线/配置的工程摩擦**。
2. **推荐排序（供拍板）**：
   - **首选：保留 Pi 5 + 更换官方 CSI 摄像头（Camera Module 3，IMX708，自动对焦）**。改动最小、与现有 `findy/edge` 代码兼容，直接解决「USB 摄像头不稳」与「CSI 未识别」两个痛点，成本约 $25，无需换主机。
   - **次选：NVIDIA Jetson Orin Nano Super（$249 / 67 TOPS）**。若确认要**端侧跑比现模型更重的本地推理**（隐私 YOLO 单帧 676ms 是当前瓶颈），生态与算力远超 Pi 5，是「整平台替换」的最强候选。
   - **国产 NPU 板（RK3588 / RK3576）**：价格/供货本土化最好、算力 6 TOPS，但 **RKNN 工具链与既有 YOLO/ONNX 管线迁移成本高**，量化精度有已知坑（详见 §4.1、§4.3），仅当「国产化/供货」权重压倒性优先时才推荐。
   - **x86 迷你主机（N100/N150）**：生态最通用、无 NPU 拖累，但**本地 AI 算力最弱**、需配 USB/CSI 相机重走采集适配，与 Findy 的「本地检测」目标适配度最低，不推荐作为首选项。
3. **关键事实**：Raspberry Pi 全系因内存涨价**正在涨价**（8GB +$30，16GB +$60，见 §5.1），这是「成本敏感」约束下需要纳入决策的现实变量；但即便涨价，Pi 5 + CSI 摄像头仍是四条路线里总成本最低、迁移成本最小的。

---

## 1. 背景与现状（来自仓库内部实测，非外部推断）

现状与痛点均有仓库文档支撑：

| 现状 | 结论 | 出处 |
|---|---|---|
| 硬件主线 = Pi 5 8GB + AI Kit（Hailo-8L）+ CSI NoIR V2 / 1080P USB | 2026-11-27 决策 | `docs/long_term_roadmap.md` §6 |
| USB 相机可 1080p30，但**必须显式 FOURCC=MJPG**，否则 YUYV 只有 5fps | 代码缺口 | `findy_r1_hardware_probe_report.md` §3.1 |
| CSI 相机（IMX219 NoIR V2）实测 `No cameras available!` 未识别 | 需重插排线/转接 | 同上 §3.2 |
| Hailo-8L NPU 硬件在位（`lspci` 可见），但**驱动未装、`/dev/hailo*` 不存在、设备未启用** | 当前不可用 | 同上 §4 |
| 隐私 YOLO ONNX 在 Pi CPU 上**单帧 676ms** | 每帧隐私处理昂贵 | 同上 §11.3 |
| 存储为 SD 卡 `mmcblk0` | 长期运行建议换 SSD | 同上 §2 |
| 本地识别只跑 5 类 YOLOX-nano，钥匙等小目标置信度低 | 模型能力有限 | `findy_edge_production_baseline.md` §5 |

**推论**：MVP4 的硬件决策，本质是两个独立问题——①「采集」稳定可靠（换摄像头）；②「本地推理」要不要升级、要不要真正用上 NPU（换主机 / 换平台）。这两件事可以解耦评估。

---

## 2. 选型约束与含义

| # | 约束 | 本项目含义 |
|---|---|---|
| C1 | 本地 AI 推理算力（NPU/GPU） | 决定隐私 YOLO / 本地检测能否从 CPU 676ms/帧降到实时或近实时 |
| C2 | 开发与生态成熟度 | Python/OpenCV/libcamera 或 CUDA/RKNN 的文档、示例、社区、迁移成本 |
| C3 | 国内可采购/供货稳定 | 京东/淘宝现货、官方/授权渠道、保修、下单到货周期 |
| C4 | 稳定/独立运行（7×24） | 无 fan 或可散热、断电自恢复、Pi 必须独立于 Windows 桌面端运行 |
| C5 | 功耗/体积（小、省电、可贴桌面） | 无风扇优先、整机功耗越低越好 |
| C6 | 成本（预算敏感） | 主机 + 摄像头总价，含涨价因素 |

痛点 P1=AI Kit 驱动/生态繁琐；P2=USB 摄像头不稳/画质不可控；P3=成本/供货/体积。

---

## 3. 候选方案总览

| 路线 | 核心组件 | 本地 AI 算力 | 大致成本（参考） | 结论 |
|---|---|---|---|---|
| A. 保留 Pi5 + 换 CSI 相机 | Pi 5 8GB（已有）+ Camera Module 3 (IMX708) | 沿用 CPU（676ms/帧）；AI Kit 仍待驱动 | 摄像头约 $25 | ✅ 首选（改动最小） |
| B. Jetson Orin Nano Super | 整机 $249 | 67 TOPS（稀疏）/ 40 TOPS+ | 约 $249 + 相机 | ✅ 次选（整平台替换） |
| C. 国产 NPU 板（RK3588/RK3576） | Rock 5T / Orange Pi 5 系列等 | 6 TOPS INT8 | 板卡约 ¥650–¥2500 | ⚠️ 视国产化权重 |
| D. x86 迷你主机（N100/N150） | 无风扇 mini PC + USB/CSI 相机 | 无 NPU（CPU 推理） | 约 ¥700–¥3000 + 相机 | ❌ 不推荐首选 |

---

## 4. 候选逐条分析

### 4.1 路线 A：保留 Pi 5 + 更换官方 CSI 摄像头

**方案**：不换主机，把不稳定的 USB 摄像头与未识别的 NoIR V2 换成 **Raspberry Pi Camera Module 3**（Sony IMX708，12MP，相位对焦），走 Pi 5 原生 CSI-2 接口。

**摄像头关键规格（官方）**：
- 传感器 Sony IMX708，4608×2592 / 11.9MP，像素 1.4μm，传感器对角线 7.4mm，集成 IR 滤镜（NoIR 版无）；
- **相位检测自动对焦**，最近对焦约 10cm，F1.8，标准 66° / 广角 120° 两种视场角；
- 由 libcamera / Picamera2 / rpicam-apps 原生支持。
- 来源：[Raspberry Pi 官方 Camera Module 3 文档](https://www.raspberrypi.com/documentation/accessories/camera-module-3.html)、[官方产品页（$25 起）](https://www.raspberrypi.com/products/camera-module-3/)。

**与你已确认痛点的对应**：
- P2（USB 不稳）：CSI-2 原生、libcamera 链路，规避 USB UVC 的 MJPG/YUYV 帧率坑（`findy_r1_hardware_probe_report.md` §3.1）。
- P1（AI Kit 驱动繁琐）：**仍需解决**——但 MVP4 若定位「先用 CPU + 换稳的采集」，则 NPU 驱动可推迟。
- P3（成本）：仅约 $25–$35 增购，复用现有 Pi 5 8GB，总成本最低。

**NOT VERIFIED**：
- 「IMX708 在 Findy 现有 `findy/edge/sources.py::V4L2Source` 下能否直接用」——现代码走 OpenCV `VideoCapture`，而 CSI/libcamera 通常走 Picamera2 或 `rpicam-apps`，需要新增采集适配（`docs/design/camera_source_adapter.md` §限制 已声明 UVC 依赖 OpenCV）。这是本路线唯一确定性改动点。

### 4.2 路线 B：NVIDIA Jetson Orin Nano Super（整平台替换）

**方案**：换掉 Pi，用 Jetson Orin Nano Super 开发者套件作为边缘主机 + 摄像头（官方 IMX 或 USB UVC）。

**关键规格（官方 NVIDIA）**：
- AI 算力最高 **67 TOPS**（最低 40 TOPS 以上），内存带宽 102 GB/s，CPU 频率 1.7 GHz；
- 价格 **$249**；NVIDIA CUDA / TensorRT 软件栈，铺盖「生成式 AI」与小模型生态。
- 来源：[NVIDIA Jetson Orin Nano Super 开发套件（官方）](https://www.nvidia.com/zh-tw/autonomous-machines/embedded-systems/jetson-orin/nano-super-developer-kit/)。

**与约束对应**：
- C1（本地算力）：**最强**，隐私 YOLO / 更重本地 VLM 都可端侧跑，直接消除 676ms/帧瓶颈。
- C2（生态）：CUDA/TensorRT 成熟，PyTorch/TensorRT 部署文档全。
- C5（功耗）：可调功耗档（7W/15W 等，见 [NVIDIA 功耗模式文档](https://docs.nvidia.com/jetson/archives/r35.7.0/DeveloperGuide/SD/PlatformPowerAndPerformance/JetsonOrinNanoSeriesJetsonOrinNxSeriesAndJetsonAgxOrinSeries.html)）。
- C6（成本）：$249 约合人民币更高，且需另配电源/存储/相机，总价远超 Pi 5 + CSI。

**与痛点对应**：P1 消除（无 Hailo 驱动问题，是 NVIDIA 一体栈）；P2 取决于所选相机。

**NOT VERIFIED**：
- 国内京东现货价（多个第三方店标「¥3??9」需登录查看，无法确认到手价）；来源是[JD 商品页（第三方自营旗舰）](https://item.m.jd.com/product/100071242242.html)，价格被遮挡，视为未核实。

### 4.3 路线 C：国产 NPU 板（RK3588 / RK3576）

**方案**：用瑞芯微 RK3588（或更低功耗 RK3576）单板替代 Pi，配 MIPI CSI 摄像头。

**关键规格**：
- RK3588：8nm，4×Cortex-A76@2.4GHz + 4×A55@1.8GHz，内置 NPU 支持 INT4/8/16、FP16，**算力 6 TOPS**，Mali-G610 GPU。来源：[Orange Pi 5 Plus 官方参数页](http://www.orangepi.cn/html/hardWare/computerAndMicrocontrollers/parameter/Orange-Pi-5-plus-v2.1.html)。
- RK3576：4×A72@2.2GHz + 4×A53 + M0，内置 **6 TOPS NPU**、16M ISP；创龙 SBC-TL3576 工业单板机支持 2×MIPI CSI、千兆网、NVMe，热设计规格书齐全。来源：[创龙 SBC-TL3576 规格书（PDF）](https://www.tronlong.com/download/.../SBC-TL3576...)。

**价格（渠道价，随时间/渠道波动，供参考）**：
- Radxa ROCK 5T（RK3588，双 2.5G）：4GB 646.99 元起（[IT之家 2025-02 报道](https://www.163.com/dy/article/JO2CDJRO0511B8LM.html)）。
- Orange Pi 5 Max / 5 Plus 淘宝价约 ¥1600–¥2700 区间（[阿里国际站/淘宝](https://www.alibaba.com/...)），报价区间大，需按 SKU 询价。
- 创龙 RK3576 工业板未公开零售价（`NOT VERIFIED`）。

**与约束对应**：
- C1：6 TOPS 优于 Pi 纯 CPU，但**远低于** Jetson 67 TOPS。
- C3（国产/供货）：本土化与供货最好，这是它唯一的压倒性优势。
- C2（生态）：**RKNN 工具链**需 `rknn-toolkit2`（PC 端转换）+ `rknn-toolkit2-lite`（板端推理）；有官方 YOLOv8 部署示例（[Radxa 文档](https://github.com/radxa-docs/docs/blob/.../_rknn-toolkit-lite2-yolov8.mdx)、[Firefly RKNN2 文档](https://github.com/Firefly-docs/ai-docs/...)）。但 Findy 现有 `.onnx`（隐私 YOLO、YOLOX-nano）**不是 `.rknn`**，需重新走算子兼容性验证。

**关键风险（有论文依据，非杜撰）**：
- RK3588 NPU 部署 YOLOv8n 存在**量化精度下降**问题，主因 SiLU 激活长尾分布 + C2f 多分支结构；需改进 PTQ（[IEEE: Improved Post-Training Quantization Deployment of YOLOv8n on RK3588 NPU](https://ieeexplore.ieee.org/document/11794706)）。
- 意味着「把现有模型搬上 RKNN 就能 6 TOPS 实时跑」不能想当然，需实测 `mAP` 掉点是否可接受（`NOT VERIFIED`，未在 Findy 数据集上测）。

### 4.4 路线 D：x86 迷你主机（Intel N100/N150）

**方案**：无风扇 x86 mini PC + USB/CSI 相机，跑标准 Python/OpenCV/ONNX。

**关键规格/价格**：
- MeLE Cyber X1（N150，无风扇，约 10W，16GB LPDDR5）：欧盟约 €299.99（[notebookcheck](https://www.notebookcheck-cn.com/MeLE-Cyber-X1-mini-PC.1104845.0.html)）。
- 淘宝 N100/N150 工控/迷你主机报价 ¥649–¥4000 区间，跨度极大（[淘宝列表页](https://www.taobao.com/list/...)），仅作参考，非官方。

**与约束对应**：
- C1：**无 NPU，本地 AI 算力最弱**（若需加速需另配外接加速卡，回到 P1 痛点）。
- C2：生态最通用（x86 Linux），但相机采集仍要重走适配。
- C5：无风扇约 8–15W，体积比 SBC 大。

**结论**：与「本地检测、功耗体积、成本」三项约束适配度最差，不推荐。

---

## 5. 需纳入决策的现实变量

### 5.1 Raspberry Pi 消费级涨价（不影响「保留 Pi」的相对优势，但影响心理账）

- 官方于 2025-12-01 及 **2026-02 再次全线涨价**：2GB +$10、4GB +$15、8GB +$30、16GB +$60；1GB 维持 $45；Pi 5 顶配被媒体标到最高 $205。官方归因于 LPDDR4/LPDDR5 内存涨价。
- 来源：[Raspberry Pi 官方公告 More memory-driven price rises](https://www.raspberrypi.com/news/more-memory-driven-price-rises/)、[notebookcheck 报道](https://www.notebookcheck.net/Raspberry-Pi-5-now-costs-up-to-205-due-to-RAM-crisis.1218213.0.html)。

**含义**：你**已经持有** Pi 5 8GB，涨价不影响存量硬件；反而让「保留 Pi」方案在成本上更划算（不用再买新主机）。若考虑「再采购一台 Pi」则成本已上升。

### 5.2 已有 AI Kit（Hailo-8L）其实是「未启用」而非「不能用」

- Hailo-8L：**13 TOPS**、典型功耗 **1.5W**、无需外置 DRAM。来源：[Hailo-8L 产品简介（官方 PDF）](https://hailo.ai/wp-content/uploads/2023/10/Hailo-8L-Product-Brief-Rev1.1.pdf)、[Hailo 中文产品页](https://hailo.ai/zh-hans/products/ai-accelerators/hailo-8l-ai-accelerator-for-ai-light-applications/)。
- 仓库实测：PCIe 上设备在位，但驱动未装、未启用（`findy_r1_hardware_probe_report.md` §4）。

**含义**：若 MVP4 希望「真正用上 NPU 加速」，**先把 Hailo-8L 驱动装上**（13 TOPS/1.5W）可能是比换 Jetson 性价比更高的第一步；但 Hailo 工具链同样有迁移成本（把 `.onnx` 转 Hailo HEF），且你已把「AI Kit 驱动繁琐」列为痛点之一。这是一个「把已有资产启用」还是「放弃换平台」的决策岔路，建议拍板时明确。

---

## 6. 横向对比（六约束 + 三痛点）

> 打分：●●● 最优 / ●● 中 / ● 弱 / — 不适用。仅为可读性相对比较，非量化实测（实测缺失项见 §8）。

| 维度 | A. Pi5+CSI | B. Jetson Orin Nano Super | C. RK3588/RK3576 | D. N100/N150 |
|---|---|---|---|---|
| C1 本地算力 | ●（CPU 676ms/帧；AI Kit 待驱动） | ●●●（67 TOPS） | ●●（6 TOPS） | ●（无 NPU） |
| C2 生态成熟度 | ●●●（libcamera/Picamera2，改动小） | ●●●（CUDA/TensorRT） | ●●（RKNN 需迁移+量化坑） | ●●●（x86 通用） |
| C3 国内供货 | ●●●（官方/渠道齐全） | ●●（第三方有，价不透明） | ●●●（本土化最好） | ●●●（渠道多） |
| C4 稳定独立运行 | ●●●（已跑通采集闭环） | ●●（需重部署） | ●●（工业板可选） | ●●（需重部署） |
| C5 功耗/体积 | ●●●（体积最小） | ●●（6–15W 可调，体积偏大） | ●●● | ●●（无风扇 8–15W，体积偏大） |
| C6 总成本 | ●●●（仅 +$25 相机） | ●（$249+ 整套） | ●●（¥650–2500） | ●●（¥700–3000+） |
| P1 生态摩擦 | ●（AI Kit 待驱动，否则无 NPU） | ●●●（消除） | ●●（RKNN 有坑） | ●●（无 NPU 拖累，但采集重做） |
| P2 采集稳定 | ●●●（CSI 原生，消除 USB 坑） | ●● | ●●●（MIPI CSI） | ●●（重走 UVC） |
| P3 成本/体积 | ●●● | ● | ●● | ●● |

---

## 7. 推荐与理由

1. **MVP4 主推「A：保留 Pi 5 + Camera Module 3 (IMX708)」**：直接在已跑通的采集闭环上，用官方 CSI 相机消除「USB 不稳」和「NoIR V2 未识别」两大现实痛点；成本仅约 $25；复刻仓库已有 `findy_r1_hardware_probe_report.md` §11 的部署路径，风险可控。**唯一硬改动**是给 `findy/edge` 增加 CSI/libcamera（Picamera2 或 rpicam-apps）采集适配。
2. **整平台替换的首选候选是「B：Jetson Orin Nano Super」**：只有当你确认 MVP4 要「端侧跑比现在更重的本地推理（不止 5 类 YOLOX-nano，而是隐私大模型或本地 VLM）」时，才值得花 $249+ 换平台；它在算力/生态上是四者独一档。
3. **C（RK3588）仅在「国产化/供货」被设为压倒性约束时才优先**，并且必须先做现有 `.onnx` 转 RKNN 的量化掉点实测，不能假设 6 TOPS 能无痛跑现有模型。
4. **D（x86 N100/N150）不推荐**作为 MVP4 首选，与本地算力/体积两项约束冲突最大。

**一个建议提前做的小实验（省大钱）**：先把手里 Hailo-8L 驱动装通，用 `hailortcli` 确认是 13 TOPS 还是 26 TOPS（仓库 §4 已留了该判定缺口），再决定是否需要花 $249 换 Jetson。这将直接检验「痛点 P1 是否真的无解」。

---

## 8. NOT VERIFIED / 待实测清单

| # | 未核实项 | 影响 |
|---|---|---|
| N1 | Jetson Orin Nano Super 国内京东现货到手价（商品页价格被遮挡） | 影响 C6 成本判断 |
| N2 | 创龙 RK3576 工业板零售价 | 同上 |
| N3 | RK3588 上跑 Findy 现有隐私 YOLO / YOLOX-nano 的 RKNN 量化掉点 | 影响路线 C 可行性 |
| N4 | Camera Module 3 在 Findy 现有 `sources.py` 的接入方式 | 路线 A 的确定性改动点 |
| N5 | Hailo-8L 实际型号（13 vs 26 TOPS）与驱动装通后的真实加速比 | 影响「是否换 Jetson」决策 |
| N6 | 各路线满载功耗的真实实测值（本文功耗数字均来自官方/媒体口径，未在 Findy 场景实测） | 影响 C5 |

---

## 9. 数据来源清单（本报告全部外部事实出处）

| 事实 | 来源 URL | 类型 |
|---|---|---|
| Pi 全线涨价 +$10/+$15/+$30/+$60 | https://www.raspberrypi.com/news/more-memory-driven-price-rises/ | 官方 |
| Pi 5 顶配最高 $205 | https://www.notebookcheck.net/Raspberry-Pi-5-now-costs-up-to-205-due-to-RAM-crisis.1218213.0.html | 媒体 |
| Jetson Orin Nano Super $249 / 67 TOPS / 102GB/s | https://www.nvidia.com/zh-tw/autonomous-machines/embedded-systems/jetson-orin/nano-super-developer-kit/ | 官方 |
| Jetson 功耗模式（7W/15W 等） | https://docs.nvidia.com/jetson/archives/r35.7.0/.../JetsonOrinNanoSeriesJetsonOrinNxSeriesAndJetsonAgxOrinSeries.html | 官方 |
| RK3588 6 TOPS / 8 核规格 | http://www.orangepi.cn/html/hardWare/computerAndMicrocontrollers/parameter/Orange-Pi-5-plus-v2.1.html | 官方（香橙派） |
| RK3576 6 TOPS 工业板规格 | https://www.tronlong.com/.../SBC-TL3576...（创龙规格书 PDF） | 官方（创龙） |
| ROCK 5T 646.99 元起 | https://www.163.com/dy/article/JO2CDJRO0511B8LM.html | 媒体（IT之家） |
| RKNN YOLOv8 部署流程 | https://github.com/radxa-docs/docs/.../_rknn-toolkit-lite2-yolov8.mdx | 官方（Radxa） |
| RKNN2 工具链说明 | https://github.com/Firefly-docs/ai-docs/.../rknn2.md | 官方（Firefly） |
| RK3588 YOLOv8n 量化精度下降 | https://ieeexplore.ieee.org/document/11794706 | 论文 |
| Camera Module 3 (IMX708) 规格 | https://www.raspberrypi.com/documentation/accessories/camera-module-3.html、https://www.raspberrypi.com/products/camera-module-3/ | 官方 |
| Camera Module 3 各 SKU 参考价（$25 起） | 同上产品页 | 官方 |
| IMX219 ~$15 / IMX477 ~$50 / IMX708 部分 $25.6–$35 | https://www.tme.eu/...（TME 目录） | 渠道 |
| Global Shutter IMX296 ~$68.58 / ¥413.5 | https://www.digikey.cn/zh/products/detail/raspberry-pi/SC0715/17877577 | 渠道（DigiKey） |
| Hailo-8L 13 TOPS / 1.5W | https://hailo.ai/wp-content/uploads/2023/10/Hailo-8L-Product-Brief-Rev1.1.pdf | 官方 |
| N150 mini PC（MeLE Cyber X1）约 €299.99 | https://www.notebookcheck-cn.com/MeLE-Cyber-X1-mini-PC.1104845.0.html | 媒体 |
| N100/N150 淘宝参考价区间 | https://www.taobao.com/list/... | 渠道（淘宝宝贝列表） |

> 渠道价/媒体价随日期与库存波动，仅作决策参考，最终以采购时官方/渠道实时报价为准；本文不构成采购承诺，采购仍须负责人明确授权。

---

## 10. 下一步（待拍板后执行）

1. **等负责人拍板路线**（A / B / C / D 或「先做 §7 的 Hailo 小实验再定」）。
2. 拍板后：更新 `docs/long_term_roadmap.md` §6 硬件路线、`docs/architecture/` 相关目标架构文档，并落到对应 `findy/edge` 采集适配改动。
3. 本报告将作为飞书知识库「MVP4 准备」阶段的进度存档（追加，不覆盖历史）。