# 应用端（桌面客户端）现状与路径

> 日期：2026-12-05
> 一句话：**目前只有设计文档，没有壳代码；但今天就能"安装成桌面应用"（PWA），不需要装任何工具链。**

---

## 1. 现状核对（可验证）

| 项 | 实际情况 |
|---|---|
| 前端形态 | 纯静态页面（`web/*.html` + `web/static/app.js`），由 Pi/本机的 FastAPI 提供 |
| 桌面壳（Tauri/Electron） | **不存在**：仓库里没有 `src-tauri/`、没有 `Cargo.toml`、没有任何 `.rs` |
| 本机工具链 | Node v24 ✅ / npm 11 ✅ / **Rust 未安装** ❌ |
| 设计文档 | `docs/architecture/pi5_desktop_target_architecture.md`：Tauri 2 方案 A（窗口直连 Pi 的 Web UI） |
| 计划状态 | R6 未开始（依赖 R1，可与 R3/R4 并行） |

结论：**"从网页端改到应用端"这件事本身还没动工**，之前做的一直是网页端 + 后端能力。

## 2. 今天就能用：PWA（安装为桌面应用）

Web 端本来就带了 `manifest.webmanifest`（`display: standalone`），但缺 Service Worker，
部分浏览器因此不弹"安装"入口。本轮补齐：

| 文件 | 作用 |
|---|---|
| `web/public/sw.js` | 极简 Service Worker：页面网络优先、断网回退外壳；静态资源缓存优先；**`/api/*` 一律不缓存**（数据绝不来自缓存） |
| `findy/api.py` `/sw.js` | 从根路径提供，带 `Service-Worker-Allowed: /`，作用域覆盖全站 |
| `web/static/app.js` | 注册 SW（失败静默，不影响任何原功能） |

**用法**：在 Edge/Chrome 打开 Findy 地址 → 地址栏右侧「安装应用」→ 得到一个独立窗口的 Findy（无地址栏）。

> 这不是 Tauri：没有托盘、没有开机自启、没有系统通知、没有自动更新。它是"今天能用的最小桌面形态"。

## 3. 真正的桌面端（Tauri）还差什么

| 步骤 | 前提 | 工作量（估） |
|---|---|---|
| 1. 安装 Rust 工具链（rustup + MSVC Build Tools） | 需用户授权安装（约 1–2 GB） | 0.5 天 |
| 2. 建 `src-tauri/` 壳：窗口直连 `http://<pi>:8765`，托盘、单实例 | 上一步 | 1–2 天 |
| 3. 开机自启、系统通知、断网提示 | 上一步 | 1 天 |
| 4. 打包安装程序（NSIS/MSI）与签名 | 证书（可选） | 0.5–1 天 |

## 4. 建议顺序

1. **先用 PWA**（已完成）：验证"独立窗口 + 日常使用"是否满足需求；
2. 如果 PWA 够用，Tauri 可以降级为"以后再说"，把时间投到 R3 真实识别验收与 R4 身份；
3. 如果确实需要托盘/自启/通知，再装 Rust 做 Tauri —— 届时前端零改动（方案 A 的核心优点）。

## 5. 未验证

| 项 | 状态 |
|---|---|
| 在本机 Windows 上真的点"安装应用" | `NOT VERIFIED`（需要人工点一次；我无法代替） |
| 断网时外壳回退是否正常 | `NOT VERIFIED`（需实际断网） |
| 在 Pi 上通过局域网安装 | `NOT VERIFIED`（Pi 当前不在同一网络） |
| Tauri 打包 | `NOT VERIFIED`（无 Rust） |
---

## 6. Tauri 实现进展（2026-12-05 晚）

### 6.1 工具链（已装好，可复现）

| 组件 | 版本/位置 | 说明 |
|---|---|---|
| Rust | 1.100.1，`stable-x86_64-pc-windows-gnu` | rustup per-user 安装，**无需管理员** |
| MinGW-w64 | WinLibs 16.2.0（UCRT, POSIX） | 提供 `dlltool.exe`（GNU 工具链链接必需） |
| Node / npm | v24 / 11 | 用 npmmirror 安装 `@tauri-apps/cli` 2.13 |
| NSIS | 3.13 | 官方下载走 GitHub 超时；已改用镜像预置到 `%LOCALAPPDATA%\tauri\NSIS` |

