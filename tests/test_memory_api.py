"""位置记忆/长期事件/用户日志 HTTP API（真实 FastAPI TestClient + 临时 SQLite）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from findy.util import utc_now_iso


def _new_detection(db, *, track_id: int, capture_id: int, class_id: int) -> int:
    return db.add_detection(
        {
            "capture_id": int(capture_id),
            "track_id": int(track_id),
            "class_id": int(class_id),
            "bbox_norm": "0.1,0.1,0.4,0.5",
            "bbox_px": "32,24,128,120",
            "conf": 0.9,
            "embedding": b"\x00" * 8,
            "color_hist": b"\x00" * 8,
            "link_score": 0.9,
            "link_method": "prototype",
            "link_status": "matched",
            "captured_at_utc": None,
            "created_at_utc": utc_now_iso(),
        }
    )


def test_memory_storage_api(api_client):
    got = api_client.get("/api/memory/storage")
    assert got.status_code == 200
    storage = got.json()["storage"]
    assert storage["eviction_policy"] == "FIFO"
    assert storage["max_storage_bytes"] > 0
    new_value = 2 * 1024 * 1024
    put = api_client.put("/api/memory/storage", json={"max_storage_bytes": new_value})
    assert put.status_code == 200
    assert put.json()["storage"]["max_storage_bytes"] == new_value
    bad = api_client.put("/api/memory/storage", json={"max_storage_bytes": 1})
    assert bad.status_code == 400


def test_user_logs_api_crud(api_client):
    cap = api_client.post("/api/capture").json()
    track_id = cap["detections"][0]["track_id"]
    image = b"\xff\xd8\xff" + b"\x00" * 64 + b"\xff\xd9"
    created = api_client.post(
        f"/api/objects/{track_id}/logs",
        data={"body": "今天把耳机放在显示器左边", "title": "耳机"},
        files={"image": ("a.jpg", image, "image/jpeg")},
    )
    assert created.status_code == 200, created.text
    log = created.json()["log"]
    assert log["has_image"] is True
    assert log["image_url"].startswith(f"/api/objects/{track_id}/logs/{log['id']}/image")

    listed = api_client.get(f"/api/objects/{track_id}/logs").json()
    assert [x["id"] for x in listed["logs"]] == [log["id"]]
    img = api_client.get(log["image_url"])
    assert img.status_code == 200 and img.content.startswith(b"\xff\xd8\xff")

    patched = api_client.patch(f"/api/logs/{log['id']}", json={"body": "改到右边了"})
    assert patched.status_code == 200
    assert patched.json()["log"]["body"] == "改到右边了"

    detail = api_client.get(f"/api/tracks/{track_id}").json()
    assert detail["track"]["logs"], "物品详情应包含用户日志"
    assert "memory_stats" in detail["track"]

    deleted = api_client.delete(f"/api/logs/{log['id']}")
    assert deleted.status_code == 200
    assert api_client.get(f"/api/logs/{log['id']}").status_code == 404
    assert api_client.get(f"/api/objects/{track_id}/logs").json()["logs"] == []


def test_long_term_move_event_api_and_dismiss(api_client):
    cap = api_client.post("/api/capture").json()
    det = cap["detections"][0]
    track_id = int(det["track_id"])
    capture_id = int(cap["capture_id"])
    db = api_client.app.state.db
    tracker = api_client.app.state.pipeline.memory_events
    object_row = db.get_track(track_id)
    class_id = int(object_row["class_id"])
    # 抓拍已自动写入 location baseline；从当前区域出发，避免首个“同区”调用被当成移动
    region_a = int(object_row.get("last_confirmed_region_id") or 1)
    region_b = 2 if region_a != 2 else 1
    name_a = db.region_name(region_a) or "区域A"
    name_b = db.region_name(region_b) or "区域B"

    base = "2026-10-29T00:00:00Z"
    tracker.on_confirmed_observation(
        object_id=track_id,
        detection_id=int(det["detection_id"]),
        capture_id=capture_id,
        region_id=region_a,
        region_name=name_a,
        observed_at_utc=base,
        confidence=0.9,
    )
    tracker.on_confirmed_observation(
        object_id=track_id,
        detection_id=int(det["detection_id"]),
        capture_id=capture_id,
        region_id=region_b,
        region_name=name_b,
        observed_at_utc="2026-10-30T00:00:00Z",
        confidence=0.9,
    )
    moved2 = datetime(2026, 10, 30, tzinfo=timezone.utc) + timedelta(days=300)
    det2 = _new_detection(db, track_id=track_id, capture_id=capture_id, class_id=class_id)
    event = tracker.on_confirmed_observation(
        object_id=track_id,
        detection_id=det2,
        capture_id=capture_id,
        region_id=region_a,
        region_name=name_a,
        observed_at_utc=moved2.isoformat().replace("+00:00", "Z"),
        confidence=0.9,
    )
    assert event is not None and event["gap_days"] == 300.0, (
        f"event={event} events={tracker.list_events()} track={db.get_track(track_id)}"
    )

    # 明确关联的日志会出现在事件详情
    log = api_client.post(
        f"/api/objects/{track_id}/logs",
        data={"body": "300 天前的耳机记录", "related_event_id": str(event["previous_event_id"])},
    ).json()["log"]

    resp = api_client.get("/api/memory/events/long-term")
    assert resp.status_code == 200
    events = resp.json()["events"]
    assert len(events) == 1
    assert events[0]["id"] == event["id"]
    assert events[0]["crop_url"].startswith("/api/detections/")
    assert events[0]["object_label"]

    detail = api_client.get(f"/api/memory/events/{event['id']}").json()["event"]
    assert any(x["id"] == log["id"] for x in detail["related_logs"])

    seen = api_client.post(f"/api/memory/events/{event['id']}/seen")
    assert seen.status_code == 200 and seen.json()["event"]["seen_at_utc"]
    dismissed = api_client.post(f"/api/memory/events/{event['id']}/dismiss")
    assert dismissed.status_code == 200
    assert api_client.get("/api/memory/events/long-term").json()["events"] == []


def test_memory_stats_api(api_client):
    cap = api_client.post("/api/capture").json()
    track_id = cap["detections"][0]["track_id"]
    resp = api_client.get(f"/api/memory/stats?object_id={track_id}")
    assert resp.status_code == 200
    stats = resp.json()["stats"]
    assert stats["based_on"] == "current_retained_samples"
    assert stats["sample_count"] >= 1  # 抓拍已写入位置学习样本
    assert "storage" in resp.json()
    missing = api_client.get("/api/memory/stats?object_id=999999")
    assert missing.status_code == 404
