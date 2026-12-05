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