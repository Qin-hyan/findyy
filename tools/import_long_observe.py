"""把 2 秒连续观察记录导入应用 captures 表，让 /observe、/timeline 看到真实最后帧。

- 不修改原图；只登记元数据（detections_count=0）。
- 用 sidecar 的 captured_at 作为观测时间，不伪造检测结果。
- 以 file_path 去重，可重复运行。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("data/long_observe/2s")
DB = Path("data/findy.sqlite")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> None:
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    existing = {
        str(row["file_path"])
        for row in con.execute("SELECT file_path FROM captures")
        if row["file_path"]
    }
    files = sorted(ROOT.rglob("*.jpg"))
    inserted = 0
    skipped = 0
    now = now_iso()
    for path in files:
        key = str(path)
        if key in existing:
            skipped += 1
            continue
        sidecar = path.with_suffix(".json")
        if not sidecar.exists():
            skipped += 1
            continue
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            m = meta.get("meta") or {}
            seq = int(m.get("device_seq") or 0)
            captured_utc = m.get("captured_at_utc") or meta.get("saved_at_utc")
            captured_local = m.get("captured_at_local")
            epoch = m.get("epoch_s")
            time_synced = 1 if m.get("time_synced") else 0
            time_source = m.get("time_source") or "device"
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
        except Exception:
            skipped += 1
            continue
        quality = json.dumps({
            "long_observe": True,
            "phase": "2s",
            "detections_skipped": True,
        }, ensure_ascii=False)
        con.execute(
            """INSERT INTO captures(
              camera_id, device_seq, device_seq_raw, captured_at_utc, captured_at_local,
              epoch_s, time_synced, time_source, received_at_utc, file_path,
              image_width, image_height, image_bytes, sha256, source_ref, source_kind,
              status, quality_json, detections_count
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (
                1, 1_000_000 + seq, seq, captured_utc, captured_local,
                epoch, time_synced, time_source, now, key,
                800, 600, len(data), digest, f"long_observe:2s:{path.name}", "esp32",
                "recorded", quality,
            ),
        )
        existing.add(key)
        inserted += 1
    con.commit()
    con.close()
    print(json.dumps({"files": len(files), "inserted": inserted, "skipped": skipped}, ensure_ascii=False))


if __name__ == "__main__":
    main()
