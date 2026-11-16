"""用户主动创建物品档案（阶段 5 要求）：名称/类别/描述/照片，本地持久化。"""

from __future__ import annotations

import io

from PIL import Image


def _jpeg(color=(80, 120, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_create_user_object_with_cover(api_client):
    pipeline = api_client.app.state.pipeline
    class_zh = sorted(pipeline.class_ids)[0]
    created = api_client.post(
        "/api/objects",
        data={"name": "我的备用耳机", "class_zh": class_zh, "description": "放在显示器右边"},
        files={"image": ("cover.jpg", _jpeg(), "image/jpeg")},
    )
    assert created.status_code == 200, created.text
    obj = created.json()["object"]
    assert obj["label"] == "我的备用耳机"
    assert obj["user_created"] is True
    assert obj["cover_url"].endswith(f"/{obj['track_id']}/cover")

    listed = api_client.get("/api/objects").json()["objects"]
    assert any(x["track_id"] == obj["track_id"] for x in listed)
    assert listed[0]["user_created"] is True
    assert listed[0]["description"] == "放在显示器右边"

    cover = api_client.get(obj["cover_url"])
    assert cover.status_code == 200 and cover.content.startswith(b"\xff\xd8\xff")

    detail = api_client.get(f"/api/tracks/{obj['track_id']}").json()["track"]
    assert detail["description"] == "放在显示器右边"
    assert detail["cover_url"] == obj["cover_url"]
    assert detail["user_created"] is True


def test_create_object_validation(api_client):
    missing_image = api_client.post(
        "/api/objects",
        data={"name": "没照片", "class_zh": "杯子"},
    )
    assert missing_image.status_code == 400
    bad_class = api_client.post(
        "/api/objects",
        data={"name": "x", "class_zh": "不存在的类别"},
        files={"image": ("cover.jpg", _jpeg(), "image/jpeg")},
    )
    assert bad_class.status_code == 400
    empty_name = api_client.post(
        "/api/objects",
        data={"name": "   ", "class_zh": "杯子"},
        files={"image": ("cover.jpg", _jpeg(), "image/jpeg")},
    )
    assert empty_name.status_code == 400
