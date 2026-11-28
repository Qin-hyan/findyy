"""ESP32 M2 USB-serial privacy link — real on-device masking, verified upstream.

This module is the only path that may turn a raw USB-camera frame into a frame
that Findy is allowed to persist/upload:

    PC RAM frame --serial--> ESP32: JPEG decode -> solid-rectangle fill -> JPEG encode
                <--serial-- processed JPEG + real per-stage metrics
    PC: verify magic/CRC/device identity/config version + re-decode and check
        that each declared region is actually a solid fill in the returned pixels.

If any step fails, VerifiedFrame is never produced and the caller must drop the
frame (fail-closed). Raw frames are never written to disk here.

Protocol definition: findy/serial_protocol.py (shared with tools/).
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import camera as camera_mod
from . import serial_protocol as proto

log = logging.getLogger(__name__)

DEFAULT_PORT = "COM10"
DEFAULT_DEVICE_NAME = "1080P USB Camera"
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
CONFIG_PATH = "data/device_link.json"


class DeviceLinkError(RuntimeError):
    """Device link or on-device privacy processing failed (frame must be dropped)."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class PrivacyRegion:
    """Normalized fixed privacy region (fractions of the camera frame)."""

    x: float
    y: float
    w: float
    h: float
    r: int = 0
    g: int = 0
    b: int = 0
    mode: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": round(self.x, 5), "y": round(self.y, 5),
            "w": round(self.w, 5), "h": round(self.h, 5),
            "r": self.r, "g": self.g, "b": self.b, "mode": self.mode,
        }

    def to_pixels(self, width: int, height: int) -> dict[str, int]:
        x = max(0, min(width - 1, int(round(self.x * width))))
        y = max(0, min(height - 1, int(round(self.y * height))))
        w = max(1, min(width - x, int(round(self.w * width))))
        h = max(1, min(height - y, int(round(self.h * height))))
        return {"x": x, "y": y, "w": w, "h": h, "r": self.r, "g": self.g, "b": self.b, "mode": self.mode}

    @staticmethod
    def validate(raw: dict[str, Any]) -> "PrivacyRegion":
        try:
            region = PrivacyRegion(
                x=float(raw.get("x", 0)), y=float(raw.get("y", 0)),
                w=float(raw.get("w", 0)), h=float(raw.get("h", 0)),
                r=int(raw.get("r", 0)), g=int(raw.get("g", 0)), b=int(raw.get("b", 0)),
                mode=int(raw.get("mode", 0)),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"隐私区域字段非法: {raw!r}") from exc
        if not (0 <= region.x <= 1 and 0 <= region.y <= 1):
            raise ValueError("隐私区域起点必须在 0..1 之间")
        if not (0 < region.w <= 1 and 0 < region.h <= 1):
            raise ValueError("隐私区域宽高必须大于 0 且不超过 1")
        if region.x + region.w > 1.00001 or region.y + region.h > 1.00001:
            raise ValueError("隐私区域超出图像边界")
        if region.mode != 0:
            raise ValueError("当前仅支持纯色遮挡（mode=0），马赛克尚未实现")
        for name in ("r", "g", "b"):
            if not 0 <= getattr(region, name) <= 255:
                raise ValueError("颜色分量必须在 0..255")
        return region


@dataclass
class DeviceInfo:
    raw: dict[str, Any] = field(default_factory=dict)
    received_at_utc: str = ""

    @property
    def firmware(self) -> str:
        return str(self.raw.get("fw") or "")

    @property
    def device_name(self) -> str:
        return str(self.raw.get("device") or "")

    @property
    def mac(self) -> str:
        return str(self.raw.get("mac") or "")

    def capabilities(self) -> dict[str, bool]:
        caps = int(self.raw.get("cap") or 0)
        return {
            "decode": bool(caps & proto.CAP_DECODE),
            "fixed_region_mask": bool(caps & proto.CAP_FIXED_REGION_MASK),
            "encode": bool(caps & proto.CAP_ENCODE),
            "face_detect": bool(caps & proto.CAP_FACE_DETECT),
            "screen_detect": bool(caps & proto.CAP_SCREEN_DETECT),
        }


