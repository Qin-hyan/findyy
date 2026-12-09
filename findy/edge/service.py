"""Edge 采集服务（R1 代码侧准备）—— 可脱离 FastAPI / Windows 独立运行.

职责边界
--------
本服务只做三件事：

1. 管理采集源生命周期（打开 / 断连重试 / 关闭）；
2. 按固定节拍取帧，并交给下游 ``CaptureSink``；
3. 暴露可查询的运行状态（供 Edge API / 桌面端 / systemd 健康检查）。

下游默认复用 v8 的 ``V8CaptureEngine``（隐私 → 质量 → 落盘 → 入队），
因此 **Observation / Identity / Object / Memory 链路完全不变**。
变化检测（R2）将通过 ``pre_capture_hook`` 注入，不在本文件实现。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from ..sources import CaptureMeta, Frame, SourceError
from .contracts import CameraSource, CaptureSink, EdgeCaptureResult

log = logging.getLogger(__name__)


class V8CaptureSink:
    """把 ``V8CaptureEngine`` 适配成 ``CaptureSink``（不改动业务链）。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def capture(self, jpeg: bytes, meta: CaptureMeta) -> dict[str, Any]:
        return self._engine.capture(jpeg, meta, enqueue=True)


class EdgeCaptureService:
    """独立采集循环（单线程），带指数退避重连与状态机。"""

    def __init__(
        self,
        source: CameraSource,
        sink: CaptureSink,
        *,
        interval_seconds: float = 5.0,
        max_backoff_seconds: float = 60.0,
        base_backoff_seconds: float = 2.0,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        pre_capture_hook: Callable[[CameraSource, CaptureSink], dict[str, Any] | None] | None = None,
    ) -> None:
        self.source = source
        self.sink = sink
        self.interval_seconds = max(0.2, float(interval_seconds))
        self.max_backoff_seconds = max(1.0, float(max_backoff_seconds))
        self.base_backoff_seconds = max(0.1, float(base_backoff_seconds))
        self._clock = clock
        self._sleep = sleep
        self._pre_capture_hook = pre_capture_hook

        self.state = "STOPPED"           # STOPPED | RUNNING | DEGRADED | PAUSED | STOPPING
        self.cycles = 0
        self.successes = 0
        self.failures = 0
        self.last_error: str | None = None
        self.last_capture_id: int | None = None
        self.last_success_at: float | None = None
        self.consecutive_failures = 0
        self.paused = False

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._next_at = 0.0

    # ------------------------------------------------------------------
    # 单次采集
    # ------------------------------------------------------------------
    def capture_once(self) -> EdgeCaptureResult:
        started = self._clock()
        try:
            frame: Frame = self.source.capture()
        except SourceError as exc:
            return self._on_failure(str(exc))
        except Exception as exc:  # noqa: BLE001 - 采集异常不能杀死服务
            return self._on_failure(f"{type(exc).__name__}: {exc}")

        with self._lock:
            self.cycles += 1
        try:
            result = self.sink.capture(frame.jpeg, frame.meta)
        except Exception as exc:  # noqa: BLE001 - 下游失败按失败计数
            return self._on_failure(f"sink: {type(exc).__name__}: {exc}")

        ok = bool(result.get("ok"))
        capture_id = result.get("capture_id")
        elapsed = int((self._clock() - started) * 1000)
        if not ok:
            return self._on_failure(
                str(result.get("error") or "下游 capture 返回 ok=False"),
                elapsed_ms=elapsed,
            )
        with self._lock:
            self.successes += 1
            self.consecutive_failures = 0
            self.last_error = None
            self.last_success_at = self._clock()
            if capture_id is not None:
                try:
                    self.last_capture_id = int(capture_id)
                except (TypeError, ValueError):
                    pass
            self.state = "RUNNING"
        return EdgeCaptureResult(
            ok=True,
            capture_id=int(capture_id) if capture_id is not None else None,
            elapsed_ms=elapsed,
            duplicate=bool(result.get("duplicate")),
            queued=bool(result.get("queued")),
        )

    def _on_failure(self, message: str, *, elapsed_ms: int = 0) -> EdgeCaptureResult:
        with self._lock:
            self.failures += 1
            self.consecutive_failures += 1
            self.last_error = message
            self.state = "DEGRADED"
        log.warning("edge capture failure #%s: %s", self.consecutive_failures, message)
        return EdgeCaptureResult(ok=False, error=message, elapsed_ms=elapsed_ms)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        if self._thread is not None and self._thread.is_alive():
            return {"started": False, "reason": "already_running", "status": self.status()}
        self.paused = False
        self._stop.clear()
        self.state = "RUNNING"
        self._next_at = self._clock()
        self._thread = threading.Thread(target=self._loop, name="findy-edge-capture", daemon=True)
        self._thread.start()
        return {"started": True, "status": self.status()}

    def stop(self, *, timeout: float | None = None) -> dict[str, Any]:
        thread = self._thread
        if thread is None or not thread.is_alive():
            self.state = "STOPPED"
            return {"stopped": False, "status": self.status()}
        self.state = "STOPPING"
        self._stop.set()
        thread.join(timeout=timeout if timeout is not None else self.interval_seconds + 5.0)
        self._thread = None
        self.state = "STOPPED"
        try:
            self.source.close()
        except Exception:  # noqa: BLE001 - 关闭失败不应阻塞停止
            log.exception("close source failed")
        return {"stopped": True, "status": self.status()}

    def pause(self) -> dict[str, Any]:
        self.paused = True
        self.state = "PAUSED"
        return {"paused": True, "status": self.status()}

    def resume(self) -> dict[str, Any]:
        self.paused = False
        if self._thread is None or not self._thread.is_alive():
            return self.start()
        self.state = "RUNNING"
        return {"paused": False, "status": self.status()}

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    def _backoff(self) -> float:
        exponent = max(0, self.consecutive_failures - 1)
        delay = self.base_backoff_seconds * (2 ** min(exponent, 6))
        return min(self.max_backoff_seconds, delay)

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.paused:
                self._stop.wait(0.2)
                continue
            now = self._clock()
            if now < self._next_at:
                self._stop.wait(min(0.5, max(0.05, self._next_at - now)))
                continue

            if self._pre_capture_hook is not None:
                try:
                    self._pre_capture_hook(self.source, self.sink)
                except Exception:  # noqa: BLE001 - 钩子失败不能杀死采集
                    log.exception("pre_capture_hook failed")

            result = self.capture_once()
            if result.ok:
                self._next_at = self._clock() + self.interval_seconds
            else:
                self._next_at = self._clock() + self._backoff()
                self._recover_source()

    def _recover_source(self) -> None:
        """断连恢复：关闭再重开，失败则继续退避（不抛异常）。"""
        try:
            self.source.close()
            self.source.probe()
        except Exception as exc:  # noqa: BLE001 - 探测失败留给下一轮退避
            with self._lock:
                self.last_error = f"recover failed: {type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        source_status: dict[str, Any] = {}
        try:
            source_status = self.source.status()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - 状态查询永远不能炸
            source_status = {"kind": getattr(self.source, "kind", "unknown")}
        return {
            "state": self.state,
            "running": bool(self._thread and self._thread.is_alive()),
            "paused": self.paused,
            "interval_seconds": self.interval_seconds,
            "cycles": self.cycles,
            "successes": self.successes,
            "failures": self.failures,
            "consecutive_failures": self.consecutive_failures,
            "last_error": self.last_error,
            "last_capture_id": self.last_capture_id,
            "last_success_age_s": (
                round(self._clock() - self.last_success_at, 1) if self.last_success_at else None
            ),
            "source": source_status,
            "next_capture_in_s": round(max(0.0, self._next_at - self._clock()), 2),
        }


