"""Findy R2 素材收集工作台 —— 本地采集服务（仅标准库，无第三方依赖）。

为什么需要它
------------
浏览器里的 ``getUserMedia``（打开摄像头预览）只在**安全上下文**可用：
``https://``、``http://127.0.0.1``、``http://localhost``、``file://``（部分浏览器行）。
直接用 ``file://`` 双开在某些浏览器上拿不到摄像头；更重要的是——浏览器
"下载"只能落到 Downloads 目录，不能直接写进 ``tests/fixtures/ground_truth/``。

所以本服务做两件事：

1. 在 ``127.0.0.1`` 上托管工作台页面（安全上下文，摄像头可用）；
2. 接收页面发来的帧，**直接写进 GT 目录**，并按规则命名/编号。

用法
----
    python tools/workbench/server.py                 # 默认 127.0.0.1:8899
    python tools/workbench/server.py --port 9000
    python tools/workbench/server.py --root <目录>   # 改写入根目录（测试用）

然后在浏览器打开 http://127.0.0.1:8899/

安全边界
--------
* 只监听回环地址（默认），不对局域网开放；
* 只接受 ``.jpg/.jpeg/.png`` 的 data URL，单帧上限 20MB；
* 文件名由服务端生成，拒绝任何带路径分隔符的输入（防目录穿越）；
* 只允许写入 ``--root`` 之下的白名单子目录（images/ videos/ annotations/）。
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = REPO_ROOT / "tests" / "fixtures" / "ground_truth"
WORKBENCH_DIR = Path(__file__).resolve().parent

SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DATA_URL = re.compile(r"^data:image/(jpeg|jpg|png);base64,(.+)$", re.IGNORECASE | re.DOTALL)
MAX_FRAME_BYTES = 20 * 1024 * 1024
ALLOWED_SUBDIRS = {"images", "videos", "annotations"}

_lock = threading.Lock()


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _token(value: str, field: str) -> str:
    value = (value or "").strip()
    if not SAFE_TOKEN.match(value):
        raise ValueError(f"{field} 只能包含字母/数字/._- 且不超过 64 字符：{value!r}")
    return value


def _safe_dir(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts)
    resolved = target.resolve()
    if not str(resolved).startswith(str(root.resolve())):
        raise ValueError("拒绝写入目标目录之外")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _decode_data_url(data_url: str) -> tuple[bytes, str]:
    match = DATA_URL.match(data_url or "")
    if not match:
        raise ValueError("只接受 data:image/jpeg;base64,... 或 data:image/png;base64,...")
    ext = "png" if match.group(1).lower() == "png" else "jpg"
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except Exception as exc:
        raise ValueError(f"base64 解码失败：{exc}") from exc
    if not raw:
        raise ValueError("空图像")
    if len(raw) > MAX_FRAME_BYTES:
        raise ValueError(f"单帧超过 {MAX_FRAME_BYTES // 1024 // 1024}MB")
    return raw, ext


def save_frame(root: Path, *, session: str, shot_id: str, kind: str,
               data_url: str, note: str | None = None) -> dict:
    """把一帧写进 GT 目录并返回相对路径与计数。"""
    session = _token(session, "session")
    shot_id = _token(shot_id, "shot_id")
    kind = (kind or "photo").strip().lower()
    raw, ext = _decode_data_url(data_url)

    if kind == "photo":
        folder = _safe_dir(root, "images")
        with _lock:
            existing = len(list(folder.glob(f"{session}_{shot_id}_*.{ext}")))
            name = f"{session}_{shot_id}_{existing + 1:02d}.{ext}"
            (folder / name).write_bytes(raw)
        rel = f"images/{name}"
    elif kind == "frame":
        base = f"{session}_{shot_id}"
        folder = _safe_dir(root, "videos", base)
        # 若同一场景已有帧、且最后一帧是 5 分钟以前写的，说明是"重新录制"，
        # 自动换到 takeN 子目录，避免两次录像被拼成一段（实测会导致评测失真）。
        existing = sorted(folder.glob("frame_*.jpg"))
        if existing and (time.time() - existing[-1].stat().st_mtime) > 300:
            n = 2
            while (root / "videos" / f"{base}_take{n}").is_dir():
                n += 1
            base = f"{base}_take{n}"
            folder = _safe_dir(root, "videos", base)
        with _lock:
            existing = len(list(folder.glob("frame_*.jpg")))
            name = f"frame_{existing + 1:05d}.jpg"
            (folder / name).write_bytes(raw)
        rel = f"videos/{session}_{shot_id}/{name}"
        if note:
            with _lock:
                with (folder / "notes.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"t": _utc_stamp(), "note": note}, ensure_ascii=False) + "\n")
    else:
        raise ValueError(f"未知类型 kind={kind!r}（支持 photo / frame）")

    return {"ok": True, "rel": rel, "shot_id": shot_id, "kind": kind, "saved_at": _utc_stamp()}


def append_event(root: Path, *, session: str, shot_id: str, event: dict) -> dict:
    session = _token(session, "session")
    shot_id = _token(shot_id, "shot_id")
    folder = _safe_dir(root, "annotations")
    path = folder / f"{session}.events.jsonl"
    record = {"saved_at": _utc_stamp(), "shot_id": shot_id, **event}
    with _lock:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True, "file": f"annotations/{path.name}"}


def save_rois(root: Path, *, session: str, rois: list) -> dict:
    """保存"交互设备排除区"（归一化矩形），供检测引擎/eval 工具读取。"""
    session = _token(session, "session")
    clean = []
    for item in rois or []:
        try:
            x, y, w, h = (float(v) for v in item[:4])
        except Exception:
            continue
        if not (0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1):
            continue
        clean.append([round(x, 4), round(y, 4), round(w, 4), round(h, 4)])
    folder = _safe_dir(root, "annotations")
    path = folder / f"{session}.rois.json"
    payload = {"session_id": session, "rois": clean, "updated_at": _utc_stamp(),
               "note": "归一化 [x,y,w,h]；这些区域不参与变化检测（鼠标/键盘等交互设备）"}
    with _lock:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "file": f"annotations/{path.name}", "count": len(clean)}


def load_rois(root: Path, session: str) -> list:
    path = root / "annotations" / f"{session}.rois.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("rois") or []
    except Exception:
        return []


def collect_state(root: Path, session: str) -> dict:
    session = _token(session, "session") if session else ""
    state: dict = {"session": session, "images": {}, "videos": {}}
    images = root / "images"
    if images.is_dir():
        for path in images.glob(f"{session}_*" if session else "*"):
            if not path.is_file():
                continue
            stem = path.stem
            prefix = f"{session}_" if session else ""
            if prefix and stem.startswith(prefix):
                stem = stem[len(prefix):]
            shot = re.sub(r"_\d+$", "", stem)     # 去掉末尾 _01/_02 序号
            state["images"].setdefault(shot, []).append(path.name)
    videos = root / "videos"
    if videos.is_dir():
        for folder in videos.iterdir():
            if not folder.is_dir():
                continue
            prefix = f"{session}_" if session else ""
            if prefix and not folder.name.startswith(prefix):
                continue
            shot = folder.name[len(prefix):] if prefix else folder.name
            frames = list(folder.glob("frame_*.jpg"))
            if frames:
                state["videos"][shot] = len(frames)
    state["images"] = {k: len(v) for k, v in state["images"].items()}
    return state


class Handler(BaseHTTPRequestHandler):
    server_version = "FindyWorkbench/1.0"
    root: Path = DEFAULT_ROOT

    # -- 基础 -------------------------------------------------------
    def log_message(self, fmt, *args):  # 静默：避免刷屏
        pass

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, ctype: str) -> None:
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_FRAME_BYTES + 4096:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    # -- 路由 -------------------------------------------------------
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._file(WORKBENCH_DIR / "ground_truth_workbench.html", "text/html; charset=utf-8")
        if path == "/api/health":
            return self._json({"ok": True, "root": str(self.root), "time": _utc_stamp()})
        if path == "/api/rois":
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            session = ""
            for part in query.split("&"):
                if part.startswith("session="):
                    session = part.split("=", 1)[1]
            try:
                return self._json({"ok": True, "rois": load_rois(self.root, session)})
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, 400)
        if path == "/api/state":
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            session = ""
            for part in query.split("&"):
                if part.startswith("session="):
                    session = part.split("=", 1)[1]
            try:
                return self._json({"ok": True, **collect_state(self.root, session)})
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, 400)
        # 预览已保存的素材（只读，限制在白名单子目录内）
        if path.startswith("/files/"):
            rel = path[len("/files/"):]
            target = (self.root / rel).resolve()
            if not str(target).startswith(str(self.root.resolve())) or not target.is_file():
                return self._json({"ok": False, "error": "not found"}, 404)
            ctype = "image/png" if target.suffix.lower() == ".png" else "image/jpeg"
            return self._file(target, ctype)
        return self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        try:
            body = self._body()
        except Exception as exc:
            return self._json({"ok": False, "error": f"请求解析失败：{exc}"}, 400)

        try:
            if path == "/api/capture":
                result = save_frame(
                    self.root,
                    session=body.get("session", ""),
                    shot_id=body.get("shot_id", ""),
                    kind=body.get("kind", "photo"),
                    data_url=body.get("data_url", ""),
                    note=body.get("note"),
                )
                return self._json(result)
            if path == "/api/rois":
                result = save_rois(self.root, session=body.get("session", ""),
                                   rois=body.get("rois") or [])
                return self._json(result)
            if path == "/api/event":
                result = append_event(
                    self.root,
                    session=body.get("session", ""),
                    shot_id=body.get("shot_id", ""),
                    event=body.get("event") or {},
                )
                return self._json(result)
            return self._json({"ok": False, "error": "not found"}, 404)
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # pragma: no cover - 兜底
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Findy 素材收集工作台（本地服务）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="素材写入根目录")
    args = parser.parse_args(argv)

    root = Path(args.root).expanduser().resolve()
    for sub in ALLOWED_SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)

    Handler.root = root
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Findy 素材工作台已启动：{url}")
    print(f"素材写入目录：{root}")
    print("按 Ctrl+C 停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())