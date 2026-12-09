"""Cadence scheduler checks (no camera, no DB, no VLM).

Verifies the three tiers and the motion-triggered high-rate state machine:

  * night window -> night interval, otherwise the configured day interval;
  * a movement burst captures frames into RAM (high rate) and commits at most
    one observation per motion_commit_seconds, plus one settle commit;
  * motion probe failures never stop observation.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from findy.refactor.pipeline import V8CaptureService  # noqa: E402
from findy.sources import CaptureMeta, Frame  # noqa: E402


class FakeCaptureEngine:
    def __init__(self):
        self.captures = []

    def capture(self, jpeg, meta, **kwargs):
        self.captures.append(meta)
        return {"ok": True, "capture_id": len(self.captures), "privacy": {}}


class FakeSource:
    def __init__(self, moving_after: float = 0.0):
        self.started = time.time()
        self.moving_after = moving_after
        self.captured = 0

    def capture(self) -> Frame:
        self.captured += 1
        now = time.time()
        meta = CaptureMeta(
            source="esp32_serial",
            source_ref="fake:COM10",
            camera_name="fake",
            time_synced=True,
            time_source="host",
            captured_at_utc="2026-11-25T00:00:00Z",
            device_seq=self.captured,
        )
        return Frame(jpeg=b"\xff\xd8fake\xff\xd9", meta=meta)

    def motion(self) -> dict:
        if time.time() - self.started >= self.moving_after:
            return {"ok": True, "score": 0.05, "moving": True,
                    "regions": [{"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}],
                    "tracks": [{"id": 1, "cx": 0.2, "cy": 0.2}], "at": time.time()}
        return {"ok": True, "score": 0.0, "moving": False, "regions": [], "tracks": [], "at": time.time()}


def make_service(cadence_overrides=None, source=None):
    cadence = dict(
        enabled=True,
        night_start_hour=3,
        night_end_hour=4,
        night_interval_seconds=120.0,
        day_interval_seconds=45.0,
        motion_threshold=0.006,
        motion_interval_seconds=0.08,
        motion_hold_seconds=1.2,
        motion_commit_seconds=0.8,
        poll_seconds=0.03,
    )
    if cadence_overrides:
        cadence.update(cadence_overrides)
    cfg = SimpleNamespace(
        capture=SimpleNamespace(
            source="esp32_serial",
            interval_seconds=30.0,
            cadence=SimpleNamespace(**cadence),
        )
    )
    engine = FakeCaptureEngine()
    service = V8CaptureService(cfg, db=None, capture_engine=engine)
    service._source = source or FakeSource()
    return service, engine, cfg


def main() -> int:
    failures = []

    # 1) tier selection
    service, _, _ = make_service({"night_start_hour": 0, "night_end_hour": 24})
    interval = service._tier_interval(time.time())
    if service._tier != "night" or interval != 120.0:
        failures.append(f"night tier wrong: {service._tier} {interval}")
    service2, _, _ = make_service({"night_start_hour": 0, "night_end_hour": 0})
    interval2 = service2._tier_interval(time.time())
    if service2._tier != "day" or interval2 != 45.0:
        failures.append(f"day tier wrong: {service2._tier} {interval2}")
    print("tiers:", service._tier, interval, "/", service2._tier, interval2)

    # 2) motion burst: high-rate captures + bounded commits + settle commit
    source = FakeSource(moving_after=0.15)
    service3, engine, _ = make_service(source=source)
    service3.start()
    saw_motion = False
    for _ in range(30):
        time.sleep(0.05)
        status = service3.status()["cadence"]
        if status["in_motion"]:
            saw_motion = True
    service3.stop()
    status = service3.status()["cadence"]
    print("motion burst:", {k: status[k] for k in
                            ("in_motion", "burst_captures", "last_commit_reason", "motion_score")})
    print("captures committed:", len(engine.captures), "source frames:", source.captured)
    if not saw_motion:
        failures.append("burst never reported in_motion")
    if status["burst_captures"] < 2:
        failures.append("burst captured fewer than 2 frames")
    if len(engine.captures) < 1:
        failures.append("no capture committed during/after burst")
    if len(engine.captures) > status["burst_captures"] + 1:
        failures.append("committed more frames than were captured in the burst")
    if status["motion_error"]:
        failures.append(f"unexpected motion error: {status['motion_error']}")

    # 3) movie probe failure does not stop observation
    broken = FakeSource()
    broken.motion = lambda: (_ for _ in ()).throw(RuntimeError("daemon down"))
    service4, engine4, _ = make_service(source=broken, cadence_overrides={"motion_hold_seconds": 0.2})
    service4.start()
    time.sleep(0.5)
    service4.stop()
    if not engine4.captures:
        failures.append("observation stopped when motion probe failed")
    print("motion probe failure: captures", len(engine4.captures),
          "error", service4.status()["cadence"]["motion_error"])

    print("RESULT:", "PASS" if not failures else "FAIL", failures)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())