#!/usr/bin/env bash
# 树莓派重装系统后的一键恢复（把 Findy 跑起来）
#
# 适用：SD 卡损坏/系统崩溃后重新烧了 Raspberry Pi OS（64-bit Bookworm），
#       并且已经把仓库同步到 ~/findy（PC 上用 ssh 管道或 U 盘拷过去）。
#
# 用法（在 Pi 上）：
#   sudo bash ~/findy/tools/pi_provision_fresh.sh
#   sudo bash ~/findy/tools/pi_provision_fresh.sh --backup /path/to/findy-xxxx.sqlite
#
# 做的事：
#   1. apt 安装运行依赖（python3-venv/opencv/ffmpeg/unzip/avahi 等）
#   2. 建 venv 并安装 Python 依赖（requirements.txt 存在时）
#   3. 安装 systemd 服务 findy.service（开机自启、崩溃重启）
#   4. 恢复数据库备份（可选）
#   5. 调用 tools/pi_network_setup.sh 配置多网络 + 兜底热点
#   6. 打印验证结果

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DB=""
WITH_TAILSCALE=0
for ((i=1;i<=$#;i++)); do
  case "${!i}" in
    --backup) j=$((i+1)); BACKUP_DB="${!j}" ;;
    --with-tailscale) WITH_TAILSCALE=1 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 sudo 运行：sudo bash $0" >&2
  exit 1
fi

RUN_USER="${SUDO_USER:-findy}"
echo "== 0/6 检查仓库位置 =="
echo "   仓库：$REPO_DIR（运行用户：$RUN_USER）"
[ -f "$REPO_DIR/findy/__main__.py" ] || { echo "!! 这里不像 Findy 仓库"; exit 1; }

echo "== 1/6 安装系统依赖 =="
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3-venv python3-pip python3-dev build-essential \
  ffmpeg unzip curl ca-certificates avahi-daemon network-manager \
  libgl1 libglib2.0-0 v4l-utils alsa-utils

echo "== 2/6 准备 Python 环境 =="
cd "$REPO_DIR"
if [ ! -d .venv ]; then
  sudo -u "$RUN_USER" python3 -m venv .venv
fi
if [ -f requirements.txt ]; then
  sudo -u "$RUN_USER" .venv/bin/pip install -q --upgrade pip
  sudo -u "$RUN_USER" .venv/bin/pip install -q -r requirements.txt
fi
for pkg in vosk onnxruntime opencv-python-headless; do
  sudo -u "$RUN_USER" .venv/bin/pip install -q "$pkg" || echo "   !! $pkg 安装失败（可稍后重试）"
done

echo "== 3/6 数据目录与配置 =="
mkdir -p "$REPO_DIR/data/images" "$REPO_DIR/data/crops" "$REPO_DIR/data/backups"
chown -R "$RUN_USER:$RUN_USER" "$REPO_DIR/data" || true
if [ ! -f "$REPO_DIR/config/findy.pi.yaml" ] && [ -f "$REPO_DIR/config/findy.pi.example.yaml" ]; then
  cp "$REPO_DIR/config/findy.pi.example.yaml" "$REPO_DIR/config/findy.pi.yaml"
  echo "   已从示例生成 config/findy.pi.yaml（按需改 host/端口/授权项）"
fi

echo "== 4/6 恢复数据库（可选）=="
if [ -n "$BACKUP_DB" ] && [ -f "$BACKUP_DB" ]; then
  cp "$BACKUP_DB" "$REPO_DIR/data/findy.sqlite"
  chown "$RUN_USER:$RUN_USER" "$REPO_DIR/data/findy.sqlite"
  echo "   已恢复：$BACKUP_DB"
else
  echo "   跳过（没有指定 --backup 或文件不存在）"
fi

echo "== 5/6 安装 systemd 服务 =="
cat > /etc/systemd/system/findy.service <<UNIT
[Unit]
Description=Findy 物品记忆服务
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$REPO_DIR
Environment=PYTHONPATH=$REPO_DIR
# —— SD 卡抗损坏加固 ——
# 1) 运行时绝不向 SD 写 .pyc（断电时 pyc 写残是上次崩溃的导火索）
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=PYTHONPYCACHEPREFIX=/tmp/findy-pycache
ExecStart=$REPO_DIR/.venv/bin/python -m findy --config config/findy.pi.yaml serve
Restart=always
RestartSec=5
# 2) 崩溃最多每 120s 重试 5 次，避免"启动即崩"时每 3 秒疯狂刷盘（上次刷到 319 次）
StartLimitIntervalSec=120
StartLimitBurst=5
# 3) 日志进 systemd journal（配 Storage=volatile 即写内存），不再 append 到 SD 卡
StandardOutput=journal
StandardError=journal
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload

# 4) 日志只写内存，不落盘（进一步减少 SD 写放大）
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/findy-volatile.conf <<'JOURNAL'
[Journal]
Storage=volatile
SystemMaxUse=64M
RuntimeMaxUse=48M
JOURNAL

# 5) 根分区挂载加 noatime（读文件不再更新访问时间，减少元数据写）
if grep -q 'mmcblk0p2' /etc/fstab 2>/dev/null && ! grep -q 'noatime' /etc/fstab; then
  sed -i 's/\(\s\)defaults\(\s\)/\1defaults,noatime\2/' /etc/fstab || true
fi

systemctl enable --now findy
systemctl restart systemd-journald || true

echo "== 6/6 网络能力（多 Wi-Fi + 兜底热点）=="
if [ "$WITH_TAILSCALE" -eq 1 ]; then
  bash "$REPO_DIR/tools/pi_network_setup.sh" --with-tailscale
else
  bash "$REPO_DIR/tools/pi_network_setup.sh"
fi

echo
echo "完成。检查："
echo "  systemctl status findy --no-pager | head -5"
echo "  curl -s http://127.0.0.1:8765/api/health"
echo "  浏览器：http://<本机IP>:8765"
echo "  配网页面：http://10.42.0.1:8765/setup（连 Findy-Setup 热点后）"