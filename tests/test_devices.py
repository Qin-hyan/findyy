"""采集设备登记（本地清单，不是认证）。"""

from __future__ import annotations


def test_register_and_list_devices(api_client):
    resp = api_client.post(
        "/api/devices/register",
        json={"device_id": "android-dev-1", "label": "我的手机", "source_type": "android"},
    )
    assert resp.status_code == 200, resp.text
    device = resp.json()["device"]
    assert device["device_id"] == "android-dev-1"
    assert device["label"] == "我的手机"
    assert device["source_type"] == "android"
    assert resp.json()["auth"] == "local_registry_only"

    # 重复注册更新 label，不产生重复行
    again = api_client.post(
        "/api/devices/register",
        json={"device_id": "android-dev-1", "label": "改名手机", "source_type": "android"},
    )
    assert again.status_code == 200
    listed = api_client.get("/api/devices").json()["devices"]
    rows = [d for d in listed if d["device_id"] == "android-dev-1"]
    assert len(rows) == 1
    assert rows[0]["label"] == "改名手机"


def test_register_validation(api_client):
    assert (
        api_client.post("/api/devices/register", json={"device_id": "", "source_type": "android"}).status_code
        == 400
    )
    assert (
        api_client.post(
            "/api/devices/register", json={"device_id": "x", "source_type": "unknown"}
        ).status_code
        == 400
    )


def test_capture_with_registered_device_touches_last_seen(api_client):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (80, 120, 160)).save(buf, format="JPEG")
    reg = api_client.post(
        "/api/devices/register",
        json={"device_id": "android-dev-2", "label": "采集手机", "source_type": "android"},
    )
    before = reg.json()["device"]["last_seen_utc"]
    up = api_client.post(
        "/api/observe",
        files={"file": ("a.jpg", buf.getvalue(), "image/jpeg")},
        data={"source_type": "android", "device_id": "android-dev-2"},
    )
    assert up.status_code == 200
    devices = api_client.get("/api/devices").json()["devices"]
    row = next(d for d in devices if d["device_id"] == "android-dev-2")
    assert row["last_seen_utc"] >= before
