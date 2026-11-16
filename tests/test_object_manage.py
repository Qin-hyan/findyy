"""物品档案编辑 / 归档 / 恢复（用户管理自己建立的档案）。"""

from __future__ import annotations

import io

from PIL import Image


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), (80, 120, 160)).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _create(api_client, name="可编辑物品"):
    class_zh = sorted(api_client.app.state.pipeline.class_ids)[0]
    resp = api_client.post(
        "/api/objects",
        data={"name": name, "class_zh": class_zh, "description": "初始描述"},
        files={"image": ("cover.jpg", _jpeg(), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["object"]


def test_update_object_name_and_description(api_client):
    obj = _create(api_client)
    resp = api_client.patch(
        f"/api/objects/{obj['track_id']}",
        json={"name": "改名后的物品", "description": "新的描述"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["object"]["label"] == "改名后的物品"
    detail = api_client.get(f"/api/tracks/{obj['track_id']}").json()["track"]
    assert detail["label"] == "改名后的物品"
    assert detail["description"] == "新的描述"
    events = [e["kind"] for e in detail["events"]]
    assert "edited" in events


def test_archive_hides_from_active_but_keeps_data_and_restore(api_client):
    obj = _create(api_client, "待归档物品")
    log = api_client.post(
        f"/api/objects/{obj['track_id']}/logs", data={"body": "归档前日志"}
    ).json()["log"]
    resp = api_client.delete(f"/api/objects/{obj['track_id']}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "archived"

    active = api_client.get("/api/objects").json()["objects"]
    assert all(x["track_id"] != obj["track_id"] for x in active)
    archived = api_client.get("/api/objects?status=archived").json()["objects"]
    assert any(x["track_id"] == obj["track_id"] for x in archived)

    detail = api_client.get(f"/api/tracks/{obj['track_id']}")
    assert detail.status_code == 200
    assert detail.json()["track"]["status"] == "archived"
    logs = api_client.get(f"/api/objects/{obj['track_id']}/logs").json()["logs"]
    assert any(x["id"] == log["id"] for x in logs), "归档不能删除用户日志"

    restored = api_client.post(f"/api/objects/{obj['track_id']}/restore")
    assert restored.status_code == 200
    active_again = api_client.get("/api/objects").json()["objects"]
    assert any(x["track_id"] == obj["track_id"] for x in active_again)


def test_update_validation_and_missing(api_client):
    obj = _create(api_client)
    assert api_client.patch(f"/api/objects/{obj['track_id']}", json={"name": "  "}).status_code == 400
    assert (
        api_client.patch(f"/api/objects/{obj['track_id']}", json={"class_zh": "不存在"}).status_code
        == 400
    )
    assert api_client.patch("/api/objects/999999", json={"name": "x"}).status_code == 404
    assert api_client.delete("/api/objects/999999").status_code == 404
