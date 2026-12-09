"""netcfg（多网络/AP 兜底/远程访问）单测：全部用假命令，不碰真实网络。"""
from __future__ import annotations

import pytest

from findy import netcfg


class FakeExec:
    """记录命令并返回预置输出。"""

    def __init__(self, responses=None):
        self.calls: list[list[str]] = []
        self.responses = responses or {}

    def __call__(self, args, timeout_s=25.0, use_sudo=False):
        self.calls.append(list(args))
        joined = " ".join(args)
        for pattern, result in self.responses.items():
            if pattern in joined:
                return result
        return netcfg.CommandResult(True, "", "")


def test_split_nmcli_terse_handles_empty_tail():
    rows = netcfg._split_nmcli_terse("*:MyWiFi:80:WPA2\n", 4)
    assert rows == [["*", "MyWiFi", "80", "WPA2"]]


def test_wifi_scan_dedupes_and_sorts(monkeypatch):
    out = (
        ":Home:40:WPA2\n"
        ":Office:70:WPA2\n"
        "*:Phone:90:WPA2\n"
        ":Home:55:WPA2\n"   # 同名更强信号应覆盖
        ": :0:\n"            # 空 SSID 忽略
    )
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    monkeypatch.setattr(
        netcfg, "_run", FakeExec({"device wifi list": netcfg.CommandResult(True, out)})
    )
    networks = netcfg.wifi_scan(rescan=False)
    names = [n["ssid"] for n in networks]
    assert names[0] == "Phone", "已连接的排最前"
    assert "Home" in names and "Office" in names
    home = next(n for n in networks if n["ssid"] == "Home")
    assert home["signal"] == 55


def test_connect_wifi_requires_ssid(monkeypatch):
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    with pytest.raises(ValueError):
        netcfg.connect_wifi("   ")


def test_connect_wifi_saves_and_sets_priority(monkeypatch):
    fake = FakeExec()
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    monkeypatch.setattr(netcfg, "_run", fake)
    result = netcfg.connect_wifi("Home", "secret", priority=42)
    assert result["ok"] is True and result["priority"] == 42
    joined = [" ".join(c) for c in fake.calls]
    assert any("device wifi connect Home" in j for j in joined)
    assert any("connection.autoconnect-priority 42" in j for j in joined)


def test_connect_wifi_raises_on_failure(monkeypatch):
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    monkeypatch.setattr(
        netcfg, "_run",
        FakeExec({"device wifi connect": netcfg.CommandResult(False, error="密码错误")}),
    )
    with pytest.raises(RuntimeError) as exc:
        netcfg.connect_wifi("Home", "bad")
    assert "密码错误" in str(exc.value)


def test_ensure_ap_fallback_creates_profile(monkeypatch):
    fake = FakeExec({"connection show": netcfg.CommandResult(True, "Wired connection 1\n")})
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    monkeypatch.setattr(netcfg, "_run", fake)
    result = netcfg.ensure_ap_fallback()
    assert result["ok"] is True and result["created"] is True
    joined = [" ".join(c) for c in fake.calls]
    assert any("Findy-Setup" in j and "wifi-sec.psk" in j for j in joined)


def test_ensure_ap_fallback_idempotent(monkeypatch):
    fake = FakeExec({"connection show": netcfg.CommandResult(True, "Findy-Setup\n")})
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    monkeypatch.setattr(netcfg, "_run", fake)
    result = netcfg.ensure_ap_fallback()
    assert result["created"] is False
    assert not any("connection add" in " ".join(c) for c in fake.calls)


def test_network_status_reports_missing_nmcli(monkeypatch):
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: False)
    status = netcfg.network_status()
    assert status["nmcli"] is False


def test_saved_wifi_parses_priority(monkeypatch):
    out = "Home:802-11-wireless:yes:50\nWired:802-3-ethernet:yes:0\nOffice:802-11-wireless:no:10\n"
    monkeypatch.setattr(netcfg, "nmcli_available", lambda: True)
    monkeypatch.setattr(netcfg, "_run", FakeExec({"connection show": netcfg.CommandResult(True, out)}))
    saved = netcfg.saved_wifi()
    assert {s["name"] for s in saved} == {"Home", "Office"}
    home = next(s for s in saved if s["name"] == "Home")
    assert home["priority"] == 50 and home["autoconnect"] is True