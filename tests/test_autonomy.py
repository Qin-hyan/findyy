"""安装即用自动观察：暂停/恢复语义与回放隔离。"""

from __future__ import annotations

import time


def test_replay_source_never_pretends_to_auto_observe(api_client):
    # startup supervisor 看到 replay 必须只保留 STOPPED，不得开始自动采集。
    deadline = time.time() + 3
    service = {}
    while time.time() < deadline:
        service = api_client.get("/api/service/status").json()["service"]
        if service.get("state") == "STOPPED":
            break
        time.sleep(0.05)
    assert service.get("source") == "replay"
    assert service.get("running") is False
    assert "回放" in (service.get("degraded_reason") or "")


def test_pause_persists_and_stops_capture_then_resume_works(api_client):
    paused = api_client.post("/api/observe/pause", json={"paused": True})
    assert paused.status_code == 200
    body = paused.json()
    assert body["paused"] is True
    status = api_client.get("/api/status").json()
    assert status["observe"]["paused"] is True
    assert status["service"]["state"] == "PAUSED"
    assert status["service"]["running"] is False

    resumed = api_client.post("/api/observe/pause", json={"paused": False})
    assert resumed.status_code == 200
    status = api_client.get("/api/status").json()
    assert status["observe"]["paused"] is False
    assert status["service"]["running"] is True
    api_client.post("/api/service/stop")
