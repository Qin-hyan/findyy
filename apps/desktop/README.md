# Findy 桌面端（Tauri 2）

把树莓派上的 Findy 网页装进一个独立窗口：有托盘、单实例、可开机自启，**前端零改动**。

## 它是什么 / 不是什么

| 是 | 不是 |
|---|---|
| 一个 WebView 外壳，窗口加载 `http://<Pi>:8765/` | 不做采集、不做 CV、不做 VLM |
| 托盘菜单（打开 / 浏览器打开 / 重新连接 / 退出） | 不持有数据副本 |
| 单实例（重复启动只聚焦已有窗口） | 不是 Pi 的替代品 |

关闭窗口 = 缩到托盘，不退出；退出请用托盘菜单的「退出」。

## 运行前提

1. 树莓派上的 Findy 服务已启动（默认 `8765` 端口）；
2. 电脑与树莓派在同一网络；
3. 系统已安装 WebView2（Windows 11 自带；Win10 可能需要安装 Evergreen 运行时）。

## 连接方式（自动优先，尽量不用你动手）

启动后按以下顺序自动尝试，**找到即记住并打开**：

1. 命令行参数 / 环境变量 `FINDY_PI_URL`
2. 上次成功的地址（`%APPDATA%\Findy\config.json`）
3. mDNS 名称 `findy.local:8765`（Pi 侧装了 avahi 时有效）
4. 本机 `127.0.0.1:8765`
5. **自动扫描本机所在网段**（/24 的 8765 端口，逐个请求 `/api/health`）

都没找到时，窗口显示连接页：可手动输入地址（只需一次，之后自动记住）、
点「重新扫描」，并且**每 6 秒自动重试**——树莓派一上线就自动连上。

也可以强制指定：

```powershell
$env:FINDY_PI_URL = "http://10.0.0.244:8765"
.\findy-desktop.exe
```

## 开发与构建

```powershell
cd apps/desktop
npm install            # 安装 @tauri-apps/cli
npm run dev            # 开发模式（热加载 Rust 改动需重启）
npm run build          # 产出安装包（NSIS，安装到当前用户）
```

构建产物：`apps/desktop/src-tauri/target/release/bundle/nsis/Findy_0.1.0_x64-setup.exe`

## 工具链要求（Windows）

| 组件 | 本机状态 |
|---|---|
| Rust（`x86_64-pc-windows-gnu`） | 已安装（rustup，per-user） |
| MinGW-w64（提供 `dlltool`） | 见 `docs/architecture/findy_desktop_client_status.md` |
| Node / npm | 已安装 |
| WebView2 | 运行期需要 |

> 也可以改用 MSVC 工具链（需要 Visual Studio Build Tools，约 2–4 GB，需管理员权限）。

## 目录

```
apps/desktop/
├─ package.json            # 只含 @tauri-apps/cli
├─ web-shell/index.html    # 加载中/连不上时的提示页（不是主界面）
└─ src-tauri/
   ├─ Cargo.toml
   ├─ build.rs
   ├─ tauri.conf.json      # 窗口/打包/图标配置
   ├─ icons/               # 由 web/public 的 App 图标生成
   └─ src/main.rs          # 窗口、托盘、单实例、地址解析
```