def build_default_service(config_path: str | None = None) -> EdgeCaptureService:
    """按配置装配生产服务：Config → Database → V8CaptureEngine → 采集源。

    仅在真正运行时调用（需要数据库与相机）；不在导入期执行任何 IO。
    """
    from ..config import load_config
    from ..db import Database
    from ..refactor.capture import V8CaptureEngine
    from .sources import create_edge_source

    cfg = load_config(config_path)
    db = Database(cfg.db_path)
    # 与 FindyPipeline.initialize() 一致：Edge 服务独立运行时也必须先建表，
    # 否则 V8CaptureEngine 里 ensure_camera() 会因缺表失败。
    db.init_schema()
    engine = V8CaptureEngine(cfg, db)
    kind = _edge_source_kind(cfg)
    width, height = _source_size(cfg)
    source = create_edge_source(kind, width=width, height=height)
    return EdgeCaptureService(
        source,
        V8CaptureSink(engine),
        interval_seconds=_edge_interval(cfg),
    )


def _edge_source_kind(cfg: Any) -> str:
    """把现有 capture.source 映射到 Edge 源类型（不改旧配置语义）。

    - ``webcam`` → USB UVC（v4l2）
    - ``esp32`` / ``esp32_serial`` → 仍是历史链路，Edge 侧不接管（报错提示）
    - ``edge_csi`` / ``picamera2`` → CSI
    """
    source = str(getattr(cfg.capture, "source", "") or "").lower()
    if source in {"picamera2", "edge_csi", "csi"}:
        return "picamera2"
    if source in {"webcam", "usb", "v4l2"}:
        return "v4l2"
    raise SourceError(
        f"Edge 服务不接管现有采集源 {source!r}：请在配置中使用 picamera2 或 webcam(v4l2)，"
        "或继续使用原有 esp32_serial 链路"
    )


def _source_size(cfg: Any) -> tuple[int, int]:
    webcam = getattr(cfg.capture, "webcam", None)
    width = int(getattr(webcam, "width", 1280) or 1280)
    height = int(getattr(webcam, "height", 720) or 720)
    return width, height


def _edge_interval(cfg: Any) -> float:
    return float(getattr(cfg.capture, "interval_seconds", 5.0) or 5.0)