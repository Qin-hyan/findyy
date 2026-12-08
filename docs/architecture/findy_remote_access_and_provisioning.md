# 联网与远程访问（不用重烧系统）

> 目标（用户 2026-12-08 提出）：
> 1. 树莓派换地方能自己连上可用 Wi-Fi（像手机一样记住多张）；
> 2. 不认识的网络下也能配置，不必重新烧卡；
> 3. 人在另一个网络，打开电脑仍能看到 Pi 在持续记录。

## 0. 先讲清楚约束

树莓派**没有内置 4G**，也不会"主动找到你"。它只能：
- 连上某个 Wi-Fi / 有线网络；
- 或被你的设备直连（它自己开热点）。

所以"在另一个网络看到它"必须有**一条通路**，常见三种：

| 通路 | 需要什么 | 适用 |
|---|---|---|
| 同一个 Wi-Fi | 无 | 只有同网段才能看到，异地不行 |
| 树莓派开热点，设备连它 | 无 | 人在 Pi 附近（2–10 米） |
| **组网隧道（Tailscale / ZeroTier）** | 双方各装一次，各自联网 | **异地看 Pi 的正确做法** |
| 公网服务器 + 反向隧道 | 一台有公网 IP 的服务器 | 有 VPS 时可用，成本高 |

## 1. 多网络 + AP 兜底（已实现）

### 1.1 Pi 侧

`tools/pi_network_setup.sh`（在 Pi 上 sudo 跑一次）：

1. 检查 NetworkManager（Bookworm 默认自带）；
2. 创建**兜底热点** `Findy-Setup`（密码 `findy12345`，优先级 -10）：
   只有所有已保存网络都连不上时才启用；
3. 给 `findy` 用户加最小 sudoers 规则（仅允许 `nmcli`）；
4. 把当前 Wi-Fi 的 `autoconnect-priority` 提到 50；
5. 可选 `--with-tailscale` 安装 Tailscale。

之后：连过的 Wi-Fi 都会保存（优先级高者优先），换地方自动挑；
全都不认识 → 自己开 `Findy-Setup`。

### 1.2 现场配置（手机即可）

```
手机连 Wi-Fi：Findy-Setup（密码 findy12345）
打开：http://10.42.0.1:8765/setup
→ 扫描 → 选家里 Wi-Fi → 填密码 → 连接
```

页面通过 `nmcli` 保存并连接，**不需要重烧系统**，也不需要键盘显示器。

后端模块 `findy/netcfg.py`（全部命令可单测替换）：
`wifi_scan()` / `saved_wifi()` / `connect_wifi()` / `ensure_ap_fallback()` / `network_status()`；
接口：`GET /api/v2/net/status`、`GET /api/v2/net/wifi`、
`POST /api/v2/net/wifi/connect`、`POST /api/v2/net/ap-fallback`。

### 1.3 校园网/酒店网提示

需要网页认证（captive portal）的网络，Pi 连上后不会自动登录；
那类网络建议直接用手机热点或家里 Wi-Fi，或用 Tailscale（只要 Pi 能出网即可）。

## 2. 异地访问（推荐 Tailscale）

### 2.1 一次性安装

```bash
# 在 Pi 上（有网时）
sudo bash tools/pi_network_setup.sh --with-tailscale
sudo tailscale up            # 会打印一个链接，浏览器打开登录
```

```powershell
# 在 Windows 电脑上
winget install Tailscale.Tailscale
# 登录同一个账号
```

登录后 Pi 会得到稳定名字（MagicDNS），例如 `findy-pi`，
电脑在任何网络都能访问 `http://findy-pi:8765`。

### 2.2 桌面端已支持

`apps/desktop` 的候选地址顺序新增：
`findy-pi` → `findy-pi.local` → `findy.local` → `127.0.0.1` → 网段扫描，
因此装了 Tailscale 后**打开应用会自动连上**，不用手输地址。

也可以用环境变量强制指定：`FINDY_PI_URL=http://findy-pi:8765`。

## 3. 断网时会不会丢数据

不会。采集、隐私、落盘、变化检测全在本地：
- 断网期间抓拍与位置记录继续，语义识别排队；
- 网络恢复后 `retry` 每 5 分钟补 3 帧识别（可调）；
- `GET /api/v2/diagnostics` 可看最近 24h 有没有断档。

## 4. 当前状态与待办（2026-12-08）

| 项 | 状态 |
|---|---|
| `netcfg` 模块 + `/setup` 页面 + API | 已实现（单测 9 例），**未在真机验证**（Pi 目前不在可达网络） |
| 一次性安装脚本 | 已写好，**待在有网时执行** |
| 桌面端远程候选地址 | 已实现（cargo test 8 例通过） |
| Tailscale 安装 | 待用户登录一次（需要账号，属用户操作） |

### 为什么现在看不到 Pi

当前电脑在 `10.100.41.129`（新网络），Pi 没有连到这个网络，全网段扫描也没有 8765；
说明 Pi 现在**不在任何已知 Wi-Fi**（或在不同网段且无隧道）。
Pi 仍在本地持续采集与记录，联网后 `retry` 会把断网期间的帧补识别。

### 恢复可达的三条路（按可行性排序）

1. **Pi 能连到你现在所在的网络**（手机热点同名/同密码，或把 Pi 带过来）；
2. **Pi 开了 `Findy-Setup` 热点**：手机连它 → `/setup` 配网（需先跑过安装脚本）；
3. 有网时先装 Tailscale，之后无论在哪都能直接看。

### 引导问题（鸡生蛋）

安装脚本只能在 Pi 有网/可达时执行。若 Pi 现在完全离线，需要一次物理接近：
- 用手机开一个**和之前 mobile-hotspot 热点同名同密码**的热点（Pi 会自动连上），或
- Pi 接网线，或
- 把 Pi 带到有网的地方。

之后配好家庭 Wi-Fi + Tailscale，就再也不需要物理接近。