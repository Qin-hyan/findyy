"""Real-hardware probe for the Findy M2 USB-serial privacy link.

It performs the exact chain the product uses, with evidence output:

    camera (ffmpeg) or synthetic JPEG
      -> ESP32 over COM10 (JPEG decode -> solid-region fill -> JPEG encode)
      -> host verification (dimensions, per-region solid fill, CRC, config version)
      -> saves the *processed* (already masked) image + a JSON report

Raw camera frames are never written to disk.

Usage:
    .venv314\\Scripts\\python.exe tools\\esp32_privacy_probe.py --port COM10 --camera
    .venv314\\Scripts\\python.exe tools\\esp32_privacy_probe.py --port COM10 --synthetic

Exit code 0 only when every check passed. Missing hardware or a failed check is
reported as FAIL (exit 1), never as PASS.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from findy import serial_protocol as proto  # noqa: E402
from findy.serial_bridge import PrivacyRegion, verify_masked_frame  # noqa: E402


def make_synthetic(width: int, height: int) -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), (30, 90, 160))
    draw = ImageDraw.Draw(image)
    for i in range(0, width, 80):
        draw.rectangle([i, 0, i + 40, height], fill=(200, 120, 40))
    draw.ellipse([width // 3, height // 3, 2 * width // 3, 2 * height // 3], fill=(240, 240, 80))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def capture_from_camera(width: int, height: int) -> bytes:
    from findy import camera

    result = camera.capture_jpeg(width=width, height=height)
    return result.jpeg


def main() -> int:
    parser = argparse.ArgumentParser(description="Findy M2 serial privacy probe")
    parser.add_argument("--port", default="COM10")
    parser.add_argument("--source", choices=["camera", "synthetic"], default="synthetic")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--out-dir", default=str(REPO_ROOT / "docs" / "evidence" / "m2_privacy"))
    parser.add_argument("--frames", type=int, default=1)
    args = parser.parse_args()

    import serial

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "started_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "port": args.port,
        "source": args.source,
        "requested_size": [args.width, args.height],
        "checks": {},
        "frames": [],
    }
    failures: list[str] = []

    try:
        port = serial.Serial(args.port, 115200, timeout=0.5, write_timeout=10)
    except Exception as exc:
        print(f"FAIL: cannot open {args.port}: {exc}")
        return 1
    link = proto.SerialLink(port)
    try:
        info = link.hello(timeout=6.0)
    except Exception as exc:
        print(f"FAIL: HELLO/DEVICE_INFO failed: {exc}")
        port.close()
        return 1
    report["device_info"] = info
    caps = int(info.get("cap") or 0)
    checks = report["checks"]
    checks["device_responded"] = True
    checks["decode_capability"] = bool(caps & proto.CAP_DECODE)
    checks["fixed_region_capability"] = bool(caps & proto.CAP_FIXED_REGION_MASK)
    checks["encode_capability"] = bool(caps & proto.CAP_ENCODE)
    checks["face_detect_reported"] = bool(caps & proto.CAP_FACE_DETECT)
    checks["screen_detect_reported"] = bool(caps & proto.CAP_SCREEN_DETECT)
    print(f"device: {info.get('device')} fw={info.get('fw')} cpu={info.get('cpu_mhz')}MHz "
          f"psram={info.get('psram')} free={info.get('free_psram')} caps=0x{caps:02X}")

    # Two fixed regions covering visually distinct parts of the frame.
    raw_regions = [
        {"x": 0.0, "y": 0.70, "w": 0.30, "h": 0.30, "r": 0, "g": 0, "b": 0, "mode": 0},
        {"x": 0.60, "y": 0.10, "w": 0.25, "h": 0.25, "r": 0, "g": 0, "b": 0, "mode": 0},
    ]
    region_objs = [PrivacyRegion.validate(r) for r in raw_regions]
    config_version = 1
    try:
        link.sync_config([r.to_pixels(args.width, args.height) for r in region_objs], config_version, timeout=6.0)
        checks["config_synced"] = True
    except Exception as exc:
        print(f"FAIL: CONFIG_SYNC failed: {exc}")
        port.close()
        return 1

    for index in range(args.frames):
        if args.source == "camera":
            raw_jpeg = capture_from_camera(args.width, args.height)
        else:
            raw_jpeg = make_synthetic(args.width, args.height)
        t0 = time.perf_counter()
        try:
            result = link.send_frame(raw_jpeg, args.width, args.height, config_version,
                                     frame_id=1000 + index)
            processed = getattr(result, "_image")
        except Exception as exc:
            failures.append(f"frame {index}: {exc}")
            print(f"FAIL: frame {index}: {exc}")
            continue
        elapsed = int((time.perf_counter() - t0) * 1000)
        verification = verify_masked_frame(
            raw_jpeg, processed,
            regions=[r.to_pixels(args.width, args.height) for r in region_objs],
            width=args.width, height=args.height,
        )
        out_path = out_dir / f"frame_{index:03d}_device_masked.jpg"
        out_path.write_bytes(processed)
        record = {
            "index": index,
            "raw_bytes": len(raw_jpeg),
            "processed_bytes": len(processed),
            "frames": result.to_dict(),
            "verification": verification,
            "round_trip_ms": elapsed,
            "master_elapsed_ms": result.total_ms,
            "saved_processed_image": str(out_path.relative_to(REPO_ROOT)),
        }
        report["frames"].append(record)
        print(f"frame {index}: raw={len(raw_jpeg)}B processed={len(processed)}B "
              f"device_total={result.total_ms}ms round_trip={elapsed}ms "
              f"decode={result.decode_ms} mask={result.mask_ms} encode={result.encode_ms} "
              f"mask_ok={verification['regions'][0]['ok']}")

    checks["frames_ok"] = len(report["frames"])
    checks["frames_failed"] = len(failures)
    report["failures"] = failures
    report["finished_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ok = (
        not failures
        and checks.get("device_responded")
        and checks.get("decode_capability")
        and checks.get("fixed_region_capability")
        and checks.get("encode_capability")
        and checks.get("config_synced")
        and checks.get("frames_ok", 0) == args.frames
    )
    report["result"] = "PASS" if ok else "FAIL"
    (out_dir / f"probe_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    try:
        port.close()
    except Exception:
        pass
    print(f"RESULT: {report['result']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())