"""局域网自动发现（广播/应答）单测。"""
from __future__ import annotations

import ipaddress
import json
import socket

from findy.net_announce import (
    BEACON_PORT,
    DISCOVER_PROBE,
    LanAnnouncer,
    build_payload,
    local_ipv4_addresses,
)


def test_payload_is_valid_json():
    raw = build_payload(8765, host="findy-pi", ip="10.0.0.9")
    data = json.loads(raw)
    assert data["app"] == "findy"
    assert data["v"] == 1
    assert data["url"] == "http://10.0.0.9:8765"
    assert data["port"] == 8765
    assert data["host"] == "findy-pi"
    assert isinstance(data["ts"], int)


def test_payload_without_ip_is_still_valid():
    """拿不到本机 IP 时也不能崩（url 为空，桌面端会忽略）。"""
    data = json.loads(build_payload(8765, ip=""))
    assert data["app"] == "findy"
    assert data["url"] == ""


def test_local_addresses_are_private_ipv4():
    for ip in local_ipv4_addresses():
        addr = ipaddress.ip_address(ip)
        assert addr.version == 4
        assert not addr.is_loopback
        assert not addr.is_link_local


def test_beacon_port_constant():
    assert 1024 < BEACON_PORT < 65535
    assert DISCOVER_PROBE.startswith(b"FINDY")


def test_announcer_replies_to_probe(monkeypatch):
    """收到探测包应单播回复一条广播内容（用假 socket 验证，不占真实端口）。"""
    sent: list[tuple[bytes, tuple]] = []
    calls = {"n": 0}

    class FakeSocket:
        def __init__(self):
            self.timeout = None

        def setsockopt(self, *args, **kwargs):
            return None

        def bind(self, addr):
            return None

        def settimeout(self, seconds):
            self.timeout = seconds

        def sendto(self, data, addr):
            sent.append((data, addr))

        def recvfrom(self, size):
            calls["n"] += 1
            if calls["n"] == 1:
                return DISCOVER_PROBE, ("10.0.0.5", 5555)
            raise socket.timeout()

        def close(self):
            return None

    announcer = LanAnnouncer(8765, interval_s=60)
    monkeypatch.setattr(announcer, "_open_socket", lambda: FakeSocket())
    announcer.start()
    for _ in range(50):
        if any(addr[0] == "10.0.0.5" for _data, addr in sent):
            break
        import time

        time.sleep(0.05)
    announcer.stop()

    replies = [addr for _data, addr in sent if addr[0] == "10.0.0.5"]
    assert replies, "收到探测包后应回复"
    assert announcer.replied >= 1


def test_announcer_status_shape():
    status = LanAnnouncer(8765).status()
    for key in ("running", "port", "interval_s", "sent", "replied", "urls"):
        assert key in status