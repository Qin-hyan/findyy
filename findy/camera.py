"""USB camera capture for the Findy hardware bridge (RAM-only, no disk writes).

Why ffmpeg instead of OpenCV: the project venv runs Python 3.14 and the OpenCV
videoio DirectShow/MSMF backend fails to open any camera under that interpreter
(verified: the same cv2 wheel works under Python 3.11 and the camera itself is
fine). ffmpeg's DirectShow input works on this machine and keeps the raw frame
only in the subprocess stdout pipe (RAM).

The primary API is :class:`CameraStream`, a single long-lived ffmpeg process
that keeps the camera open and exposes the most recent JPEG frame. Re-opening a
USB UVC camera per capture is unreliable here (the first DirectShow bind after
idle fails with "Unable to BindToObject"), so the product keeps the stream warm
and restarts it automatically if it dies.

Raw frames are only ever held in RAM: they must be sent to the ESP32 for
on-device masking and must never be persisted or uploaded.
"""

from __future__ import annotations

import collections
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

FFMPEG_CANDIDATES = (
    os.environ.get("FINDY_FFMPEG", ""),
    r"D:\MediaToolkit\ffmpeg.exe",
    r"D:\downlod\JianyingPro\11.8.6.14839\ffmpeg.exe",
    "ffmpeg",
)

_DEVICE_LINE = re.compile(r'\[dshow[^\]]*\]\s+"([^"]+)"')


class CameraError(RuntimeError):
    """Camera could not be opened or produced no valid frame."""


def resolve_ffmpeg(path: str | None = None) -> str:
    candidates = (path,) if path else FFMPEG_CANDIDATES
    for candidate in candidates:
        if not candidate:
            continue
        resolved = shutil.which(candidate) or (candidate if os.path.isfile(candidate) else None)
        if resolved:
            return resolved
    raise CameraError("找不到 ffmpeg；请在配置 capture.esp32_serial.ffmpeg_path 指定路径")


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CameraError(f"摄像头命令超时（{timeout}s）") from exc
    except OSError as exc:
        raise CameraError(f"无法执行 ffmpeg: {exc}") from exc


def list_devices(ffmpeg_path: str | None = None, timeout: float = 15.0) -> list[dict]:
    """Enumerate DirectShow video devices (names only; indices are not stable)."""
    ffmpeg = resolve_ffmpeg(ffmpeg_path)
    proc = _run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], timeout)
    text = (proc.stderr or b"").decode("utf-8", "replace")
    devices: list[dict] = []
    in_video = False
    for line in text.splitlines():
        if "DirectShow video devices" in line:
            in_video = True
            continue
        if "DirectShow audio devices" in line:
            in_video = False
            continue
        if not in_video:
            continue
        match = _DEVICE_LINE.search(line)
        if match:
            devices.append({"name": match.group(1)})
    return devices


def _iter_jpeg_frames(buffer: bytearray):
    """Yield complete JPEG frames from a growing MJPEG byte buffer (in place)."""
    while True:
        start = buffer.find(b"\xff\xd8")
        if start < 0:
            if len(buffer) > 1:
                del buffer[: len(buffer) - 1]
            return
        if start > 0:
            del buffer[:start]
        end = buffer.find(b"\xff\xd9", 2)
        if end < 0:
            if len(buffer) > 4 * 1024 * 1024:  # runaway: drop
                buffer.clear()
            return
        yield bytes(buffer[: end + 2])
        del buffer[: end + 2]


