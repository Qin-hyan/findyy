"""HTTP end-to-end scenarios against an isolated app and fake VLM.

The VLM is simulated; these tests prove the persistence/identity/API wiring,
not real model accuracy.
"""

from __future__ import annotations

import io
import json

from PIL import Image, ImageDraw


def _jpeg(color=(150, 80, 60)) -> bytes:
    image = Image.new("RGB", (320, 240), (120, 120, 124))
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 100, 100, 190), fill=color)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _vision(category="测试盒子", color="红色"):
    return {
        "ok": True, "schema_valid": True, "provider": "fake", "model_id": "fake-vlm",
        "prompt_version": "v2", "latency_ms": 1,
        "background": {"description": "灰色桌面", "color": "灰色", "material": "木质"},
        "detections": [{
            "observation_candidate_id": "d1", "category": category,
            "description": f"{color}测试盒子", "appearance_features": {"color": color},
            "bbox": [0.05, 0.35, 0.35, 0.85], "confidence": 0.9,
            "identification_status": "identified", "uncertainty_reason": "",
        }],
        "uncertainty": "low", "evidence_level": "direct_visual", "error": None,
    }


def _upload(client, color=(150, 80, 60), iso="2026-11-23T01:00:00Z", auth=True):
    return client.post(
        "/api/v2/captures/upload",
        files={"file": ("x.jpg", _jpeg(color), "image/jpeg")},
        data={
            "captured_at_utc": iso,
            "source_type": "upload",
            "authorize_cloud": "true" if auth else "false",
            "process": "true",
        },
    )


def test_scene_a_confirmation_then_followup_links(api_client, monkeypatch):
    app = api_client.app
    app.state.v8.vision.vision_callable = lambda *a, **k: _vision()
    first = _upload(api_client, iso="2026-11-23T01:00:00Z")
    assert first.status_code == 200, first.text
    pending = api_client.get("/api/v2/pending").json()["items"]
    assert len(pending) == 1
    obs_uid = pending[0]["observation_uid"]
    claim = api_client.post(f"/api/v2/observations/{obs_uid}/claim", json={"name": "我的盒子"})
    assert claim.status_code == 200, claim.text
    object_uid = claim.json()["object_uid"]

    second = _upload(api_client, iso="2026-11-23T01:06:00Z")
    assert second.status_code == 200, second.text
    timeline = api_client.get(f"/api/v2/objects/{object_uid}/timeline").json()
    assert timeline["observation_count"] == 2
    assert len(api_client.get("/api/v2/objects").json()["objects"]) == 1


def test_scene_b_similar_objects_are_not_automatically_merged(api_client, monkeypatch):
    app = api_client.app
    app.state.v8.cfg.vision.v2_auto_link_existing = False
    app.state.v8.vision.vision_callable = lambda *a, **k: _vision(category="同款盒子")
    first = _upload(api_client, color=(160, 40, 40), iso="2026-11-23T01:00:00Z")
    assert first.status_code == 200
    pending = api_client.get("/api/v2/pending").json()["items"]
    obj1 = api_client.post(
        f"/api/v2/observations/{pending[0]['observation_uid']}/claim", json={"name": "盒子一"}
    ).json()

    second = _upload(api_client, color=(30, 50, 170), iso="2026-11-23T01:02:00Z")
    assert second.status_code == 200
    pending = api_client.get("/api/v2/pending").json()["items"]
    assert len(pending) == 1
    obj2 = api_client.post(
        f"/api/v2/observations/{pending[0]['observation_uid']}/claim", json={"name": "盒子二"}
    ).json()
    assert obj1["object_uid"] != obj2["object_uid"]
    assert len(api_client.get("/api/v2/objects").json()["objects"]) == 2


def test_scene_d_merge_split_and_audit(api_client, monkeypatch):
    app = api_client.app
    app.state.v8.cfg.vision.v2_auto_link_existing = False
    app.state.v8.vision.vision_callable = lambda *a, **k: _vision(category="可拆分盒子")
    first = _upload(api_client, iso="2026-11-23T01:00:00Z")
    p1 = api_client.get("/api/v2/pending").json()["items"][0]
    o1 = api_client.post(f"/api/v2/observations/{p1['observation_uid']}/claim", json={"name": "对象一"}).json()
    second = _upload(api_client, color=(20, 30, 200), iso="2026-11-23T01:02:00Z")
    p2 = api_client.get("/api/v2/pending").json()["items"][0]
    o2 = api_client.post(f"/api/v2/observations/{p2['observation_uid']}/claim", json={"name": "对象二"}).json()

    merged = api_client.post(
        f"/api/v2/objects/{o2['object_uid']}/merge", json={"source_object_uid": o1["object_uid"]}
    )
    assert merged.status_code == 200, merged.text
    detail = api_client.get(f"/api/v2/objects/{o2['object_uid']}").json()
    assert detail["object"]["status"] == "ACTIVE"
    assert len(detail["observations"]) == 2
    split = api_client.post(
        f"/api/v2/objects/{o2['object_uid']}/split",
        json={"observation_uids": [detail["observations"][0]["observation_uid"]], "name": "拆分对象"},
    )
    assert split.status_code == 200, split.text
    assert split.json()["new_object_uid"] != o2["object_uid"]
    events = api_client.get(f"/api/v2/objects/{o2['object_uid']}/events").json()["events"]
    assert any(e["event_type"] == "objects_merged" for e in events)