> 没有装 Visual Studio Build Tools（约 2–4 GB、需管理员）。GNU 工具链可用，
> 唯一副作用是链接时告警 `.rsrc merge failure: multiple non-default manifests`
> （Tauri 清单与资源清单合并冲突，暂未影响产物）。

### 6.2 产出（可核验）

| 产物 | 路径 | 大小 |
|---|---|---|
| 可执行文件（release） | `apps/desktop/src-tauri/target/release/findy-desktop.exe` | 约 12 MB |
| **安装包（NSIS，当前用户）** | `apps/desktop/src-tauri/target/release/bundle/nsis/Findy_0.1.0_x64-setup.exe` | **1.25 MB** |

### 6.3 已验证 / 未验证

| 项 | 结果 |
|---|---|
| `cargo build`（debug） | ✅ 通过 |
| `tauri build`（release + NSIS 打包） | ✅ 通过（`exit=0`，产出安装包） |
| 程序启动 | ⚠️ **本执行环境无法验证**：WebView2 需要命名管道，而 agent 沙箱禁用命名管道，启动即 `os error 5 拒绝访问`。这不是代码问题（去掉全部插件后同样失败） |
| 双击安装/运行 | `NOT VERIFIED`（需用户在桌面会话说一次） |
| 托盘 / 单实例 / 缩托盘 | `NOT VERIFIED`（同上） |
| 连接真实 Pi | `NOT VERIFIED` |

### 6.4 用户验收步骤

1. 运行 `Findy_0.1.0_x64-setup.exe`（安装到当前用户，无需管理员）；
2. 若树莓派地址不是 `127.0.0.1:8765`，先设环境变量：
   `setx FINDY_PI_URL "http://10.0.0.244:8765"`，再启动 Findy；
3. 检查：窗口打开、无地址栏、关闭后托盘图标仍在、右键托盘有「打开/浏览器打开/重新连接/退出」；
4. 再次启动安装的 Findy，应只聚焦已有窗口（单实例）。

### 6.5 已知限制

| 限制 | 说明 |
|---|---|
| 没有自动更新 | 需手动换安装包 |
| 没有系统通知 | 变化事件的通知还没接（Pi 端也还没有推送通道） |
| 没有地址输入界面 | 改地址目前靠环境变量；后续可加设置页 |
| 图标为品牌图标缩放 | 未做多尺寸精细适配 |
---

## 7. 首次运行被 SmartScreen 拦截（2026-12-05 实测）

用户双击安装包后出现 Windows 的红色对话框：「Windows 已保护你的电脑 / Microsoft Defender
SmartScreen 阻止了无法识别的应用启动」。

### 7.1 原因（已核对，不是文件损坏）

| 检查 | 结果 |
|---|---|
| 数字签名 | `NotSigned`（没有代码签名证书） |
| 是否从网络下载（MOTW） | 否，只有 `:$DATA` 流（本地构建） |
| 文件大小 / 哈希 | 1.25 MB / `63AAD473…66AB8D` |

SmartScreen 对**未签名且没有下载量声誉**的新程序一律拦；与文件是否被篡改无关。
`Unblock-File` 解决不了（没有 MOTW），也不该靠关掉 Defender 来解决。

### 7.2 处理方式

**短期（推荐）**：点「更多信息」→「仍要运行」。只需这一次。

**免安装替代**：`dist/findy-desktop-portable.zip`（含 `Findy.exe`、`启动 Findy.cmd`、`使用说明.txt`）。
首次运行仍会弹同样的提示，但不需要安装，删掉文件夹即卸载。

**长期（要花钱）**：购买代码签名证书（OV 约 ¥1000–3000/年，EV 更贵）后签名，
或通过 Microsoft Store 分发。自签名证书**无效**（根不受信任，仍会拦）。

### 7.3 便携版说明

