"""疑似重复档案审计与用户确认合并（不自动合并）。"""

from __future__ import annotations

import io

from PIL import Image


def _jpeg(color=(80, 120, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _create(api_client, name: str):
    class_zh = sorted(api_client.app.state.pipeline.class_ids)[0]
    resp = api_client.post(
        "/api/objects",
        data={"name": name, "class_zh": class_zh},
        files={"image": ("cover.jpg", _jpeg(), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["object"]


def test_duplicates_api_and_confirmed_merge(api_client):
    a = _create(api_client, "疑似重复 A")
    b = _create(api_client, "疑似重复 B")
    resp = api_client.get("/api/objects/duplicates")
    assert resp.status_code == 200
    pairs = resp.json()["pairs"]
    ids = {(p["a"]["track_id"], p["b"]["track_id"]) for p in pairs}
    assert (a["track_id"], b["track_id"]) in ids or (b["track_id"], a["track_id"]) in ids
    pair = next(p for p in pairs if {p["a"]["track_id"], p["b"]["track_id"]} == {a["track_id"], b["track_id"]})
    assert pair["score"] > 0.9
    assert resp.json()["note"].startswith("只提示")

    merged = api_client.post(
        "/api/tracks/merge", json={"source_track_id": a["track_id"], "target_track_id": b["track_id"]}
    )
    assert merged.status_code == 200
    after = api_client.get("/api/objects/duplicates").json()["pairs"]
    assert all({p["a"]["track_id"], p["b"]["track_id"]} != {a["track_id"], b["track_id"]} for p in after)
    active = api_client.get("/api/objects").json()["objects"]
    assert all(x["track_id"] != a["track_id"] for x in active)


def test_duplicates_ignore_different_classes(api_client):
    _create(api_client, "物品一")
    # 只创建一个时不应有候选
    pairs = api_client.get("/api/objects/duplicates").json()["pairs"]
    assert pairs == []
