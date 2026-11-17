"""跨物品的“物品日志”页：用户日志与系统观察事件分开。"""

from __future__ import annotations

import io

from PIL import Image


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (90, 120, 160)).save(buf, format="JPEG")
    return buf.getvalue()


def test_logs_page_and_api(api_client):
    cap = api_client.post("/api/capture").json()
    track_id = cap["detections"][0]["track_id"]
    created = api_client.post(
        f"/api/objects/{track_id}/logs",
        data={"body": "跨物品日志页验收文本", "title": "日志页"},
        files={"image": ("log.jpg", _jpeg(), "image/jpeg")},
    ).json()["log"]

    listing = api_client.get("/api/logs?limit=50")
    assert listing.status_code == 200
    logs = listing.json()["logs"]
    row = next(x for x in logs if x["id"] == created["id"])
    assert row["object_label"]
    assert row["image_url"].startswith("/api/objects/")
    assert row["object_id"] == track_id

    page = api_client.get("/logs")
    assert page.status_code == 200
    assert "物品日志" in page.text
    assert "系统自动观察事件分开保存" in page.text


def test_deleted_log_disappears_from_stream(api_client):
    cap = api_client.post("/api/capture").json()
    track_id = cap["detections"][0]["track_id"]
    log = api_client.post(
        f"/api/objects/{track_id}/logs", data={"body": "将被删除"}
    ).json()["log"]
    api_client.delete(f"/api/logs/{log['id']}")
    logs = api_client.get("/api/logs").json()["logs"]
    assert all(x["id"] != log["id"] for x in logs)
