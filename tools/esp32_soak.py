"""ESP32 采集/传输稳定性 soak 测试（真机，不保存图像）。

默认只校验设备状态、抓拍、JPEG 字节数与 seq 单调性，不落盘图像（隐私）。
可选 --save-dir 保存每帧用于验收。

用法：
    python tools/esp32_soak.py --url http://<device-ip> --cycles 10 --interval 20
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def _get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def probe_status(base: str, timeout: float) -> dict:
    return _get_json(f"{base}/api/status", timeout)


def capture_once(base: str, timeout: float, save_dir: Path | None, index: int) -> dict:
    req = urllib.request.Request(
        f"{base}/api/capture", data=b"", headers={"Content-Type": "application/json"}, method="POST"
    )
    started = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = json.loads(r.read().decode("utf-8"))
    rec = payload.get("capture") or {}
    if not rec.get("ok") or not rec.get("jpeg_valid"):
        return {"ok": False, "error": rec.get("error") or "capture_not_ok", "meta": rec}
    seq = int(rec.get("seq") or 0)
    started_dl = time.perf_counter()
    try:
        with urllib.request.urlopen(f"{base}/api/photo?seq={seq}", timeout=timeout) as r:
            jpeg = r.read()
            header_seq = r.headers.get("X-Capture-Seq")
    except Exception as exc:
        return {"ok": False, "error": f"download:{type(exc).__name__}", "meta": rec}
    download_ms = (time.perf_counter() - started_dl) * 1000
    total_ms = (time.perf_counter() - started) * 1000
    valid = jpeg.startswith(b"\xff\xd8\xff") and jpeg.endswith(b"\xff\xd9")
    expected = rec.get("bytes")
    size_ok = not expected or len(jpeg) == expected
    saved = None
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        path = save_dir / f"soak_{index:03d}_seq{seq}.jpg"
        path.write_bytes(jpeg)
        saved = str(path)
    return {
        "ok": valid and size_ok and (header_seq is None or int(header_seq) == seq),
        "seq": seq,
        "bytes": len(jpeg),
        "expected_bytes": expected,
        "jpeg_valid": valid,
        "size_ok": size_ok,
        "header_seq": header_seq,
        "capture_latency_ms": rec.get("latency_ms"),
        "download_ms": round(download_ms, 1),
        "total_ms": round(total_ms, 1),
        "saved": saved,
        "device_time": rec.get("local_time"),
        "time_synced": rec.get("time_synced"),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ESP32 真机采集稳定性 soak")
    parser.add_argument("--url", required=True)
    parser.add_argument("--cycles", type=int, default=10)
    parser.add_argument("--interval", type=float, default=20.0)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--save-dir", default=None, help="保存图像目录；默认不保存（隐私）")
    parser.add_argument("--out", default=None, help="结果 JSON 路径")
    args = parser.parse_args(argv)

    base = args.url.rstrip("/")
    save_dir = Path(args.save_dir) if args.save_dir else None
    started = datetime.now(timezone.utc)
    results = []
    seqs = []
    errors = 0
    for i in range(args.cycles):
        try:
            status = probe_status(base, args.timeout)
            item = capture_once(base, args.timeout, save_dir, i)
            item["wifi_connected"] = bool((status.get("wifi") or {}).get("connected"))
            item["rssi"] = (status.get("wifi") or {}).get("rssi")
            item["uptime_ms"] = status.get("uptime_ms")
        except Exception as exc:
            item = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        results.append(item)
        if item.get("ok") and item.get("seq"):
            seqs.append(int(item["seq"]))
        if not item.get("ok"):
            errors += 1
        print(
            f"[{i + 1}/{args.cycles}] ok={item.get('ok')} seq={item.get('seq')} "
            f"bytes={item.get('bytes')} total_ms={item.get('total_ms')} err={item.get('error')}",
            flush=True,
        )
        if i < args.cycles - 1:
            time.sleep(args.interval)
    latencies = [r["total_ms"] for r in results if r.get("ok") and r.get("total_ms")]
    monotonic = all(b > a for a, b in zip(seqs, seqs[1:])) if len(seqs) > 1 else None
    report = {
        "started_at_utc": started.isoformat(timespec="seconds"),
        "finished_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "url": base,
        "cycles": args.cycles,
        "interval_seconds": args.interval,
        "success": sum(1 for r in results if r.get("ok")),
        "errors": errors,
        "seqs": seqs,
        "seq_monotonic": monotonic,
        "latency_ms": {
            "median": round(statistics.median(latencies), 1) if latencies else None,
            "max": round(max(latencies), 1) if latencies else None,
        },
        "results": results,
        "images_saved": bool(save_dir),
        "note": "默认不保存图像；仅真实 ESP32 设备，不含回放/上传",
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    out = Path(args.out) if args.out else Path("data/acceptance_workbench/esp32_soak.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"report: {out}")
    print(json.dumps({k: report[k] for k in ("success", "errors", "seqs", "seq_monotonic", "latency_ms")}, ensure_ascii=False))
    return 0 if errors == 0 and (monotonic is not False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