| 项 | 说明 |
|---|---|
| 组成 | `Findy.exe`（3.35 MB，release/strip/LTO）+ 启动脚本 + 使用说明 |
| 地址 | 启动脚本默认 `127.0.0.1:8765`，可传参或改脚本里的 `FINDY_PI_URL` |
| 卸载 | 直接删除文件夹 |
| 配置 | 无外部配置；地址来自环境变量或命令行参数 |
---

## 8. 安装报错 "Error writing temporary file"（2026-12-05 实测）

### 8.1 现象

在 SmartScreen 上点「更多信息 → 仍要运行」后，NSIS 安装器弹出：

> NSIS Error — Error writing temporary file. Make sure your temp folder is valid.

### 8.2 排查结果

| 检查 | 结果 |
|---|---|
| `%TEMP%` | `C:\Users\<user>\AppData\Local\Temp`，存在 |
| 用户写权限 | `<user>:(I)(F)`，实测可写入 |
| 磁盘空间 | 120.9 GB 可用 |
| 安装包完整性 | 1.25 MB，SHA-256 `63AAD473…66AB8D`，与构建产物一致 |
| **静默安装实测** | 把安装包复制到短路径 `D:\findy-setup.exe` 后执行 `/S`，**exit=0，安装成功** |

结论：**安装包本身没问题**。交互运行时失败，最可能是 SmartScreen「仍要运行」这条路径下
解压到临时目录被拦（Defender 对刚被放行的未签名程序常做二次扫描），与路径长度、TEMP 权限无关。

### 8.3 可行的安装方式（按推荐顺序）

1. **直接用已经装好的**：本次已静默安装到 `%LOCALAPPDATA%\Findy`，桌面与开始菜单都有快捷方式；
2. 自己重装：把安装包**复制到桌面等短路径**再双击（避免长路径 + 临时目录组合问题）；
3. 静默安装：`Findy_0.1.0_x64-setup.exe /S`；
4. 免安装：`dist/findy-desktop-portable.zip`。

### 8.4 本次安装结果（可核验）

| 项 | 值 |
|---|---|
| 程序目录 | `C:\Users\<user>\AppData\Local\Findy` |
| 主程序 | `findy-desktop.exe`（3.35 MB） |
| 卸载程序 | `uninstall.exe` |
| WebView2 加载器 | `WebView2Loader.dll` |
| 快捷方式 | 桌面 `Findy.lnk`、开始菜单 `Programs\Findy.lnk` |
| 卸载注册项 | `HKCU\...\Uninstall` → DisplayName `Findy` 0.1.0 |

> 启动验证仍需用户在桌面会话完成（本执行环境禁用命名管道，WebView2 无法初始化）。
---

## 9. 连接自动化（2026-12-05 晚，修 bug + 重做）

### 9.1 发现并修复的 bug

用户首次运行桌面端，窗口显示的是打包的「正在连接 Findy」占位页 —— 说明**根本没去加载 Pi 地址**。

原因：`tauri.conf.json` 里预声明了 `app.windows[0]`，Tauri 启动时先按配置建好这个窗口
（加载 `frontendDist` 占位页），随后 `setup` 里 `get_webview_window("main")` 拿到的是这个
已存在的窗口，只做了 `show()`，**从未导航到外链**。

修复：`app.windows` 置空，窗口统一在 `setup` 里创建（先加载连接页，再按探测结果导航）。

### 9.2 连接策略（尽量不用人工）

| 顺序 | 候选 |
|---|---|
| 1 | 命令行参数 / `FINDY_PI_URL` |
| 2 | 上次成功地址（`%APPDATA%\Findy\config.json`） |
| 3 | mDNS `findy.local:8765` |
| 4 | 本机 `127.0.0.1:8765` |
| 5 | **并发扫描本机所在 /24 网段的 8765 端口**，请求 `/api/health` 判定 |

找到即写入配置并导航；找不到则显示连接页：手动输入（一次即记住）、「重新扫描」、
**每 6 秒自动重试**。托盘菜单也加了「重新扫描并连接」。

### 9.3 验证

