"""首页“今天”摘要 API：窗口口径、统计、最新物品与事件。"""

from __future__ import annotations


def test_today_summary_empty(api_client):
    data = api_client.get("/api/summary/today").json()
    assert data["ok"] is True
    assert data["window"]["kind"] == "received_at_utc"
    assert data["captures"] == 0
    assert data["items_seen"] == 0
    assert data["new_items"] == 0
    assert data["pending_links"] == 0
    assert data["latest_items"] == []
    assert isinstance(data["duplicate_suspects"], int)
    assert "note" in data and "入库时间" in data["note"]


def test_today_summary_after_capture(api_client):
    first = api_client.post("/api/capture").json()
    assert first["ok"] is True
    data = api_client.get("/api/summary/today").json()
    assert data["captures"] == 1
    assert data["items_seen"] >= 1
    assert data["new_items"] >= 1
    assert data["last_capture_id"] == first["capture_id"]
    assert data["latest_items"], data
    item = data["latest_items"][0]
    assert item["track_id"] > 0
    assert item["crop_url"].startswith("/api/detections/")
    assert item["source_kind"] == "replay"  # 回放数据如实标注，不冒充真机
    assert data["recent_events"], "抓拍应产生 created 事件"

    second = api_client.post("/api/capture").json()
    assert second["ok"] is True
    data2 = api_client.get("/api/summary/today").json()
    assert data2["captures"] == 2


def test_today_summary_counts_pending_links(api_client):
    capture = api_client.post("/api/capture").json()
    assert capture["ok"] is True
    capture_id = capture["capture_id"]
    app_db = api_client.app.state.db
    with app_db.connect() as conn:
        det = conn.execute(
            "SELECT id, class_id FROM detections WHERE capture_id=? LIMIT 1", (capture_id,)
        ).fetchone()
        assert det is not None
        track = conn.execute("SELECT id FROM tracks LIMIT 1").fetchone()
        assert track is not None
        conn.execute(
            "UPDATE detections SET track_id=NULL, link_status='ambiguous', link_method='pending' WHERE id=?",
            (det["id"],),
        )
        conn.execute(
            "INSERT INTO pending_links(detection_id, capture_id, class_id, best_track_id, best_score,"
            " second_score, margin, reason, status, created_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?,'pending',?)",
            (
                det["id"],
                capture_id,
                det["class_id"],
                track["id"],
                0.79,
                0.72,
                0.07,
                "unit-test",
                "2026-11-16T04:00:00Z",
            ),
        )
    data = api_client.get("/api/summary/today").json()
    assert data["pending_links"] == 1
