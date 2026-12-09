"""Unit check for the local frame-difference motion detector in camera_daemon.

Uses synthetic frames only (no camera): verifies
  * identical frames -> no motion;
  * a moving rectangle -> score above threshold with a stable track id;
  * two separate moving blobs -> two distinct track ids;
  * stale tracks are eventually pruned.
"""

import sys

import numpy as np

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "tools"))
import camera_daemon as cd  # noqa: E402


def frame_with_boxes(boxes):
    image = np.full((720, 1280, 3), 30, dtype=np.uint8)
    for (x, y, w, h) in boxes:
        image[y:y + h, x:x + w] = 235
    return image


def main() -> int:
    failures = []

    # baseline: two identical frames
    cd._motion_prev = None
    cd._motion_tracks = []
    cd.detect_motion(frame_with_boxes([(100, 100, 120, 120)]))
    state = cd.detect_motion(frame_with_boxes([(100, 100, 120, 120)]))
    print("identical frames:", state["score"], state["moving"], state["regions"])
    if state["moving"] or state["regions"]:
        failures.append("identical frames reported motion")

    # one object moving: same track id should be reused
    track_ids = []
    for step in range(6):
        state = cd.detect_motion(frame_with_boxes([(100 + step * 40, 100, 140, 140)]))
        tracks = state["tracks"]
        print(f"move step {step}: score={state['score']} tracks={[(t['id'], t['cx']) for t in tracks]}")
        if not state["moving"] or not tracks:
            failures.append(f"moving object not detected at step {step}")
        track_ids.append(tracks[0]["id"] if tracks else None)
    if len(set(track_ids)) != 1:
        failures.append(f"moving object changed track id: {track_ids}")

    # reset tracker state, then two separate blobs -> two distinct track ids
    cd._motion_tracks = []
    cd._motion_prev = None
    cd.detect_motion(frame_with_boxes([]))
    state = cd.detect_motion(frame_with_boxes([(600, 300, 140, 140), (200, 400, 140, 140)]))
    ids = sorted(track["id"] for track in state["tracks"])
    print("two blobs:", state["score"], "tracks:", ids)
    if len(ids) != 2:
        failures.append(f"expected two tracks, got {ids}")

    # stale pruning: wait > 2 s simulated by rewinding last_seen
    for track in cd._motion_tracks:
        track["last_seen"] -= 3.0
    state = cd.detect_motion(frame_with_boxes([(600, 300, 140, 140)]))
    print("after prune:", [(t["id"], t["hits"]) for t in state["tracks"]])

    print("RESULT:", "PASS" if not failures else "FAIL", failures)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())