def _jpeg_size(jpeg: bytes) -> tuple[int, int] | None:
    """Parse SOF0/SOF2 dimensions from a JPEG byte string (no PIL dependency)."""
    i = 2
    n = len(jpeg)
    while i + 9 < n:
        if jpeg[i] != 0xFF:
            i += 1
            continue
        marker = jpeg[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 4 > n:
            return None
        seg_len = (jpeg[i + 2] << 8) | jpeg[i + 3]
        if marker in (0xC0, 0xC1, 0xC2):
            if i + 9 > n:
                return None
            height = (jpeg[i + 5] << 8) | jpeg[i + 6]
            width = (jpeg[i + 7] << 8) | jpeg[i + 8]
            return width, height
        i += 2 + seg_len
    return None


@dataclass
class Frame:
    jpeg: bytes
    width: int
    height: int
    captured_at: float  # monotonic

    @property
    def age(self) -> float:
        return time.monotonic() - self.captured_at


class CameraStream:
    """Keeps one ffmpeg DirectShow stream alive and exposes its latest frame."""

    def __init__(self, device_name: str = "1080P USB Camera", width: int = 1280, height: int = 720,
                 *, ffmpeg_path: str | None = None, fps: int = 3, quality: int = 3):
        self.device_name = device_name
        self.width = int(width)
        self.height = int(height)
        self.ffmpeg_path = ffmpeg_path
        self.fps = max(1, int(fps))
        self.quality = int(quality)
        self._lock = threading.Lock()
        self._frames: collections.deque[Frame] = collections.deque(maxlen=2)
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._error: str | None = None
        self._started_at: float | None = None
        self._restarts = 0
        self._last_frame_at: float | None = None
        self._stderr_tail = ""

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(target=self._supervise, name="findy-camera", daemon=True)
            self._thread.start()
            self._started_at = time.monotonic()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3)
        self._proc = None
        self._thread = None

    def _supervise(self) -> None:
        backoff = 0.5
        while self._running:
            try:
                code = self._stream_once()
                if self._running:
                    self._error = f"ffmpeg 退出（code={code}）{self._stderr_tail[:160]}"
                    log.warning("camera stream exited: %s", self._error)
            except Exception as exc:  # keep the bridge alive; report honestly
                self._error = f"摄像头流异常: {type(exc).__name__}: {exc}"
                log.warning("camera stream error: %s", exc)
            if not self._running:
                break
            self._restarts += 1
            time.sleep(min(backoff, 5.0))
            backoff = min(backoff * 1.6, 5.0)

    def _stream_once(self) -> int:
        ffmpeg = resolve_ffmpeg(self.ffmpeg_path)
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-rtbufsize", "64M",
            "-f", "dshow",
            "-video_size", f"{self.width}x{self.height}",
            "-i", f"video={self.device_name}",
            # NOTE: the camera rejects dshow's -framerate ("Could not set video
            # options"); throttle on the output side instead so the pipe only
            # carries ~fps frames/s.
            "-vf", f"fps={self.fps}",
            "-an",
            "-f", "mjpeg", "-q:v", str(self.quality),
            "-",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self._proc = proc
        self._error = None

        def drain_stderr() -> None:
            assert proc.stderr is not None
            while True:
                chunk = proc.stderr.read(512)
                if not chunk:
                    return
                self._stderr_tail = (self._stderr_tail + chunk.decode("utf-8", "replace"))[-400:]

        stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
        stderr_thread.start()
        buffer = bytearray()
        assert proc.stdout is not None
        try:
            while self._running:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                buffer.extend(chunk)
                for jpeg in _iter_jpeg_frames(buffer):
                    size = _jpeg_size(jpeg)
                    if not size:
                        continue
                    width, height = size
                    frame = Frame(jpeg=jpeg, width=width, height=height, captured_at=time.monotonic())
                    with self._lock:
                        self._frames.append(frame)
                        self._last_frame_at = frame.captured_at
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
        return int(proc.returncode if proc.returncode is not None else -1)

    # ------------------------------------------------------------------ access
    @property
    def running(self) -> bool:
        return self._running

    def latest(self, *, max_age: float = 3.0, timeout: float = 12.0) -> Frame:
        """Return a frame no older than ``max_age`` seconds (waits for a fresh one)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._frames:
                    frame = self._frames[-1]
                    if frame.age <= max_age:
                        return frame
            if not self._running:
                raise CameraError(self._error or "摄像头流未启动")
            time.sleep(0.03)
        with self._lock:
            error = self._error
        raise CameraError(f"摄像头没有返回新画面（{error or '超时'}）")

    def status(self) -> dict[str, Any]:
        with self._lock:
            has_frames = bool(self._frames)
            last_age = (time.monotonic() - self._last_frame_at) if self._last_frame_at else None
        online = bool(self._running and has_frames and (last_age is None or last_age < 10))
        return {
            "supported": True,
            "backend": "ffmpeg(dshow) stream",
            "device_name": self.device_name,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "online": online,
            "error": None if online else (self._error or "等待摄像头画面"),
            "restarts": self._restarts,
            "last_frame_age_ms": None if last_age is None else int(last_age * 1000),
            "backend_started": self._started_at is not None,
        }


def capture_jpeg(
    device_name: str = "1080P USB Camera",
    width: int = 1280,
    height: int = 720,
    *,
    ffmpeg_path: str | None = None,
    timeout: float = 30.0,
    quality: int = 3,
    retries: int = 2,
) -> Frame:
    """One-shot capture (diagnostics only; the product path uses CameraStream)."""
    ffmpeg = resolve_ffmpeg(ffmpeg_path)
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-rtbufsize", "64M",
        "-f", "dshow",
        "-video_size", f"{int(width)}x{int(height)}",
        "-i", f"video={device_name}",
        "-frames:v", "1",
        "-f", "mjpeg", "-q:v", str(int(quality)),
        "-",
    ]
    last_error = ""
    for attempt in range(1, max(1, retries) + 1):
        proc = _run(cmd, timeout)
        stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
        data = proc.stdout or b""
        if len(data) >= 4 and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
            size = _jpeg_size(data)
            width_, height_ = size if size else (0, 0)
            return Frame(jpeg=data, width=width_ or width, height=height_ or height,
                         captured_at=time.monotonic())
        last_error = stderr[:300] or f"ffmpeg exit={proc.returncode}, {len(data)} bytes"
        if attempt < retries:
            time.sleep(1.5)
    raise CameraError(f"摄像头采集失败（重试 {retries} 次）：{last_error}")


def capture_status(device_name: str = "1080P USB Camera", ffmpeg_path: str | None = None) -> dict:
    """Read-only camera availability check used by the settings status endpoint."""
    try:
        devices = list_devices(ffmpeg_path)
    except CameraError as exc:
        return {"supported": True, "online": False, "error": str(exc), "devices": []}
    names = [d["name"] for d in devices]
    return {
        "supported": True,
        "online": device_name in names,
        "error": None if device_name in names else f"未找到摄像头：{device_name}",
        "devices": names,
    }

class DaemonCamera:
    """Client for tools/camera_daemon.py (OpenCV/DirectShow under Python 3.11).

    The daemon keeps the USB camera open and serves the latest raw JPEG over
    localhost. Frames stay in RAM on both sides.
    """

    def __init__(self, url: str = "http://127.0.0.1:8791", *, index: int = 1,
                 width: int = 1280, height: int = 720, timeout: float = 10.0):
        self.url = url.rstrip("/")
        self.index = int(index)
        self.width = int(width)
        self.height = int(height)
        self.timeout = float(timeout)
        self._running = False
        self._last_error: str | None = None
        self._last_frame_at = 0.0

    # -- lifecycle (the daemon owns the device; start() only validates it) --
    def start(self) -> None:
        self._running = True
        self._refresh()

    def stop(self) -> None:
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def _get(self, path: str, timeout: float | None = None) -> bytes:
        import urllib.error
        import urllib.request

        url = f"{self.url}{path}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=timeout or self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise CameraError(f"摄像头服务返回 HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise CameraError(f"摄像头服务不可达（{self.url}）: {exc.reason}") from exc
        except OSError as exc:
            raise CameraError(f"摄像头服务连接失败: {exc}") from exc

    def _refresh(self) -> dict:
        raw = self._get("/status", timeout=3.0)
        import json

        status = json.loads(raw.decode("utf-8", "replace"))
        self._status = status
        return status

    def reopen(self) -> dict:
        import urllib.request

        try:
            req = urllib.request.Request(f"{self.url}/reopen", data=b"", method="POST")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            opener.open(req, timeout=5.0).read()
        except Exception as exc:
            raise CameraError(f"重新打开摄像头失败: {exc}") from exc
        return self._refresh()

    def latest(self, *, max_age: float = 3.0, timeout: float = 12.0) -> Frame:
        deadline = time.monotonic() + timeout
        last_error = "摄像头没有返回画面"
        while time.monotonic() < deadline:
            try:
                jpeg = self._get("/frame", timeout=min(8.0, max(2.0, deadline - time.monotonic())))
            except CameraError as exc:
                last_error = str(exc)
                time.sleep(0.3)
                continue
            size = _jpeg_size(jpeg)
            if not size:
                last_error = "摄像头返回的不是有效 JPEG"
                time.sleep(0.3)
                continue
            width, height = size
            self._last_frame_at = time.monotonic()
            self._last_error = None
            return Frame(jpeg=jpeg, width=width, height=height, captured_at=self._last_frame_at)
        self._last_error = last_error
        raise CameraError(last_error)

    def status(self) -> dict:
        try:
            status = self._refresh()
        except CameraError as exc:
            self._last_error = str(exc)
            return {
                "supported": True, "backend": "opencv-dshow-daemon",
                "device_name": f"USB 摄像头 #{self.index}",
                "width": self.width, "height": self.height, "fps": None,
                "online": False, "error": str(exc), "restarts": None,
                "last_frame_age_ms": None, "backend_started": self._running,
            }
        return {
            "supported": True,
            "backend": "opencv-dshow-daemon",
            "device_name": status.get("name") or f"USB 摄像头 #{status.get('index')}",
            "index": status.get("index"),
            "width": (status.get("actual") or [self.width, self.height])[0],
            "height": (status.get("actual") or [self.width, self.height])[1],
            "fps": status.get("fps"),
            "online": bool(status.get("online")),
            "error": status.get("error"),
            "restarts": status.get("reopens"),
            "last_frame_age_ms": status.get("last_frame_age_ms"),
            "backend_started": self._running,
        }

    def motion(self) -> dict:
        """Latest local frame-difference motion state from the daemon (RAM only)."""
        import json

        raw = self._get("/motion", timeout=3.0)
        return json.loads(raw.decode("utf-8", "replace"))

    def devices(self) -> list[dict]:
        import json

        raw = self._get("/devices", timeout=20.0)
        data = json.loads(raw.decode("utf-8", "replace"))
        out = []
        for item in data.get("devices") or []:
            index = int(item.get("index"))
            out.append({
                "name": f"USB 摄像头 #{index} ({item.get('width')}x{item.get('height')})",
                "index": index,
                "width": item.get("width"),
                "height": item.get("height"),
            })
        return out


def create_camera(*, backend: str = "daemon", device_name: str = "1080P USB Camera",
                  width: int = 1280, height: int = 720, fps: int = 3,
                  ffmpeg_path: str | None = None, daemon_url: str = "http://127.0.0.1:8791",
                  camera_index: int = 1):
    """Build the configured capture backend (daemon preferred, ffmpeg fallback)."""
    if str(backend).lower() == "ffmpeg":
        return CameraStream(device_name, width, height, ffmpeg_path=ffmpeg_path, fps=fps)
    return DaemonCamera(daemon_url, index=camera_index, width=width, height=height)
