"""连续拍图记录（只采集/存盘，不跑模型）。

与 AutoCaptureService 的区别：
- 每 interval 秒抓一张 JPEG，立即落盘，不等待 OWLv2/云端；
- 供“持续记录/回看/按需识别最新帧”使用；
- 保留最近 max_frames 张，避免无限占用磁盘；
- ESP32 隐私遮罩在存盘前应用；原图不落盘。

推理使用独立接口（``analyze_latest``），不会阻塞录制循环。
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from .config import REPO_ROOT, Config
from .sources import CaptureMeta, SourceError, create_source

log = logging.getLogger(__name__)


@dataclass
class RecorderState:
    running: bool = False
    interval_seconds: float = 2.0
    max_frames: int = 300
    frames: int = 0
    failures: int = 0
    last_frame_at: float | None = None
    last_error: str | None = None
    last_file: str | None = None
    started_at: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class FrameRecorder:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = RecorderState(
            interval_seconds=max(1.0, float(cfg.recording.interval_seconds)),
            max_frames=max(10, int(cfg.recording.max_frames)),
        )
        self.root = Path(cfg.data_dir) / "recordings"
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._source = None
        self._latest: dict | None = None
        self._recent: deque[dict] = deque(maxlen=30)

    def _get_source(self):
        if self._source is None:
            self._source = create_source(self.cfg.capture, self.cfg.app, REPO_ROOT)
        return self._source

    def _redact(self, image: Image.Image) -> Image.Image:
        masks = list(getattr(self.cfg.capture, "privacy_masks", []) or [])
        if not masks:
            return image
        redacted = image.copy()
        draw = ImageDraw.Draw(redacted)
        w, h = redacted.size
        for rect in masks:
            if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                continue
            x1, y1, x2, y2 = [float(v) for v in rect]
            draw.rectangle(
                (
                    max(0, int(x1 * w)),
                    max(0, int(y1 * h)),
                    min(w, int(x2 * w)),
                    min(h, int(y2 * h)),
                ),
                fill=(0, 0, 0),
            )
        return redacted

    def _save_frame(self, jpeg: bytes, meta: CaptureMeta) -> dict:
        try:
            with Image.open(io.BytesIO(jpeg)) as image:
                image = self._redact(image.convert("RGB"))
                buf = io.BytesIO()
                image.save(buf, format="JPEG", quality=90)
                jpeg = buf.getvalue()
        except Exception as exc:
            raise SourceError(f"录制帧处理失败: {exc}") from exc
        stamp = meta.captured_at_utc or datetime.now(timezone.utc).isoformat()
        safe = stamp.replace(":", "").replace("-", "").replace("+", "Z")[:15]
        day = stamp[:10].replace("-", "/")
        out_dir = self.root / day
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{safe}_{int(meta.device_seq or 0):06d}.jpg"
        suffix = 1
        while path.exists():
            path = out_dir / f"{safe}_{int(meta.device_seq or 0):06d}_{suffix}.jpg"
            suffix += 1
        path.write_bytes(jpeg)
        record = {
            "file": str(path),
            "saved_at_utc": datetime.now(timezone.utc).isoformat(),
            "bytes": len(jpeg),
            "meta": asdict(meta),
        }
        path.with_suffix(".json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return record

    def _prune(self) -> None:
        files = sorted(self.root.rglob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[self.state.max_frames :]:
            try:
                path.unlink()
                path.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                log.warning("删除过期录制帧失败: %s", path)

    def latest(self) -> dict | None:
        with self._lock:
            return dict(self._latest) if self._latest else None

    def recent(self) -> list[dict]:
        with self._lock:
            return list(self._recent)

    def _loop(self) -> None:
        log.info("连续拍图启动：间隔 %.1fs，最多 %d 帧", self.state.interval_seconds, self.state.max_frames)
        while not self._stop.is_set():
            started = time.perf_counter()
            try:
                frame = self._get_source().capture()
                record = self._save_frame(frame.jpeg, frame.meta)
                with self._lock:
                    self._latest = record
                    self._recent.appendleft(record)
                    self.state.frames += 1
                    self.state.last_frame_at = time.time()
                    self.state.last_file = record["file"]
                    self.state.last_error = None
                self._prune()
            except Exception as exc:
                with self._lock:
                    self.state.failures += 1
                    self.state.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("连续拍图失败: %s", exc)
                # 源失败时丢弃缓存，下一轮重新创建
                self._source = None
            elapsed = time.perf_counter() - started
            self._stop.wait(max(0.0, self.state.interval_seconds - elapsed))
        self.state.running = False
        log.info("连续拍图停止")

    def start(self, interval_seconds: float | None = None, max_frames: int | None = None) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            if interval_seconds is not None:
                self.state.interval_seconds = max(1.0, min(float(interval_seconds), 3600.0))
            if max_frames is not None:
                self.state.max_frames = max(10, min(int(max_frames), 10000))
            self._stop.clear()
            self.state.running = True
            self.state.started_at = time.time()
            self._thread = threading.Thread(target=self._loop, name="findy-recorder", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        with self._lock:
            thread = self._thread
            if not (thread and thread.is_alive()):
                self.state.running = False
                return False
            self._stop.set()
        thread.join(timeout=max(5.0, self.state.interval_seconds + 10))
        with self._lock:
            self.state.running = False
        return True
