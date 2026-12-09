#!/usr/bin/env bash
# 树莓派一次性联网能力安装（不需要重烧系统）
#
# 做的事：
#   1. 确认 NetworkManager 可用（Raspberry Pi OS Bookworm 默认自带）；
#   2. 创建"兜底热点" Findy-Setup：所有已保存 Wi-Fi 都连不上时自动开热点，
#      手机连上 → 打开 http://10.42.0.1:8765/setup → 选家里 Wi-Fi 填密码即可；
#   3. 给 findy 用户加最小 sudoers 规则（只允许 nmcli），让网页里的配置功能可用；
#   4. （可选）--with-tailscale：安装 Tailscale，实现"异地打开电脑也能看 Pi"。
#
# 用法（在树莓派上，用有 sudo 的账号跑一次）：
#   sudo bash tools/pi_network_setup.sh
#   sudo bash tools/pi_network_setup.sh --with-tailscale
#
# 结束后：
#   * 现在：`nmcli device wifi list` 能看到附近网络；用 /setup 页面连接即可；
#   * 换地方：Pi 按 autoconnect-priority 自动挑已知网络，都不行就开 Findy-Setup。

set -euo pipefail

WANT_TAILSCALE=0
for arg in "$@"; do
  case "$arg" in
    --with-tailscale) WANT_TAILSCALE=1 ;;
    -h|--help)
      sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "未知参数：$arg"; exit 1 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 sudo 运行：sudo bash $0 ${*:-}" >&2
  exit 1
fi

AP_NAME="Findy-Setup"
AP_SSID="Findy-Setup"
AP_PASSWORD="findy12345"

echo "== 1/5 检查 NetworkManager =="
if ! command -v nmcli >/dev/null 2>&1; then
  echo "!! 没有 nmcli。Raspberry Pi OS Bookworm 默认带 NetworkManager；"
  echo "   如果你的系统用 dhcpcd/wpa_supplicant，请先切换到 NetworkManager："
  echo "   sudo apt install -y network-manager && sudo systemctl disable --now dhcpcd"
  exit 1
fi
systemctl enable --now NetworkManager >/dev/null 2>&1 || true
echo "   nmcli: $(nmcli -g VERSION general 2>/dev/null || echo ok)"

echo "== 2/5 创建兜底热点 $AP_SSID =="
if nmcli -t -f NAME connection show | grep -qx "$AP_NAME"; then
  echo "   已存在，跳过"
else
  nmcli connection add type wifi ifname wlan0 con-name "$AP_NAME" \
    autoconnect yes connection.autoconnect-priority -10 \
    ssid "$AP_SSID" 802-11-wireless.mode ap 802-11-wireless.band bg \
    ipv4.method shared wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$AP_PASSWORD" >/dev/null
  echo "   已创建：SSID=$AP_SSID 密码=$AP_PASSWORD（只在没有已知网络时启用）"
fi

echo "== 3/5 给 findy 用户加最小 sudoers 规则（仅 nmcli）=="
SUDOERS_FILE="/etc/sudoers.d/findy-nmcli"
cat > "$SUDOERS_FILE" <<'EOF'
# Findy 网页里的 Wi-Fi 配置需要 NetworkManager 权限；只放开 nmcli，其他一律不动
findy ALL=(root) NOPASSWD: /usr/bin/nmcli, /usr/sbin/nmcli
EOF
chmod 440 "$SUDOERS_FILE"
visudo -c -f "$SUDOERS_FILE" >/dev/null
echo "   写入 $SUDOERS_FILE"

echo "== 4/5 提高当前 Wi-Fi 的自动连接优先级 =="
CURRENT=$(nmcli -t -f NAME,TYPE connection show --active | grep ':802-11-wireless$' | head -1 | cut -d: -f1 || true)
if [ -n "${CURRENT:-}" ]; then
  nmcli connection modify "$CURRENT" connection.autoconnect-priority 50 >/dev/null || true
  echo "   当前网络「$CURRENT」优先级设为 50（高于兜底热点）"
else
  echo "   当前没有活动的 Wi-Fi 连接，跳过"
fi

echo "== 5/5 Tailscale（异地访问）=="
if [ "$WANT_TAILSCALE" -eq 1 ]; then
  if command -v tailscale >/dev/null 2>&1; then
    echo "   已安装：$(tailscale version | head -1)"
  else
    echo "   安装 Tailscale…"
    curl -fsSL https://tailscale.com/install.sh | sh || {
      echo "!! 安装失败（可能网络受限）。可稍后重试：curl -fsSL https://tailscale.com/install.sh | sh"
    }
  fi
  if command -v tailscale >/dev/null 2>&1; then
    echo "   下一步（需要你登录一次）：sudo tailscale up"
    echo "   登录后本机名形如 $(hostname)，电脑装上 Tailscale 后可直接访问 http://$(hostname):8765"
  fi
else
  echo "   跳过（需要异地访问时加 --with-tailscale）"
fi

echo
echo "完成。现在可以："
echo "  1) 手机连 $AP_SSID（密码 $AP_PASSWORD）→ 打开 http://10.42.0.1:8765/setup 配置家里 Wi-Fi"
echo "  2) 或直接浏览器打开 http://<本机IP>:8765/setup 配置"
echo "  3) 换地方时 Pi 会自动按优先级连已知网络；都连不上会自己开 $AP_SSID"