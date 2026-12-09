# 树莓派启动失败 / SD 卡损坏的排查与恢复

> 背景（2026-12-08）：Pi 重新上电后**红灯与绿灯都常亮**，热点里看不到它，ARP 也没有它的 MAC。
> 绿灯不闪说明系统没有进入正常运行（正常运行时因为持续写图，绿灯会不规则闪烁）。

## 1. 先判灯：30 秒定性

| 红灯（PWR） | 绿灯（ACT） | 含义 | 先做什么 |
|---|---|---|---|
| 稳定常亮 | **不规则闪烁** | 系统在跑 | 网络问题，看第 3 节 |
| 稳定常亮 | **常亮不闪** | 启动卡住（SD / 文件系统 / 内核） | 第 2 节 |
| 闪烁/不稳 | 任意 | **供电不足**（低于 5V/3A） | 换官方电源或 5V/3A+ 线 |
| 不亮 | 不亮 | 没通电 | 检查插头、开关 |

## 2. 启动卡住的排查顺序（由易到难）

1. **换电源**：树莓派 5 建议官方 27W（5V/5A）或至少 5V/3A；
   USB-C 线不好、头功率虚标都会导致"能亮灯但起不来"。
2. **重插 SD 卡**：断电 → 取出 → 用橡皮擦一下金手指 → 插到底。
3. **接 HDMI 看启动日志**：能直接看到是"卡在 fsck / 找不到分区 / 内核 panic"。
4. **换一张卡试**：用 Raspberry Pi Imager 烧一个新的 Raspberry Pi OS 64-bit；
   如果新卡能起，说明旧卡坏了（数据恢复见第 4 节）。

写图量大（我们每天约 0.5–1GB 全帧写盘）确实会加速 SD 卡磨损；
长期跑建议换 **USB SSD 启动** 或至少用高质量 A1/A2 卡。

## 3. 能开机但连不上热点

1. 手机热点确认：SSID/密码是否变过、是否开了"客户端隔离"、是否为 5GHz-only；
2. 若 Pi 有显示器/键盘，直接执行：
   ```bash
   nmcli device status
   nmcli device wifi list
   nmcli device wifi connect "mobile-hotspot" password "你的密码"
   ```
3. 无显示器时，用第 5 节的"兜底热点"方案（需先跑过安装脚本）。

## 4. 从坏卡里抢救数据（DB + 图片）

**重要：先不要格式化那张卡。**

三种方式，按可行性：

1. **PC 装 WSL 后挂载**（Windows 11）：
   ```powershell
   wsl --install          # 若未安装，需要重启一次
   wsl --mount --bare \\.\PHYSICALDRIVE2   # 换成读卡器对应的磁盘号
   # 进入 WSL 后 mount /dev/sdX2 /mnt 然后复制 data/
   ```
2. **另一张 SD + USB 读卡器**：用新系统启动 Pi，插上旧卡读卡器，
   ```bash
   sudo mount /dev/sda2 /mnt
   cp -a /mnt/home/findy/findy/data /home/findy/findy/data-old
   ```
3. **第三方只读工具**（Windows 安装 "Linux Reader" 之类）：只读挂载 ext4，
   把 `home/findy/findy/data/findy.sqlite` 和 `data/images/` 拷出来。

需要抢救的核心就两样：`data/findy.sqlite`（记忆索引）和 `data/images/`（证据图/回忆帧）。

## 5. 重新装系统后的最快恢复

1. 用 **Raspberry Pi Imager** 烧 64-bit Bookworm；
   在 Imager 的"设置"里预填 Wi-Fi（SSID/密码）和 SSH——这样第一次开机就能直接连上，
   **以后换网络则靠 `/setup` 页面，不用再烧卡**。
2. 把仓库同步到 Pi（PC 上执行，scp 子系统若不可用就用 tar 管道）：
   ```powershell
   tar -czf findy.tar.gz --exclude=__pycache__ findy web tools config docs
   ssh findy@<pi-ip> "cd ~/findy && tar -xzf -" < findy.tar.gz
   ```
3. 在 Pi 上：
   ```bash
   sudo bash ~/findy/tools/pi_provision_fresh.sh --backup /path/to/findy-xxxx.sqlite
   ```
   它会装依赖、建 venv、装 systemd、配网络与兜底热点。
4. 验证：
   ```bash
   systemctl status findy --no-pager | head -5
   curl -s http://127.0.0.1:8765/api/health
   curl -s http://127.0.0.1:8765/api/v2/diagnostics
   ```

## 6. 长期建议（避免再坏一次）

| 项 | 建议 |
|---|---|
| 电源 | 官方 27W，别用杂牌 |
| 存储 | USB SSD 启动，或 A2 高质量卡；定期把 `data/backups/` 拷到 PC |
| 写盘量 | 保留天数可降到 7 天；或把抓拍间隔从 2 分钟调到 5–10 分钟（识别仍 10 分钟一次） |
| 散热 | 加散热片/风扇（连续跑实测 75–78°C） |
| 备份 | 在 PC 上定时拉 `data/backups/*.sqlite`（几 MB，很轻） |
| 监控 | 回来看 `tools/morning_check.ps1` 或 `/api/v2/diagnostics` 的 verdict |

## 7. 本次结论（待用户确认）

- 红灯常亮 + 绿灯常亮 → **启动卡住**，不是网络配置问题；
- 优先排查：电源 → SD 卡重插 → HDMI 启动日志 → 换卡；
- 数据大概率还能从旧卡读出（第 4 节），不必慌。
## 8. 2026-12-09 追加：手机热点变成 WPA3 导致连不上

现象：Pi 绿灯正常闪烁（系统在跑），但热点里看不到、电脑 ARP 也没有它；热点密码未改。

电脑侧 `netsh wlan show interfaces` 显示：

```
SSID           : mobile-hotspot
Channel        : 1（2.4GHz, 802.11n）
Authentication : WPA3-Personal
Cipher         : CCMP
```

结论：**手机热点被切成了 WPA3-Personal**。Pi 5 的无线模块在 Raspberry Pi OS 上对
mobile-hotspot 这种 WPA3（可能强制 PMF）兼容不稳定，表现为"密码没变、昨天能连、今天连不上"。

处理：
1. 手机热点安全模式改成 **WPA2-Personal**（SSID 与密码保持不变，否则 Pi 存的老配置会失效）；
2. 或另找一台手机开**同名同密码**的 WPA2 热点，让 Pi 连上；
3. 等 Pi 连上后，在系统里把它升级到能兼容 WPA2/WPA3（安装最新固件、NetworkManager 配置）。

## 9. 电脑网口直连（无路由器、无 Wi-Fi 时的最后手段）

`tools/pc_share_internet_to_pi.ps1`（管理员 PowerShell）：

- 把电脑 Wi-Fi 通过 ICS 共享给以太网口；
- 树莓派从 DHCP 拿到 `192.168.137.x`；
- 脚本自动扫描 22 端口，打印 SSH 地址与网页地址；
- `-Disable` 恢复共享。

前置：一根普通网线（Pi 网口 ↔ 电脑网口）。这是目前成本最低的"物理直连"方式
（Pi 5 不支持 USB 设备模式，Micro-USB 数据线不可用）。