@dataclass
class VerifiedFrame:
    jpeg: bytes
    width: int
    height: int
    frame_id: int
    config_version: int
    device: dict[str, Any]
    metrics: dict[str, Any]
    verification: dict[str, Any]
    capture_ms: int
    process_ms: int
    total_ms: int
    camera_device: str
    raw_bytes: int
    processed_bytes: int
    captured_at_utc: str

    def privacy_metadata(self) -> dict[str, Any]:
        """Evidence blob stored in captures.privacy_json (no image data)."""
        return {
            "status": "passed",
            "passed": True,
            "methods": ["esp32_device_fixed_regions", "host_verify_regions"],
            "device": {
                "transport": "usb_serial",
                "port": self.device.get("port"),
                "firmware": self.device.get("firmware"),
                "device_name": self.device.get("device_name"),
                "mac": self.device.get("mac"),
                "frame_id": self.frame_id,
                "config_version": self.config_version,
                "crc32_verified": True,
                "mask_verified": True,
                "regions": self.verification.get("regions", []),
                "metrics": self.metrics,
            },
            "host_verification": self.verification,
            "elapsed_ms": self.total_ms,
        }


class DeviceLink:
    """Serial + camera bridge. Serialized: one frame in flight at a time."""

    def __init__(self, *, port: str = DEFAULT_PORT, ffmpeg_path: str | None = None,
                 data_dir: str | Path = "data", camera_backend: str = "daemon",
                 camera_index: int = 1, daemon_url: str = "http://127.0.0.1:8791"):
        self.port = port
        self.ffmpeg_path = ffmpeg_path
        self.data_dir = Path(data_dir)
        self._lock = threading.RLock()
        self._port_handle: Any = None
        self._info: DeviceInfo | None = None
        self._device_error: str | None = None
        self._last_contact: float = 0.0
        self._last_contact_utc: str | None = None
        self._stats = {"frames_ok": 0, "frames_failed": 0, "bytes_in": 0, "bytes_out": 0}
        self._last_metrics: dict[str, Any] = {}
        self._regions: list[PrivacyRegion] = []
        self._config_version = 0
        self._device_config_version = -1
        self._upload_authorized = False
        self._camera_device = DEFAULT_DEVICE_NAME
        self._width = DEFAULT_WIDTH
        self._height = DEFAULT_HEIGHT
        self._last_camera_status: dict[str, Any] = {"supported": True, "online": False, "error": "尚未采集"}
        self._last_preview: bytes | None = None
        self._last_preview_at: str | None = None
        self._last_capture_utc: str | None = None
        self._last_capture_ms: int | None = None
        self._camera_backend = camera_backend
        self._camera_index = camera_index
        self._daemon_url = daemon_url
        self._ffmpeg_path = ffmpeg_path
        self._camera = camera_mod.create_camera(
            backend=camera_backend, device_name=self._camera_device,
            width=self._width, height=self._height, fps=3,
            ffmpeg_path=ffmpeg_path, daemon_url=daemon_url, camera_index=camera_index,
        )
        self._load()

    # ------------------------------------------------------------------ state
    @property
    def state_path(self) -> Path:
        return self.data_dir / "device_link.json"

    def _load(self) -> None:
        path = self.state_path
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("device_link.json 无法解析，使用默认设备配置")
            return
        self._regions = []
        for raw in data.get("privacy_regions") or []:
            try:
                self._regions.append(PrivacyRegion.validate(raw))
            except ValueError:
                continue
        self._config_version = int(data.get("config_version") or 0)
        self._upload_authorized = bool(data.get("upload_authorized"))
        self._camera_device = str(data.get("camera_device") or DEFAULT_DEVICE_NAME)
        self._width = int(data.get("width") or DEFAULT_WIDTH)
        self._height = int(data.get("height") or DEFAULT_HEIGHT)

    def _save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "camera_device": self._camera_device,
            "width": self._width,
            "height": self._height,
            "privacy_regions": [r.to_dict() for r in self._regions],
            "config_version": self._config_version,
            "upload_authorized": self._upload_authorized,
            "updated_at_utc": _utc_now(),
        }
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    # -------------------------------------------------------------- accessors
    @property
    def upload_authorized(self) -> bool:
        return self._upload_authorized

    def set_upload_authorized(self, enabled: bool) -> None:
        with self._lock:
            self._upload_authorized = bool(enabled)
            self._save()

    @property
    def regions(self) -> list[PrivacyRegion]:
        return list(self._regions)

    @property
    def config_version(self) -> int:
        return self._config_version

    @property
    def camera_settings(self) -> dict[str, Any]:
        return {"device_name": self._camera_device, "width": self._width, "height": self._height}

    def set_camera(self, device_name: str | None = None, width: int | None = None,
                   height: int | None = None, device_index: int | None = None) -> dict[str, Any]:
        with self._lock:
            changed = False
            if device_name and str(device_name) != self._camera_device:
                self._camera_device = str(device_name)
                changed = True
            if width and int(width) != self._width:
                self._width = int(width)
                changed = True
            if height and int(height) != self._height:
                self._height = int(height)
                changed = True
            if device_index is not None and int(device_index) != self._camera_index:
                self._camera_index = int(device_index)
                changed = True
            if changed:
                self._save()
                self._camera.stop()
                self._camera = camera_mod.create_camera(
                    backend=self._camera_backend, device_name=self._camera_device,
                    width=self._width, height=self._height, fps=3,
                    ffmpeg_path=self._ffmpeg_path, daemon_url=self._daemon_url,
                    camera_index=self._camera_index,
                )
                self._device_config_version = -1
        return self.camera_settings

    def camera_motion(self) -> dict[str, Any]:
        fn = getattr(self._camera, "motion", None)
        if not callable(fn):
            return {}
        return fn()

    def camera_devices(self) -> list[dict[str, Any]]:
        devices_fn = getattr(self._camera, "devices", None)
        if callable(devices_fn):
            return devices_fn()
        try:
            return [{"name": d["name"]} for d in camera_mod.list_devices(self._ffmpeg_path)]
        except Exception as exc:
            raise DeviceLinkError(f"无法枚举摄像头: {exc}") from exc

    def start_camera(self) -> dict[str, Any]:
        self._camera.start()
        return self._camera.status()

    def stop_camera(self) -> None:
        self._camera.stop()

    def set_regions(self, raw_regions: list[dict[str, Any]]) -> dict[str, Any]:
        if len(raw_regions) > proto.MAX_REGIONS:
            raise ValueError(f"最多支持 {proto.MAX_REGIONS} 个固定遮挡区域")
        validated = [PrivacyRegion.validate(raw) for raw in raw_regions]
        with self._lock:
            self._regions = validated
            self._config_version += 1
            self._save()
            synced = self._sync_config_locked()
        return {
            "config_version": self._config_version,
            "device_synced": synced.get("ok", False),
            "device_config_version": self._device_config_version,
            "error": synced.get("error"),
        }

    # ------------------------------------------------------------- transport
    def _open_port(self):
        if self._port_handle is not None:
            return self._port_handle
        try:
            import serial  # pyserial
        except ImportError as exc:  # pragma: no cover - dependency check
            raise DeviceLinkError("缺少 pyserial；无法打开 ESP32 串口") from exc
        try:
            handle = serial.Serial(self.port, 115200, timeout=0.5, write_timeout=10)
        except Exception as exc:  # serial.SerialException
            raise DeviceLinkError(f"无法打开串口 {self.port}: {exc}") from exc
        try:
            handle.reset_input_buffer()
        except Exception:
            pass
        self._port_handle = handle
        return handle

    def close(self) -> None:
        with self._lock:
            if self._port_handle is not None:
                try:
                    self._port_handle.close()
                except Exception:
                    pass
                self._port_handle = None

    def _link(self) -> proto.SerialLink:
        return proto.SerialLink(self._open_port())

    def _note_contact(self) -> None:
        self._last_contact = time.time()
        self._last_contact_utc = _utc_now()

    # ----------------------------------------------------------------- probe
    def probe(self) -> DeviceInfo:
        """HELLO/DEVICE_INFO handshake. Raises DeviceLinkError when unreachable."""
        with self._lock:
            try:
                link = self._link()
                info = link.hello(timeout=5.0)
            except (DeviceLinkError, TimeoutError, OSError) as exc:
                self._device_error = f"设备无响应: {exc}"
                self.close()
                raise DeviceLinkError(self._device_error) from exc
            except Exception as exc:
                self._device_error = f"串口通信失败: {type(exc).__name__}: {exc}"
                self.close()
                raise DeviceLinkError(self._device_error) from exc
            self._note_contact()
            self._device_error = None
            self._info = DeviceInfo(raw=info, received_at_utc=_utc_now())
            return self._info

    # ------------------------------------------------------------- config sync
    def _regions_to_pixels(self, width: int, height: int) -> list[dict[str, int]]:
        return [region.to_pixels(width, height) for region in self._regions]

    def _sync_config_locked(self) -> dict[str, Any]:
        try:
            info = self._info or self.probe()
            link = self._link()
            ack = link.sync_config(self._regions_to_pixels(self._width, self._height),
                                   self._config_version, timeout=5.0)
            self._device_config_version = self._config_version
            self._note_contact()
            return {"ok": True, "ack_status": ack.status}
        except Exception as exc:
            self._device_error = f"隐私配置同步失败: {exc}"
            self.close()
            return {"ok": False, "error": self._device_error}

    def sync_config(self) -> dict[str, Any]:
        with self._lock:
            return self._sync_config_locked()

    # ------------------------------------------------------------- processing
    def capture_verified(self, *, reason: str = "capture") -> VerifiedFrame:
        """Camera -> ESP32 on-device masking -> independent host verification."""
        with self._lock:
            started = time.perf_counter()
            info = self._info or self.probe()
            caps = info.capabilities()
            if not (caps["decode"] and caps["fixed_region_mask"] and caps["encode"]):
                raise DeviceLinkError("ESP32 未声明完整的解码/遮挡/编码能力，禁止上传")
            if self._device_config_version != self._config_version:
                sync = self._sync_config_locked()
                if not sync.get("ok"):
                    raise DeviceLinkError(sync.get("error") or "隐私配置无法同步到 ESP32")
            if self._last_camera_status.get("online") is False and self._last_camera_status.get("error"):
                # try anyway; the error may be stale, but keep the honest state on failure
                pass
            self._camera.width = self._width
            self._camera.height = self._height
            self._camera.device_name = self._camera_device
            if not self._camera.running:
                self._camera.start()
            try:
                frame = self._camera.latest(max_age=3.0, timeout=15.0)
            except camera_mod.CameraError as exc:
                self._last_camera_status = {"supported": True, "online": False, "error": str(exc)}
                raise DeviceLinkError(str(exc)) from exc
            cap = camera_mod.Frame(
                jpeg=frame.jpeg, width=frame.width, height=frame.height, captured_at=frame.captured_at
            )
            capture_ms = int(frame.age * 1000)
            self._last_camera_status = {
                "supported": True, "online": True, "error": None,
                "device_name": self._camera_device, "width": cap.width, "height": cap.height,
                "last_capture_at_utc": _utc_now(), "last_capture_ms": capture_ms,
            }
            self._last_capture_utc = _utc_now()
            self._last_capture_ms = capture_ms
            if cap.width != self._width or cap.height != self._height:
                # Re-sync regions to the *actual* frame size before sending.
                self._width, self._height = cap.width, cap.height
                self._camera.width, self._camera.height = cap.width, cap.height
                if self._regions:
                    self._sync_config_locked()

            frame_id = int(time.time() * 1000) & 0x7FFFFFFF
            try:
                link = self._link()
                result = link.send_frame(cap.jpeg, cap.width, cap.height,
                                         self._config_version, frame_id=frame_id)
                processed = getattr(result, "_image", None)
            except Exception as exc:
                self._stats["frames_failed"] += 1
                self._device_error = f"ESP32 隐私处理失败: {exc}"
                self.close()
                raise DeviceLinkError(self._device_error) from exc
            self._note_contact()
            self._device_error = None
            if processed is None:
                self._stats["frames_failed"] += 1
                raise DeviceLinkError("设备返回的结果帧缺失")

            verification = verify_masked_frame(
                cap.jpeg, processed,
                regions=[r.to_pixels(cap.width, cap.height) for r in self._regions],
                width=cap.width, height=cap.height,
            )
            metrics = result.to_dict()
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            self._stats["frames_ok"] += 1
            self._stats["bytes_in"] += len(cap.jpeg)
            self._stats["bytes_out"] += len(processed)
            self._last_metrics = metrics
            self._last_preview = processed
            self._last_preview_at = _utc_now()
            return VerifiedFrame(
                jpeg=processed, width=cap.width, height=cap.height,
                frame_id=result.frame_id, config_version=result.config_version,
                device={
                    "port": self.port,
                    "firmware": info.firmware,
                    "device_name": info.device_name,
                    "mac": info.mac,
                    "chip": info.raw.get("chip"),
                },
                metrics=metrics,
                verification=verification,
                capture_ms=capture_ms,
                process_ms=result.total_ms,
                total_ms=elapsed_ms,
                camera_device=self._camera_device,
                raw_bytes=len(cap.jpeg),
                processed_bytes=len(processed),
                captured_at_utc=_utc_now(),
            )

    # ---------------------------------------------------------------- preview
    def preview_jpeg(self) -> bytes | None:
        return self._last_preview

    def test_capture(self) -> dict[str, Any]:
        """One full camera->device test capture (no DB write, no VLM upload)."""
        steps = {"camera_captured": False, "device_processed": False, "privacy_verified": False}
        started = time.perf_counter()
        try:
            frame = self.capture_verified(reason="test")
            steps = {"camera_captured": True, "device_processed": True, "privacy_verified": True}
            return {
                "ok": True, "error": None, "steps": steps,
                "image": {"width": frame.width, "height": frame.height,
                          "bytes": frame.processed_bytes, "raw_bytes": frame.raw_bytes},
                "device": {
                    "frame_id": frame.frame_id,
                    "config_version": frame.config_version,
                    "decode_ms": frame.metrics.get("decode_ms"),
                    "mask_ms": frame.metrics.get("mask_ms"),
                    "encode_ms": frame.metrics.get("encode_ms"),
                    "total_ms": frame.metrics.get("total_ms"),
                    "psram_used": frame.metrics.get("psram_used"),
                },
                "camera": {"device_name": frame.camera_device, "capture_ms": frame.capture_ms},
                "verification": frame.verification,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
            }
        except DeviceLinkError as exc:
            return {
                "ok": False, "error": str(exc), "steps": steps,
                "image": None, "device": None, "camera": None,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
            }

    # ----------------------------------------------------------------- status
    def status(self, *, probe: bool = True) -> dict[str, Any]:
        with self._lock:
            if probe and (time.time() - self._last_contact > 2.0 or self._info is None):
                try:
                    self.probe()
                except DeviceLinkError:
                    pass
            info = self._info
            device: dict[str, Any] = {
                "supported": True,
                "transport": "usb_serial",
                "port": self.port,
                "baud": 115200,
                "online": bool(info and self._device_error is None),
                "error": self._device_error,
                "firmware": info.firmware if info else None,
                "device_name": info.device_name if info else None,
                "mac": info.mac if info else None,
                "chip": (info.raw.get("chip") if info else None),
                "cpu_mhz": (info.raw.get("cpu_mhz") if info else None),
                "psram": (info.raw.get("psram") if info else None),
                "free_psram": (info.raw.get("free_psram") if info else None),
                "free_internal": (info.raw.get("free_internal") if info else None),
                "uptime_ms": (info.raw.get("uptime_ms") if info else None),
                "last_contact_at_utc": self._last_contact_utc,
                "capabilities": info.capabilities() if info else {
                    "decode": False, "fixed_region_mask": False, "encode": False,
                    "face_detect": False, "screen_detect": False,
                },
                "dynamic_detection": {"face": "NOT_VERIFIED", "screen": "NOT_VERIFIED"},
                "jpeg": (info.raw.get("jpeg") if info else None),
                "stats": dict(self._stats, **(self._last_metrics or {})),
            }
            privacy = {
                "config_version": self._config_version,
                "regions": [r.to_dict() for r in self._regions],
                "device_synced": self._device_config_version == self._config_version,
                "device_config_version": self._device_config_version,
                "upload_authorized": self._upload_authorized,
                "fail_closed": True,
                "preview_available": self._last_preview is not None,
                "preview_at_utc": self._last_preview_at,
                "raw_retained": False,
            }
            camera_status = self._camera.status()
            camera = {
                "supported": True,
                "backend": camera_status.get("backend", "ffmpeg(dshow)"),
                "device_name": self._camera_device,
                "width": self._width,
                "height": self._height,
                "fps": camera_status.get("fps"),
                "online": camera_status.get("online") if camera_status.get("backend_started") else False,
                "error": camera_status.get("error") if camera_status.get("backend_started") else "摄像头流未启动（首次采集时启动）",
                "last_capture_at_utc": self._last_capture_utc,
                "last_capture_ms": self._last_capture_ms,
                "restarts": camera_status.get("restarts"),
                "last_frame_age_ms": camera_status.get("last_frame_age_ms"),
            }
            return {"ok": True, "device": device, "camera": camera, "privacy": privacy}


