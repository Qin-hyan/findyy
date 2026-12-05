#!/usr/bin/env bash
# 树莓派联网便利化脚本（可选，但强烈建议跑一次）
#
# 做的事：
#   1. 把主机名设为 findy → 客户端可用 http://findy.local:8765 直接找到，不依赖 IP
#   2. 装 avahi-daemon（提供 .local 域名解析）
#   3. 打印当前 IP / 网卡 / 服务状态，便于排查"连不上"
#
# 用法（在树莓派上）：
#   chmod +x tools/pi_network_setup.sh
#   sudo ./tools/pi_network_setup.sh
#
# 不做的事：不改静态 IP（不同路由器/热点差异太大，静默改可能把设备改下线）。
# 现在的自动扫描已经能应付 IP 变化，mDNS 只是让连接更快、更稳。

set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 sudo 运行：sudo $0" >&2
  exit 1
fi

echo "== 1/4 设置主机名 findy =="
if command -v hostnamectl >/dev/null 2>&1; then
  hostnamectl set-hostname findy
  # 让 127.0.1.1 与主机名一致，避免 sudo 解析变慢
  if grep -q '^127\.0\.1\.1' /etc/hosts; then
    sed -i 's/^127\.0\.1\.1.*/127.0.1.1\tfindy/' /etc/hosts
  else
    printf '127.0.1.1\tfindy\n' >> /etc/hosts
  fi
  echo "   主机名 -> findy"
else
  echo "   跳过：没有 hostnamectl"
fi

echo "== 2/4 安装并启用 avahi（.local 域名）=="
if ! dpkg -s avahi-daemon >/dev/null 2>&1; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq avahi-daemon
fi
systemctl enable avahi-daemon >/dev/null 2>&1 || true
systemctl restart avahi-daemon
echo "   avahi 状态：$(systemctl is-active avahi-daemon || true)"

echo "== 3/4 当前网络 =="
ip -4 addr show | awk '/inet / {print "   地址 " $2 "  网卡 " $NF}'
echo "   默认路由：$(ip route | awk '/default/ {print $3; exit}')"
echo "   Wi-Fi：$(iwgetid -r 2>/dev/null || echo '未连接或无 iwgetid')"

echo "== 4/4 Findy 服务检查 =="
if systemctl list-units --type=service --all 2>/dev/null | grep -q 'findy'; then
  systemctl list-units --type=service --all | grep findy || true
else
  echo "   没有找到 findy 的 systemd 服务（可能是手动启动的 python）"
fi
if command -v curl >/dev/null 2>&1; then
  if curl -fsS --max-time 3 http://127.0.0.1:8765/api/health >/dev/null 2>&1; then
    echo "   本机 8765 健康检查：通过"
  else
    echo "   本机 8765 健康检查：失败（Findy 没在跑？）"
  fi
fi

echo
echo "完成。现在客户端应能用以下任一方式找到它："
echo "  http://findy.local:8765"
echo "  http://$(hostname -I | awk '{print $1}'):8765"
echo
echo "若客户端仍找不到，通常是路由器/热点开了「客户端隔离（AP 隔离）」。"