"""最近观察按物品聚合、生命周期状态与习惯统计 API（TestClient + 临时库）。"""

from __future__ import annotations


def test_observe_items_groups_by_object_not_capture(api_client):
    cap = api_client.post("/api/capture").json()
    assert cap["ok"] is True
    response = api_client.get("/api/observe/items?limit=20&move_limit=3")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["items"], "至少应有一个已确认物品"
    item = data["items"][0]
    for key in (
        "object_id", "object_uid", "lifecycle_status", "movement_status", "case",
        "first_observation", "last_observation", "move_count", "moves",
    ):
        assert key in item
    assert item["first_observation"]["image_url"].startswith("/api/captures/")
    assert len(item["first_observation"]["bbox_norm"]) == 4
    assert item["move_count"] == 0
    assert item["moves"] == []


def test_movement_history_endpoint_returns_404_for_missing(api_client):
    response = api_client.get("/api/objects/999999/movements")
    assert response.status_code == 404


def test_lifecycle_status_lists_real_opportunity_evidence(api_client):
    api_client.post("/api/capture")
    response = api_client.get("/api/lifecycle/status")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert "last_opportunity" in data
    assert data["objects"]
    evidence = data["objects"][0]["evidence"]
    assert "valid_opportunities" in evidence
    assert "covered_days" in evidence
    assert "eligible" in evidence


def test_habits_api_uses_sessions_not_raw_frame_count(api_client):
    cap = api_client.post("/api/capture").json()
    track_id = cap["detections"][0]["track_id"]
    response = api_client.get(f"/api/objects/{track_id}/habits")
    assert response.status_code == 200
    habits = response.json()["habits"]
    assert habits["based_on"] == "effective_observation_sessions"
    assert habits["observation_count"] >= 1
    assert "连续帧数不直接等于停留时间" in habits["note"]
    assert response.json()["ai_inferences"] == []
