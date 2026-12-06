"""局域网自动发现：树莓派主动广播自己，桌面端不需要知道 IP。

为什么需要
----------
Pi 换热点/换网段后 IP 会变（实测 10.0.0.244 → 10.0.0.244），
桌面端保存的地址失效就要人工重输；mDNS 在 Windows 上不可靠（avahi 未装/解析失败）。

做法
----
* 每 `interval_s` 秒向 255.255.255.255:47823 广播一条 JSON：
  {"app":"findy","v":1,"url":"http://<ip>:<port>","host":"findy-pi","ts":...}
* 同时在同一端口监听桌面端的探测包 "FINDY_DISCOVER?"，收到即**单播**回复，
  这样即使广播被路由器丢弃，也能靠"客户端先喊、服务器回"建立连接。
* 不依赖任何第三方服务，也不出网。
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

BEACON_PORT = 47823
DISCOVER_PROBE = b"FINDY_DISCOVER?"
BROADCAST_ADDR = "255.255.255.255"
DEFAULT_INTERVAL_S = 5.0


def local_ipv4_addresses() -> list[str]:
    """枚举本机非回环 IPv4（用 UDP connect 技巧，不启动子进程）。"""
    addresses: list[str] = []
    for probe in (("8.8.8.8", 80), ("10.255.255.255", 80)):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.3)
            sock.connect(probe)
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and ip not in addresses:
                addresses.append(ip)
        except OSError:
            continue
        finally:
            if sock is not None:
                sock.close()
    return addresses


def build_payload(port: int, *, host: str | None = None, ip: str | None = None) -> str:
    """构造广播包内容（JSON 单行）。"""
    addresses = [ip] if ip is not None else local_ipv4_addresses()
    first = addresses[0] if addresses else ""
    url = f"http://{first}:{port}" if first else ""
    return json.dumps(
        {
            "app": "findy",
            "v": 1,
            "url": url,
            "port": int(port),
            "host": host or socket.gethostname(),
            "ts": int(time.time()),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


class LanAnnouncer:
    """后台广播 + 应答探测。"""

    def __init__(self, port: int = 8765, *, interval_s: float = DEFAULT_INTERVAL_S) -> None:
        self.port = int(port)
        self.interval_s = max(1.0, float(interval_s))
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self.sent = 0
        self.replied = 0
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="lan-announcer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def status(self) -> dict[str, Any]:
        return {
            "running": self._thread is not None and self._thread.is_alive(),
            "port": self.port,
            "interval_s": self.interval_s,
            "sent": self.sent,
            "replied": self.replied,
            "last_error": self.last_error,
            "urls": [f"http://{ip}:{self.port}" for ip in local_ipv4_addresses()],
        }

    # ------------------------------------------------------------------
    def _open_socket(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        sock.bind(("0.0.0.0", BEACON_PORT))
        sock.settimeout(1.0)
        return sock

    def _loop(self) -> None:
        try:
            sock = self._open_socket()
            self._sock = sock
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("局域网广播端口绑定失败：%s", exc)
            return
        next_send = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now >= next_send:
                payload = build_payload(self.port).encode("utf-8")
                try:
                    sock.sendto(payload, (BROADCAST_ADDR, BEACON_PORT))
                    self.sent += 1
                except OSError as exc:
                    self.last_error = f"{type(exc).__name__}: {exc}"
                next_send = now + self.interval_s
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.strip() == DISCOVER_PROBE:
                try:
                    sock.sendto(build_payload(self.port).encode("utf-8"), addr)
                    self.replied += 1
                except OSError as exc:
                    self.last_error = f"{type(exc).__name__}: {exc}"