| 项 | 结果 |
|---|---|
| Rust 单测 | ✅ 5 例通过（normalize、probe 200/404/端口关闭、候选列表） |
| release 构建 + NSIS 打包 | ✅ exit=0 |
| 静默安装到本机 | ✅ `%LOCALAPPDATA%\Findy\findy-desktop.exe`（3.42 MB，SHA-256 前缀 `4A3147452E6B17B8`） |
| 实机自动发现 | `NOT VERIFIED`：Pi 当前不在同一网络（扫描 10.0.0.0/24 仅见网关），无法端到端验证 |
| 手动输入地址 | `NOT VERIFIED`（需桌面会话点击） |

### 9.4 Pi 侧建议（下次联网时做）

1. 装 avahi：`sudo apt install avahi-daemon`，并把主机名设为 `findy`，
   客户端就能靠 `findy.local` 直接找到，不依赖网段扫描；
2. 固定 IP 或用路由器 DHCP 保留，避免地址漂移。
---

## 10. 地址自动发现（2026-12-07）

### 10.1 问题

树莓派换热点后 IP 变了（10.0.0.244 → 10.0.0.244），桌面端保存的旧地址失效，
用户每次都要手输；`findy.local` 解析失败（avahi 未装，Windows 侧 mDNS 不可靠）。

### 10.2 方案：局域网广播 + 主动探测

Pi 侧 `findy/net_announce.py`：
- 每 5 秒向 255.255.255.255:47823 广播
  `{"app":"findy","url":"http://<ip>:8765","host":"findy-pi",...}`；
- 同端口监听桌面端探测包 `FINDY_DISCOVER?`，收到即单播回复。

桌面端（Rust）：
- 启动即监听 47823，并先广播 10 次探测包；
- 收到 Findy 广播 → 保存地址并导航，连上后停止监听；
- 仍保留原来的"扫描本网段 8765"作为兜底（TCP 出站，不受 UDP 防火墙影响）。

### 10.3 验证

| 项 | 结果 |
|---|---|
| Pi 广播 | ✅ `sent` 持续增长；PC 侧 UDP 抓包收到 `{"app":"findy","url":"http://10.0.0.244:8765",...}` |
| 桌面端解析 | ✅ cargo test 8 例（含接受 Findy 包/拒绝其他包/拒绝空 url） |
| 实机自动连接 | ✅ VERIFIED（2026-12-07 02:00，见 §10.4 日志） |

### 10.4 实机验证日志（%APPDATA%\Findy\desktop.log）

```
[app 启动]
[广播监听线程启动] [已绑定广播端口 47823]
[快速候选探测结果: None]              ← 旧地址已清空，按预期没有候选
[扫描网段: [[172,30,232], [10,204,94]]]  ← 修复前只会扫 172.30（VPN），永远找不到 Pi
[扫描结果: Some("http://10.0.0.244:8765")]  ← 有界并发扫描 1 秒命中
[收到广播 10.0.0.244:47823 -> http://10.0.0.244:8765]
[探测=true 导航=true]
```

随后 `netstat` 显示桌面端与 Pi 两条 ESTABLISHED 连接，配置写入
`last_url=http://10.0.0.244:8765`。**用户全程未输入任何地址。**

### 10.5 修掉的两个根因

1. `spawn_beacon_listener` 只在源码里定义、**从未被调用** → 广播监听压根没启动；
2. `local_prefixes()` 用 UDP connect 只拿到默认路由网卡。本机有 VPN 虚拟网卡
   （172.30.x）时默认路由指向它，真实 Wi-Fi 网段（10.204.x）被漏掉 → 扫描永远扫不到 Pi。

修复：启动时真正调用监听线程；改用**隐藏的 ipconfig**（CREATE_NO_WINDOW，不弹黑窗）
枚举全部网卡；扫描改为**有界并发**（64 线程）并按 192.168/10.x 优先排序，
避免 500+ 线程同时 connect 把探测打爆（实测从 13 秒降到 3.3 秒，常见情况 1 秒内命中）。
新增 `%APPDATA%\Findy\desktop.log` 日志，便于远程排查（GUI 无控制台）。