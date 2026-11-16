"""Android 手机采集协议：source_type=android、device_id、时间戳、统一处理链路。"""

from __future__ import annotations

import io
import sqlite3

from PIL import Image


def _jpeg(size=(640, 480)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (90, 120, 160)).save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def test_android_upload_stores_source_and_device(api_client):
    resp = api_client.post(
        "/api/observe",
        files={"file": ("android.jpg", _jpeg(), "image/jpeg")},
        data={
            "source_type": "android",
            "device_id": "android-test-abc123",
            "captured_at_utc": "2026-11-17T01:20:00Z",
            "captured_at_local": "2026-11-17 09:20:00",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    cap = body["capture"]
    assert cap["source_kind"] == "android"
    assert cap["device_id"] == "android-test-abc123"
    assert cap["time_synced"] is True
    assert cap["captured_at_utc"] == "2026-11-17T01:20:00Z"

    db = api_client.app.state.db
    with db.connect() as conn:
        row = conn.execute(
            "SELECT source_kind, device_id, captured_at_utc, image_width, image_height "
            "FROM captures WHERE id=?",
            (body["capture_id"],),
        ).fetchone()
    assert row["source_kind"] == "android"
    assert row["device_id"] == "android-test-abc123"
    assert row["captured_at_utc"] == "2026-11-17T01:20:00Z"
    assert row["image_width"] > 0 and row["image_height"] > 0

    # 进入统一处理链路：有检测记录/来源可查询
    summary = api_client.get("/api/summary/today").json()
    assert summary["ok"] is True
    objects = api_client.get("/api/objects").json()["objects"]
    assert isinstance(objects, list)


def test_mobile_page_served(api_client):
    resp = api_client.get("/mobile")
    assert resp.status_code == 200
    html = resp.text
    assert "Findy 手机采集端" in html
    assert 'source_type", "android"' in html
    assert "capture=\"environment\"" in html


def test_android_source_validation(api_client):
    bad = api_client.post(
        "/api/observe",
        files={"file": ("bad.jpg", _jpeg(), "image/jpeg")},
        data={"source_type": "unknown-device"},
    )
    assert bad.status_code == 400
    # 默认仍为 upload，兼容旧调用方
    ok = api_client.post(
        "/api/observe", files={"file": ("up.jpg", _jpeg(), "image/jpeg")}
    )
    assert ok.status_code == 200
    assert ok.json()["capture"]["source_kind"] == "upload"
