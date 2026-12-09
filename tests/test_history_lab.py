"""历史图片实验室：盘点、隔离批次、预览处理、断点状态。"""

from __future__ import annotations

import io
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from findy.history_lab import HistoryLab


def _make_history(root: Path, count: int = 4) -> None:
    start = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    for i in range(count):
        at = start + timedelta(seconds=i * 5)
        image = Image.new("RGB", (320, 240), (30, 30, 30))
        draw = ImageDraw.Draw(image)
        draw.rectangle((60 + i * 4, 80, 120 + i * 4, 150), fill=(80, 120, 180))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=90)
        p = root / f"{at.strftime('%Y%m%dT%H%M%S')}_{i:03d}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(buf.getvalue())
        side = p.with_suffix(".json")
        side.write_text(
            json.dumps(
                {
                    "meta": {"captured_at_utc": at.isoformat().replace("+00:00", "Z")},
                    "saved_at_utc": at.isoformat().replace("+00:00", "Z"),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )


def test_history_scan_and_preview_batch_is_isolated(config, db, tmp_path):
    root = tmp_path / "history"
    _make_history(root, 4)
    config.privacy.detect_faces = False
    config.privacy.detect_people = False
    config.privacy.detect_screens = False
    config.superres.enabled = False
    lab = HistoryLab(config, db, root)
    stats = lab.scan()
    assert stats.images == 4
    assert stats.json_sidecars == 4
    assert stats.median_interval_seconds == 5.0
    assert stats.total_bytes > 0
    batch = lab.create_batch(name="preview", limit=2, concurrency=1, mode="preview")
    assert batch["id"] > 0
    with db.connect() as conn:
        conn.execute("UPDATE history_batches SET status='running' WHERE id=?", (batch["id"],))
    paused = lab.pause(batch["id"])
    assert paused is not None and paused["status"] == "paused"
    lab.resume(batch["id"])
    deadline = time.time() + 8
    while time.time() < deadline:
        current = lab.batch(batch["id"])
        if current["status"] in {"done", "failed"}:
            break
        time.sleep(0.2)
    current = lab.batch(batch["id"])
    lab.stop()
    assert current["processed"] == 2
    assert current["succeeded"] == 2
    assert all(i["status"] == "done" for i in current["items"])
    payload = json.loads(current["items"][0]["result_json"])
    assert payload["privacy"]["passed"] is True
    assert payload["recognition"]["status"] == "preview_only"
    assert "privacy_image" in payload and Path(payload["privacy_image"]).exists()
    assert "enhanced_image" in payload and Path(payload["enhanced_image"]).exists()
    # 隔离：历史批次不写入实时 captures/tracks
    assert db.count_captures() == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 0


def test_history_cloud_batch_requires_explicit_authorization(config, db, tmp_path):
    root = tmp_path / "history2"
    _make_history(root, 2)
    lab = HistoryLab(config, db, root)
    with pytest.raises(ValueError, match="authorize_cloud"):
        lab.create_batch(name="cloud", limit=2, mode="cloud_vlm", authorize_cloud=False)