# --------------------------------------------------------------------------
# host-side verification of the device-masked pixels
# --------------------------------------------------------------------------
def _decode_rgb565_free(jpeg: bytes):
    """Decode JPEG to a PIL image (RGB); returns None if it cannot be decoded."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover
        return None
    try:
        with Image.open(io.BytesIO(jpeg)) as image:
            return image.convert("RGB")
    except Exception:
        return None


def verify_masked_frame(raw_jpeg: bytes, processed_jpeg: bytes, *,
                        regions: list[dict[str, int]], width: int, height: int) -> dict[str, Any]:
    """Prove the returned frame really has solid-filled regions (not metadata).

    Checks:
      * processed image decodes and has the same dimensions;
      * for each declared region: interior pixels are near the configured fill
        colour (JPEG tolerance) and are materially different from the raw frame;
      * outside the regions the processed frame still resembles the raw frame
        (so the device did not return a blank/different image).
    Raises DeviceLinkError when the evidence does not hold (fail-closed).
    """
    raw = _decode_rgb565_free(raw_jpeg)
    proc = _decode_rgb565_free(processed_jpeg)
    if proc is None:
        raise DeviceLinkError("设备返回的隐私处理图无法解码，禁止上传")
    if proc.size != (width, height):
        raise DeviceLinkError(f"处理图尺寸不符：{proc.size} != {(width, height)}")
    if raw is None:
        raise DeviceLinkError("原始帧无法解码，无法校验遮挡结果")

    import numpy as np  # local import: only needed on this path

    proc_arr = np.asarray(proc, dtype=np.int16)
    raw_arr = np.asarray(raw, dtype=np.int16)
    details: list[dict[str, Any]] = []
    for region in regions:
        x, y, w, h = int(region["x"]), int(region["y"]), int(region["w"]), int(region["h"])
        # sample the interior to ignore JPEG block edges
        margin_x = max(1, w // 10)
        margin_y = max(1, h // 10)
        x0, x1 = x + margin_x, x + w - margin_x
        y0, y1 = y + margin_y, y + h - margin_y
        if x1 <= x0 or y1 <= y0:
            raise DeviceLinkError("隐私区域太小，无法校验")
        patch = proc_arr[y0:y1, x0:x1, :]
        raw_patch = raw_arr[y0:y1, x0:x1, :]
        mean = patch.reshape(-1, 3).mean(axis=0)
        max_dev = float(np.abs(patch - mean).max())
        expected = np.array([region.get("r", 0), region.get("g", 0), region.get("b", 0)])
        expected_dev = float(np.abs(mean - expected).max())
        raw_mean = raw_patch.reshape(-1, 3).mean(axis=0)
        changed = float(np.abs(raw_mean - mean).max())
        ok = expected_dev <= 12.0 and max_dev <= 24.0 and changed >= 8.0
        details.append({
            "x": x, "y": y, "w": w, "h": h,
            "expected_rgb": expected.tolist(),
            "processed_mean_rgb": [round(float(v), 2) for v in mean],
            "max_within_region_deviation": round(max_dev, 2),
            "raw_mean_rgb": [round(float(v), 2) for v in raw_mean],
            "raw_to_masked_delta": round(changed, 2),
            "ok": ok,
        })
        if not ok:
            raise DeviceLinkError(
                f"遮挡校验失败（区域 {x},{y},{w},{h}）：处理后均值 {mean.round(1).tolist()}，"
                f"原始均值 {raw_mean.round(1).tolist()}，偏差 {max_dev:.1f}"
            )

    # Outside comparison: resized/aspect-safe mean absolute difference.
    mask = np.ones((height, width), dtype=bool)
    for region in regions:
        mask[int(region["y"]):int(region["y"]) + int(region["h"]),
             int(region["x"]):int(region["x"]) + int(region["w"])] = False
    if mask.sum() > 0:
        outside_diff = float(np.abs(raw_arr[mask] - proc_arr[mask]).mean())
    else:
        outside_diff = 0.0
    # Re-encoding changes every pixel slightly; a huge difference means the
    # device returned a different frame entirely.
    if outside_diff > 25.0:
        raise DeviceLinkError(f"遮挡区域之外的画面变化过大（{outside_diff:.1f}），拒绝上传")
    return {
        "regions": details,
        "outside_mean_abs_diff": round(outside_diff, 2),
        "dimensions": [width, height],
        "decoded_ok": True,
    }


# --------------------------------------------------------------------------
# process-wide singleton (one serial port + one camera stream per server)
# --------------------------------------------------------------------------
_device_link: DeviceLink | None = None
_device_link_lock = threading.Lock()


def get_device_link(*, port: str | None = None, ffmpeg_path: str | None = None,
                    data_dir: str | Path = "data", camera_backend: str = "daemon",
                    camera_index: int = 1,
                    daemon_url: str = "http://127.0.0.1:8791") -> DeviceLink:
    global _device_link
    with _device_link_lock:
        if _device_link is None:
            _device_link = DeviceLink(
                port=port or DEFAULT_PORT,
                ffmpeg_path=ffmpeg_path,
                data_dir=data_dir,
                camera_backend=camera_backend,
                camera_index=camera_index,
                daemon_url=daemon_url,
            )
        return _device_link


def reset_device_link() -> None:
    global _device_link
    with _device_link_lock:
        if _device_link is not None:
            _device_link.close()
            _device_link.stop_camera()
        _device_link = None