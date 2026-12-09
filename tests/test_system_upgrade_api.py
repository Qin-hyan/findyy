"""端到端 API：持续采集状态、模型职责、系统事件、历史实验室、导航。"""

from __future__ import annotations

import time


def test_status_exposes_service_and_model_roles(api_client):
    body = api_client.get("/api/status").json()
    assert body["ok"] is True
    assert body["service"]["state"] in {"STOPPED", "RUNNING", "ERROR"}
    assert body["vision"]["primary"] == "vlm"
    assert body["vision"]["detector_mode"] == "optional"
    assert body["vision"]["embedder_mode"] == "optional"
    assert body["vision"]["privacy"]["fail_closed"] is True
    assert "processing" in body["vision"]


def test_service_start_status_stop_and_refresh(api_client):
    start = api_client.post("/api/service/start")
    assert start.status_code == 200
    body = start.json()
    assert body["ok"] is True and body["started"] is True
    assert body["service"]["state"] in {"RUNNING", "DEGRADED", "ERROR"}
    task_id = body["service"]["task_id"]
    assert task_id

    # 模拟页面刷新：从 /api/status 重新读取真实任务状态，而不是前端内存
    time.sleep(0.4)
    status = api_client.get("/api/status").json()
    assert status["service"]["task_id"] == task_id
    assert status["service"]["running"] is True

    latest = api_client.get("/api/tasks/latest").json()
    assert latest["task"]["id"] == task_id

    stop = api_client.post("/api/service/stop")
    assert stop.status_code == 200
    assert stop.json()["service"]["state"] == "STOPPED"


def test_system_events_are_not_user_logs(api_client):
    cap = api_client.post("/api/capture").json()
    assert cap["ok"] is True
    stream = api_client.get("/api/logs/stream?limit=20")
    assert stream.status_code == 200
    data = stream.json()
    assert data["ok"] is True
    assert "user_logs" in data and "system_events" in data
    assert any(e["kind"] == "system" for e in data["system_events"])
    # 系统事件不混入用户日志列表
    assert all("kind" not in row or row.get("kind") != "system" for row in data["user_logs"])


def test_history_lab_api_and_page(api_client):
    stats = api_client.get("/api/history/stats")
    assert stats.status_code == 200
    assert stats.json()["stats"]["images"] == 0
    page = api_client.get("/lab")
    assert page.status_code == 200
    assert "历史图片实验室" in page.text
    assert 'id="lab-form"' in page.text
    batches = api_client.get("/api/history/batches").json()
    assert batches["ok"] is True and batches["batches"] == []


def test_logs_page_nav_and_system_section(api_client):
    page = api_client.get("/logs")
    assert page.status_code == 200
    assert '<a href="/logs" data-nav="logs" class="is-active"' in page.text
    assert "/static/app.js" in page.text
    assert 'id="system-events"' in page.text
    assert "/api/logs/stream" in page.text


def test_fast_capture_saves_even_without_vlm_provider(api_client):
    before = api_client.get("/api/diagnostics/consistency").json()["latest_capture"]
    response = api_client.post("/api/capture/vlm")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["capture_id"] > 0
    assert body["vlm"]["ok"] is False
    assert body["warnings"]
    after = api_client.get("/api/diagnostics/consistency").json()["latest_capture"]
    assert after["id"] == body["capture_id"]
    assert after["id"] != (before or {}).get("id")


def test_vision_settings_require_provider_before_enable(api_client):
    got = api_client.get("/api/vision/settings")
    assert got.status_code == 200
    settings = got.json()["settings"]
    assert settings["auto_vlm_enabled"] is False
    # 测试环境未配置 Key，启用必须明确失败，不能假装成功
    denied = api_client.put("/api/vision/settings", json={"auto_vlm_enabled": True})
    assert denied.status_code == 409
    assert "VLM Provider" in denied.json()["detail"]


def test_diagnostics_counts_come_from_database(api_client):
    cap = api_client.post("/api/capture").json()
    diag = api_client.get("/api/diagnostics/consistency").json()
    assert diag["ok"] is True
    assert diag["latest_capture"]["id"] == cap["capture_id"]
    assert diag["object_groups"] >= 1
    assert diag["system_events"] >= 1
    assert diag["user_logs"] == 0
    assert isinstance(diag["notes"], list) and diag["notes"]
