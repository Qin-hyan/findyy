"""Findy camera capture daemon (Windows DirectShow via OpenCV).

Why this exists: on this machine the project venv runs Python 3.14, where
OpenCV's DirectShow backend cannot open any camera (verified: the same wheel
works under Python 3.11, and ffmpeg's dshow input is unreliable when spawned by
Python — the first bind after the camera wakes fails with "Unable to
BindToObject"). Running one long-lived process under Python 3.11 keeps the
camera open and hands out already-encoded JPEG frames over localhost.

Privacy: this process only holds the latest raw frame in RAM. It never writes
images to disk. The Findy server must send the frame to the ESP32 for on-device
masking before it can be stored/uploaded.

Run (normal user process, e.g. via Task Scheduler or a desktop shortcut):
    D:\\Anaconda3\\python.exe D:\\Findyy\\tools\\camera_daemon.py --index 1

Endpoints:
    GET  /frame    latest raw JPEG (503 if no fresh frame)
    GET  /status   JSON status
    POST /reopen   re-open the camera device
    GET  /devices  probe indices 0..3
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np  # noqa: F401  (cv2 dependency, keep import explicit)

STATE = {
    "index": 1,
    "width": 1280,
    "height": 720,
    "fps": 3.0,
    "name": "1080P USB Camera",
    "online": False,
    "error": "启动中",
    "frames": 0,
    "read_failures": 0,
    "reopens": 0,
    "last_frame_at": 0.0,
    "actual_width": 0,
    "actual_height": 0,
}

_lock = threading.Lock()
_latest = {"jpeg": b"", "at": 0.0, "width": 0, "height": 0}
_stop = threading.Event()
_force_reopen = threading.Event()

# ---- local motion detection (cheap, in-RAM, never persisted) ----------------
_MOTION_SIZE = (160, 90)
_MOTION_THRESHOLD_PIXEL = 22
_motion = {
    "score": 0.0,
    "at": 0.0,
    "moving": False,
    "regions": [],
    "tracks": [],
    "frames": 0,
}
_motion_prev = None
_motion_tracks: list[dict] = []
_motion_track_seq = 0


def _track_motion_regions(regions: list[dict], now: float) -> list[dict]:
    """Assign short-lived ids to moving blobs so consecutive frames of the same
    moving object can be treated as one movement instead of many new objects."""
    global _motion_tracks, _motion_track_seq
    alive = []
    used = set()
    for region in regions:
        cx = region["x"] + region["w"] / 2.0
        cy = region["y"] + region["h"] / 2.0
        best = None
        best_dist = 0.16
        for index, track in enumerate(_motion_tracks):
            if index in used:
                continue
            dist = ((track["cx"] - cx) ** 2 + (track["cy"] - cy) ** 2) ** 0.5
            if dist < best_dist:
                best_dist = dist
                best = index
        if best is None:
            _motion_track_seq += 1
            track = {
                "id": _motion_track_seq,
                "cx": cx,
                "cy": cy,
                "w": region["w"],
                "h": region["h"],
                "first_seen": now,
                "last_seen": now,
                "hits": 1,
            }
            _motion_tracks.append(track)
            used.add(len(_motion_tracks) - 1)
        else:
            track = _motion_tracks[best]
            track.update({"cx": cx, "cy": cy, "w": region["w"], "h": region["h"],
                          "last_seen": now, "hits": track["hits"] + 1})
            used.add(best)
        alive.append(track)
    # prune stale tracks (> 2 s without hits)
    _motion_tracks = [track for track in _motion_tracks if now - track["last_seen"] <= 2.0]
    return alive


def detect_motion(frame) -> dict:
    """Frame-difference motion detector on a downscaled grayscale image.

    Returns the fraction of changed pixels plus normalised bounding boxes of the
    moving blobs and short-lived track ids. Runs on the raw camera frame only in
    this process' RAM; nothing is stored or uploaded here.
    """
    global _motion_prev, _motion
    import cv2
    import numpy as np

    small = cv2.resize(frame, _MOTION_SIZE, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    now = time.time()
    if _motion_prev is None:
        _motion_prev = gray
        return _motion
    diff = cv2.absdiff(gray, _motion_prev)
    _motion_prev = gray
    _, mask = cv2.threshold(diff, _MOTION_THRESHOLD_PIXEL, 255, cv2.THRESH_BINARY)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    score = float(np.count_nonzero(mask)) / float(mask.size)
    regions: list[dict] = []
    if score >= 0.002:
        # A translating object yields two edge bands (leading + trailing). Dilate
        # so both edges merge into one blob per moving object before tracking.
        blob_mask = cv2.dilate(mask, np.ones((9, 9), np.uint8))
        contours, _ = cv2.findContours(blob_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        raw: list[list[int]] = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if w * h < 12:
                continue
            raw.append([x, y, x + w, y + h])
        # union overlapping boxes (two edges of the same moving object)
        merged: list[list[int]] = []
        for box in sorted(raw, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
            for target in merged:
                margin = 9  # merge the two edge bands of one moving object
                if not (box[2] + margin < target[0] or box[0] - margin > target[2]
                        or box[3] + margin < target[1] or box[1] - margin > target[3]):
                    target[0] = min(target[0], box[0]); target[1] = min(target[1], box[1])
                    target[2] = max(target[2], box[2]); target[3] = max(target[3], box[3])
                    break
            else:
                merged.append(box)
        for x1, y1, x2, y2 in merged:
            regions.append({"x": x1 / 160.0, "y": y1 / 90.0,
                            "w": (x2 - x1) / 160.0, "h": (y2 - y1) / 90.0,
                            "area": float((x2 - x1) * (y2 - y1))})
        regions.sort(key=lambda item: -item["area"])
        regions = regions[:8]
    tracks = _track_motion_regions(regions, now) if regions else []
    with _lock:
        _motion = {
            "score": round(score, 5),
            "at": now,
            "moving": score >= 0.002,
            "regions": regions,
            "tracks": [
                {"id": track["id"], "cx": round(track["cx"], 4), "cy": round(track["cy"], 4),
                 "w": round(track["w"], 4), "h": round(track["h"], 4),
                 "hits": track["hits"], "age_ms": int((now - track["first_seen"]) * 1000)}
                for track in tracks
            ],
            "frames": _motion.get("frames", 0) + 1,
        }
    return _motion


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _open_camera(index: int, width: int, height: int):
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def capture_loop() -> None:
    cap = None
    fail_streak = 0
    while not _stop.is_set():
        if _force_reopen.is_set() or cap is None:
            _force_reopen.clear()
            if cap is not None:
                cap.release()
                cap = None
            cap = _open_camera(STATE["index"], STATE["width"], STATE["height"])
            with _lock:
                STATE["reopens"] += 1
                if cap is None:
                    STATE["online"] = False
                    STATE["error"] = f"无法打开摄像头 index={STATE['index']}"
                else:
                    STATE["online"] = True
                    STATE["error"] = None
            if cap is None:
                time.sleep(2.0)
                continue
            log(f"camera opened index={STATE['index']}")
            # warm up
            for _ in range(5):
                cap.read()
        ok, frame = cap.read()
        if not ok or frame is None:
            fail_streak += 1
            with _lock:
                STATE["read_failures"] += 1
                if fail_streak >= 10:
                    STATE["online"] = False
                    STATE["error"] = "连续读取失败，准备重新打开摄像头"
            if fail_streak >= 10:
                cap.release()
                cap = None
                fail_streak = 0
                time.sleep(1.0)
            else:
                time.sleep(0.1)
            continue
        fail_streak = 0
        detect_motion(frame)
        ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            continue
        h, w = frame.shape[:2]
        now = time.time()
        with _lock:
            _latest["jpeg"] = encoded.tobytes()
            _latest["at"] = now
            _latest["width"] = w
            _latest["height"] = h
            STATE["frames"] += 1
            STATE["online"] = True
            STATE["error"] = None
            STATE["last_frame_at"] = now
            STATE["actual_width"] = w
            STATE["actual_height"] = h
        delay = 1.0 / max(0.5, float(STATE["fps"]))
        time.sleep(delay)
    if cap is not None:
        cap.release()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/frame"):
            with _lock:
                jpeg = _latest["jpeg"]
                age = time.time() - _latest["at"] if _latest["at"] else None
            if not jpeg or age is None or age > 6.0:
                body = json.dumps({"ok": False, "error": "没有新鲜画面", "age_s": age}).encode()
                self._send(503, body, "application/json")
                return
            self._send(200, jpeg, "image/jpeg")
            return
        if self.path.startswith("/status"):
            with _lock:
                age = (time.time() - _latest["at"]) if _latest["at"] else None
                payload = {
                    "ok": True,
                    "backend": "opencv-dshow-daemon",
                    "python": "3.11",
                    "index": STATE["index"],
                    "name": STATE["name"],
                    "requested": [STATE["width"], STATE["height"]],
                    "actual": [STATE["actual_width"], STATE["actual_height"]],
                    "fps": STATE["fps"],
                    "online": STATE["online"],
                    "error": STATE["error"],
                    "frames": STATE["frames"],
                    "read_failures": STATE["read_failures"],
                    "reopens": STATE["reopens"],
                    "last_frame_age_ms": None if age is None else int(age * 1000),
                }
            self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")
            return
        if self.path.startswith("/motion"):
            with _lock:
                snapshot = dict(_motion)
                age = (time.time() - snapshot["at"]) if snapshot["at"] else None
                snapshot["age_ms"] = None if age is None else int(age * 1000)
                snapshot["ok"] = True
            self._send(200, json.dumps(snapshot, ensure_ascii=False).encode("utf-8"),
                       "application/json")
            return
        if self.path.startswith("/devices"):
            with _lock:
                busy = STATE["online"] and _latest["jpeg"]
                current = {"index": STATE["index"], "width": _latest["width"], "height": _latest["height"]}
            if busy:
                # Do not reopen the live device just to enumerate: it is already in
                # use by the capture loop (that would fail and look like an error).
                self._send(200, json.dumps({"ok": True, "devices": [current]}).encode(), "application/json")
                return
            devices = []
            for index in range(4):
                cap = _open_camera(index, 1280, 720)
                if cap is None:
                    continue
                for _ in range(3):
                    cap.read()
                ok, frame = cap.read()
                if ok and frame is not None:
                    h, w = frame.shape[:2]
                    devices.append({"index": index, "width": int(w), "height": int(h)})
                cap.release()
            self._send(200, json.dumps({"ok": True, "devices": devices}).encode(), "application/json")
            return
        self._send(404, b'{"ok":false}', "application/json")

    def do_POST(self):
        if self.path.startswith("/reopen"):
            _force_reopen.set()
            self._send(200, b'{"ok":true,"reopening":true}', "application/json")
            return
        self._send(404, b'{"ok":false}', "application/json")


def main() -> int:
    parser = argparse.ArgumentParser(description="Findy camera capture daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--index", type=int, default=1)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--fps", type=float, default=3.0)
    parser.add_argument("--name", default="1080P USB Camera")
    args = parser.parse_args()
    STATE.update({"index": args.index, "width": args.width, "height": args.height,
                  "fps": args.fps, "name": args.name})

    thread = threading.Thread(target=capture_loop, name="capture", daemon=True)
    thread.start()
    # wait for the first frame before serving
    for _ in range(100):
        with _lock:
            if _latest["jpeg"]:
                break
        time.sleep(0.1)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log(f"camera daemon listening on http://{args.host}:{args.port} index={args.index} "
        f"{args.width}x{args.height}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _stop.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())