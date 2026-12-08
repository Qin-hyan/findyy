"""网络配置（像手机一样记住多张 Wi-Fi，不用重烧系统）。

背景
----
用户希望：树莓派换地方时能自己连上可用 Wi-Fi（像手机那样记住多张网卡配置），
并且不认识的网络下也能配置——不必重新烧卡。

做法
----
* 优先用 NetworkManager（Raspberry Pi OS Bookworm 默认自带）：
  - `nmcli` 扫描/连接/保存网络，`autoconnect-priority` 决定多个已知网络的优先顺序；
  - 没有已知网络时，激活一个 **AP 兜底热点**（Findy-Setup），用户用手机/电脑连上去，
    打开 `http://10.42.0.1:8765/setup` 选家里的 Wi-Fi 并填密码；
* 所有命令都包在 `_run()` 里，便于测试时替换；没有 nmcli 时返回明确错误，
  不影响采集/记忆主链路（Pi 断网仍继续工作）。

安全
----
* AP 热点默认带密码（WPA2），只在没有已知网络时启用；
* 连接 Wi-Fi 需要 NetworkManager 权限，安装脚本会为 findy 用户加最小 sudoers 规则。
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

AP_CONNECTION_NAME = "Findy-Setup"
AP_SSID = "Findy-Setup"
AP_PASSWORD = "findy12345"
AP_IP = "10.42.0.1"
DEFAULT_TIMEOUT_S = 25.0


@dataclass
class CommandResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


def _run(args: list[str], *, timeout_s: float = DEFAULT_TIMEOUT_S, use_sudo: bool = False) -> CommandResult:
    """执行命令（可在测试里 monkeypatch）。"""
    if use_sudo:
        args = ["sudo", "-n", *args]
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except FileNotFoundError:
        return CommandResult(False, error=f"命令不存在：{args[0]}")
    except subprocess.TimeoutExpired:
        return CommandResult(False, error=f"命令超时：{' '.join(args[:2])}")
    ok = proc.returncode == 0
    return CommandResult(ok, proc.stdout or "", proc.stderr or "", None if ok else (proc.stderr or "").strip())


def nmcli_available() -> bool:
    return shutil.which("nmcli") is not None


def _split_nmcli_terse(text: str, fields: int) -> list[list[str]]:
    """解析 nmcli -t 输出（冒号分隔，最后一段允许为空）。"""
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(":")
        if len(parts) >= fields:
            rows.append(parts[:fields])
    return rows


def _nmcli(args: list[str], *, timeout_s: float = DEFAULT_TIMEOUT_S) -> CommandResult:
    """调用 nmcli：优先 `sudo -n`（安装脚本已授予最小权限），失败退回普通调用。

    只读命令（扫描/查询）通常不需要 root；连接/建热点需要 NetworkManager 权限。
    """
    result = _run(["nmcli", *args], timeout_s=timeout_s, use_sudo=True)
    if result.error and "sudo" not in (result.error or "").lower():
        # sudo 不可用时仍尝试普通调用（例如本机开发环境）
        pass
    if not result.ok and result.error and "sudo" in (result.error or "").lower():
        return _run(["nmcli", *args], timeout_s=timeout_s)
    return result


def wifi_scan(*, rescan: bool = True) -> list[dict[str, Any]]:
    """扫描附近 Wi-Fi，返回去重后的列表（按信号排序）。"""
    if not nmcli_available():
        raise RuntimeError("没有 NetworkManager（nmcli）")
    args = ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"]
    if rescan:
        _nmcli(["device", "wifi", "rescan"], timeout_s=20)
    result = _nmcli(args[1:], timeout_s=30)
    if not result.ok:
        raise RuntimeError(result.error or "扫描失败")
    seen: dict[str, dict[str, Any]] = {}
    for in_use, ssid, signal, security in _split_nmcli_terse(result.stdout, 4):
        name = ssid.strip()
        if not name:
            continue
        try:
            strength = int(signal)
        except ValueError:
            strength = 0
        item = {
            "ssid": name,
            "signal": strength,
            "security": security.strip(),
            "connected": in_use.strip() == "*",
        }
        if name not in seen or strength > seen[name]["signal"]:
            seen[name] = item
    return sorted(seen.values(), key=lambda x: (not x["connected"], -x["signal"]))


def saved_wifi() -> list[dict[str, Any]]:
    """已保存的 Wi-Fi 配置（含自动连接优先级）。"""
    if not nmcli_available():
        raise RuntimeError("没有 NetworkManager（nmcli）")
    result = _nmcli(["-t", "-f", "NAME,TYPE,AUTOCONNECT,AUTOCONNECT-PRIORITY", "connection", "show"], timeout_s=20)
    if not result.ok:
        raise RuntimeError(result.error or "读取失败")
    out = []
    for name, kind, autoconnect, priority in _split_nmcli_terse(result.stdout, 4):
        if kind.strip() != "802-11-wireless":
            continue
        try:
            pri = int(priority)
        except ValueError:
            pri = 0
        out.append(
            {
                "name": name,
                "autoconnect": autoconnect.strip().lower() in ("yes", "是", "true"),
                "priority": pri,
            }
        )
    return out


def connect_wifi(ssid: str, password: str = "", *, priority: int = 10, hidden: bool = False) -> dict[str, Any]:
    """连接并记住一个 Wi-Fi（下次自动连）。"""
    if not nmcli_available():
        raise RuntimeError("没有 NetworkManager（nmcli）")
    name = (ssid or "").strip()
    if not name:
        raise ValueError("SSID 不能为空")
    args = ["nmcli", "device", "wifi", "connect", name]
    if password:
        args += ["password", password]
    args += ["name", name, "autoconnect", "yes"]
    if hidden:
        args += ["hidden", "yes"]
    result = _nmcli(args[1:], timeout_s=45)
    if not result.ok:
        raise RuntimeError(result.error or "连接失败")
    _nmcli(["connection", "modify", name, "connection.autoconnect-priority", str(int(priority))], timeout_s=15)
    return {"ok": True, "ssid": name, "priority": int(priority)}


def ensure_ap_fallback() -> dict[str, Any]:
    """创建/更新 AP 兜底热点（没有已知网络时启用，用于现场配置 Wi-Fi）。"""
    if not nmcli_available():
        raise RuntimeError("没有 NetworkManager（nmcli）")
    existing = _nmcli(["-t", "-f", "NAME", "connection", "show"], timeout_s=15)
    names = {row[0] for row in _split_nmcli_terse(existing.stdout, 1)} if existing.ok else set()
    if AP_CONNECTION_NAME in names:
        return {"ok": True, "created": False, "ssid": AP_SSID}
    result = _run(
        [
            "nmcli", "connection", "add",
            "type", "wifi",
            "ifname", "wlan0",
            "con-name", AP_CONNECTION_NAME,
            "autoconnect", "yes",
            "connection.autoconnect-priority", "-10",  # 低于所有已知网络，只有都连不上时才启用
            "ssid", AP_SSID,
            "802-11-wireless.mode", "ap",
            "802-11-wireless.band", "bg",
            "ipv4.method", "shared",
            "wifi-sec.key-mgmt", "wpa-psk",
            "wifi-sec.psk", AP_PASSWORD,
        ],
        timeout_s=30,
    )
    if not result.ok:
        raise RuntimeError(result.error or "创建兜底热点失败")
    return {"ok": True, "created": True, "ssid": AP_SSID, "password": AP_PASSWORD, "ip": AP_IP}


def network_status() -> dict[str, Any]:
    """当前网络概况（不依赖 sudo）。"""
    info: dict[str, Any] = {"nmcli": nmcli_available()}
    if not info["nmcli"]:
        return info
    active = _nmcli(["-t", "-f", "NAME,TYPE", "connection", "show", "--active"], timeout_s=15)
    info["active"] = [
        {"name": n, "type": t} for n, t in _split_nmcli_terse(active.stdout, 2)
    ] if active.ok else []
    devices = _nmcli(["-t", "-f", "DEVICE,STATE,CONNECTION", "device", "status"], timeout_s=15)
    info["devices"] = [
        {"device": d, "state": s, "connection": c}
        for d, s, c in _split_nmcli_terse(devices.stdout, 3)
    ] if devices.ok else []
    try:
        info["saved"] = saved_wifi()
    except RuntimeError:
        info["saved"] = []
    return info