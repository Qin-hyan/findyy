"""Findy 48h 连续观察：Day 1 = 2s / Day 2 = 5s。

- 独立于网页服务运行，避免 UI/推理阻塞采集。
- 只采集、隐私遮罩、落盘；不跑 OWLv2、不调用云端。
- 默认运行 48 小时，前 24h 每 2s 一张，后 24h 每 5s 一张。
- 输出：data/long_observe/{2s,5s}/YYYY/MM/DD/*.jpg + .json
- 状态：data/long_observe/state.json；事件：data/long_observe/events.jsonl
- 可恢复：重启时读取 state.json 的 started_at_utc，继续原 48h 计划。
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import shutil
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

from findy.config import REPO_ROOT, load_config
from findy.sources import CaptureMeta, SourceError, create_source

log = logging.getLogger("findy.long_observe")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(image: Image.Image, masks) -> Image.Image:
    if not masks:
        return image
    out = image.copy()
    draw = ImageDraw.Draw(out)
    w, h = out.size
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
    return out


def jpeg_masked(jpeg: bytes, masks) -> bytes:
    with Image.open(io.BytesIO(jpeg)) as im:
        out = redact(im.convert("RGB"), masks)
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=90)
        return buf.getvalue()


class LongObserver:
    def __init__(self, args):
        self.args = args
        self.cfg = load_config(args.config)
        self.source = create_source(self.cfg.capture, self.cfg.app, REPO_ROOT)
        self.root = Path(args.out)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.root / "state.json"
        self.events_path = self.root / "events.jsonl"
        self.started = self._load_started()
        self.phase = 0
        self.phase_started = self.started
        self.frames = 0
        self.errors = 0
        self.last_seq = None
        self.last_at = None
        self.stop = False
        self._recompute_phase(utc_now())
        signal.signal(signal.SIGINT, self._on_signal)
        signal.signal(signal.SIGTERM, self._on_signal)

    def _on_signal(self, signum, frame):
        log.info("收到停止信号 %s", signum)
        self.stop = True

    def _load_started(self) -> datetime:
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                started = data.get("started_at_utc")
                if started:
                    dt = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                    log.info("恢复已有观察计划 started=%s", started)
                    return dt
            except Exception:
                log.exception("读取 state 失败，重新开始计划")
        return utc_now()

    def _recompute_phase(self, now: datetime) -> None:
        elapsed = (now - self.started).total_seconds()
        switch = float(self.args.switch_after_hours) * 3600
        self.phase = 1 if elapsed >= switch else 0
        self.phase_started = self.started + (
            __import__("datetime").timedelta(seconds=switch) if self.phase == 1 else __import__("datetime").timedelta()
        )
        self.interval = float(self.args.interval) if self.phase == 0 else float(self.args.second_interval)
        self.phase_name = "2s" if self.phase == 0 else "5s"

    def _write_state(self) -> None:
        now = utc_now()
        state = {
            "started_at_utc": iso(self.started),
            "updated_at_utc": iso(now),
            "phase": self.phase,
            "phase_name": self.phase_name,
            "phase_started_at_utc": iso(self.phase_started),
            "interval_seconds": self.interval,
            "frames": self.frames,
            "errors": self.errors,
            "last_seq": self.last_seq,
            "last_captured_at_utc": self.last_at,
            "device_url": self.cfg.capture.esp32.base_url,
            "privacy_masks": self.cfg.capture.privacy_masks,
            "max_hours": self.args.hours,
            "switch_after_hours": self.args.switch_after_hours,
        }
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def _save(self, jpeg: bytes, meta: CaptureMeta, now: datetime) -> str:
        day = now.astimezone(ZoneInfo(self.cfg.app.tz)).strftime("%Y/%m/%d")
        out_dir = self.root / self.phase_name / day
        out_dir.mkdir(parents=True, exist_ok=True)
        seq = int(meta.device_seq or 0)
        stamp = now.strftime("%Y%m%dT%H%M%S")
        path = out_dir / f"{stamp}_{seq:06d}.jpg"
        n = 1
        while path.exists():
            path = out_dir / f"{stamp}_{seq:06d}_{n}.jpg"
            n += 1
        path.write_bytes(jpeg)
        sidecar = {
            "file": str(path),
            "saved_at_utc": iso(now),
            "phase": self.phase_name,
            "interval_seconds": self.interval,
            "bytes": len(jpeg),
            "privacy_masked": bool(self.cfg.capture.privacy_masks),
            "meta": {
                "source": meta.source,
                "source_ref": meta.source_ref,
                "camera_name": meta.camera_name,
                "time_synced": meta.time_synced,
                "time_source": meta.time_source,
                "captured_at_utc": meta.captured_at_utc,
                "captured_at_local": meta.captured_at_local,
                "epoch_s": meta.epoch_s,
                "device_seq": meta.device_seq,
            },
        }
        path.with_suffix(".json").write_text(
            json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return str(path)

    def run(self) -> None:
        log.info(
            "开始观察：started=%s phase=%s interval=%ss hours=%s switch=%sh out=%s",
            iso(self.started), self.phase_name, self.interval, self.args.hours,
            self.args.switch_after_hours, self.root,
        )
        self._write_state()
        next_due = time.monotonic()
        while not self.stop:
            now = utc_now()
            elapsed_h = (now - self.started).total_seconds() / 3600
            if elapsed_h >= float(self.args.hours):
                log.info("达到计划时长 %.1fh，停止", elapsed_h)
                break
            self._recompute_phase(now)
            if shutil.disk_usage(self.root).free < 2 * 1024**3:
                log.error("磁盘剩余 < 2GB，停止采集")
                break
            try:
                frame = self.source.capture()
                jpeg = jpeg_masked(frame.jpeg, self.cfg.capture.privacy_masks)
                path = self._save(jpeg, frame.meta, utc_now())
                self.frames += 1
                self.last_seq = frame.meta.device_seq
                self.last_at = iso(utc_now())
                if self.frames <= 3 or self.frames % 50 == 0:
                    log.info("frame=%s seq=%s bytes=%s path=%s", self.frames, self.last_seq, len(jpeg), path)
                with self.events_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "at": iso(utc_now()), "event": "frame", "path": path,
                        "seq": self.last_seq, "phase": self.phase_name,
                    }, ensure_ascii=False) + "\n")
            except SourceError as exc:
                self.errors += 1
                log.warning("采集失败: %s", exc)
                with self.events_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "at": iso(utc_now()), "event": "error", "error": str(exc),
                    }, ensure_ascii=False) + "\n")
            except Exception as exc:
                self.errors += 1
                log.exception("未处理采集异常")
                with self.events_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "at": iso(utc_now()), "event": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    }, ensure_ascii=False) + "\n")
            if self.frames and self.frames % 10 == 0:
                self._write_state()
            # 目标节拍：从本次开始时间等待；失败时至少等 1s
            next_due += max(1.0, self.interval)
            delay = next_due - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_due = time.monotonic()
        self._write_state()
        log.info("观察结束 frames=%s errors=%s", self.frames, self.errors)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=".tmp_store/friday_live.yaml")
    parser.add_argument("--out", default="data/long_observe")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--second-interval", type=float, default=5.0)
    parser.add_argument("--hours", type=float, default=48.0)
    parser.add_argument("--switch-after-hours", type=float, default=24.0)
    parser.add_argument("--log", default=".tmp_store/long_observe_2d.log")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(args.log, encoding="utf-8"), logging.StreamHandler()],
    )
    LongObserver(args).run()


if __name__ == "__main__":
    main()
