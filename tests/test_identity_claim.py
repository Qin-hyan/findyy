"""身份认领、历史回溯、撤销与拆分的集成测试。

场景是合成的，但走真实 SQLite / HTTP / pipeline 链路；不冒充真实设备数据。
"""

from __future__ import annotations

from test_identity_v2 import CUP_BBOX, VecEmbedder, make_frame, meta


def _pending_pipeline(api_client, *, accept=0.92, uncertain=0.5, margin=0.02):
    pipe = api_client.app.state.pipeline
    pipe.cfg.matching.accept_threshold = accept
    pipe.cfg.matching.uncertain_threshold = uncertain
    pipe.cfg.matching.match_margin = margin
    pipe.cfg.matching.history_auto_score = 0.80
    pipe.cfg.matching.history_auto_embedding = 0.80
    pipe.cfg.matching.history_match_margin = 0.04
    pipe.cfg.quality.enabled = False
    pipe.detector.annotations = [{"class_zh": "杯子", "confidence": 0.9, "bbox_px": CUP_BBOX}]
    return pipe


def _observe(pipe, iso: str):
    return pipe.observe(make_frame(), meta(iso)).detections[0]


def test_claim_new_object_backfills_same_identity(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder(
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0], [0.61, 0.79, 0.0, 0.0]]
    ).embed

    _observe(pipe, "2026-10-28T02:00:00Z")
    second = _observe(pipe, "2026-10-28T02:05:00Z")
    third = _observe(pipe, "2026-10-28T02:10:00Z")
    assert second["link_status"] == "ambiguous" and second["track_id"] is None
    assert third["link_status"] == "ambiguous" and third["track_id"] is None

    result = api_client.post(
        "/api/identity/claim",
        json={"pending_link_id": second["pending_link_id"], "name": "ESP32 盒子", "backfill": True},
    ).json()
    assert result["ok"] is True
    assert result["object_uid"].startswith("obj-")
    assert result["linked_observations"] >= 2
    object_id = result["object_id"]

    for detection_id in (second["detection_id"], third["detection_id"]):
        det = pipe.db.get_detection(int(detection_id))
        assert det["track_id"] == object_id
        assert det["link_method"] in {"claim_new", "history_backfill"}

    track = pipe.db.get_track(int(object_id))
    assert track["label"] == "ESP32 盒子"
    assert track["object_uid"] == result["object_uid"]
    assert pipe.db.track_sighting_count(int(object_id)) == 2
    assert api_client.get("/api/unknown").json()["count"] == 0

    # 同一 Object ID 出现在最近观察的检测与“我的物品”档案中。
    third_capture_id = int(pipe.db.get_detection(int(third["detection_id"]))["capture_id"])
    detail = api_client.get(f"/api/captures/{third_capture_id}").json()
    matched = next(d for d in detail["detections"] if d["detection_id"] == third["detection_id"])
    assert matched["track_id"] == object_id
    objects = api_client.get("/api/objects").json()["objects"]
    assert any(
        t.get("track_id") == object_id and t.get("label") == "ESP32 盒子"
        for t in objects
    )


def test_near_identical_pending_requires_user_not_silent_merge(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder(
        [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.707, 0.707, 0.0, 0.0]]
    ).embed
    _observe(pipe, "2026-10-28T02:00:00Z")
    _observe(pipe, "2026-10-28T02:05:00Z")
    pending = _observe(pipe, "2026-10-28T02:10:00Z")
    assert pending["link_status"] == "ambiguous"

    claimed = api_client.post(
        "/api/identity/claim",
        json={"pending_link_id": pending["pending_link_id"], "name": "第三个杯子"},
    ).json()
    # 与两个现有物品都同样接近：不能自动并进任何一条历史档案，而是建立第三个身份。
    assert claimed["created"] is True
    assert claimed["backfill"]["linked"] == 0
    assert len(pipe.db.active_tracks_for_class(pipe.class_ids["杯子"])) == 3
    det = pipe.db.get_detection(int(pending["detection_id"]))
    assert det["track_id"] == claimed["object_id"]


def test_undo_claim_restores_pending_and_does_not_leave_ghost_identity(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder([[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]]).embed
    _observe(pipe, "2026-10-28T02:00:00Z")
    pending = _observe(pipe, "2026-10-28T02:05:00Z")
    claimed = api_client.post(
        "/api/identity/claim",
        json={"pending_link_id": pending["pending_link_id"], "name": "ESP32 盒子"},
    ).json()
    object_id = int(claimed["object_id"])

    undone = api_client.post(f"/api/identity/claims/{claimed['claim_id']}/undo")
    assert undone.status_code == 200 and undone.json()["ok"] is True
    det = pipe.db.get_detection(int(pending["detection_id"]))
    assert det["track_id"] is None
    item = api_client.get("/api/unknown").json()["items"]
    assert any(row["pending_link_id"] == pending["pending_link_id"] for row in item)
    assert pipe.db.get_track(object_id)["status"] == "archived"


def test_split_moves_observation_to_new_object_without_touching_other_identity(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder(
        [[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]]
    ).embed
    first = _observe(pipe, "2026-10-28T02:00:00Z")
    second = _observe(pipe, "2026-10-28T02:05:00Z")
    object_id = int(first["track_id"])
    assert second["track_id"] == object_id

    split = api_client.post(
        f"/api/identity/objects/{object_id}/split",
        json={"detection_ids": [second["detection_id"]], "label": "另一个盒子"},
    ).json()
    assert split["ok"] is True
    new_id = int(split["object"]["object_id"])
    assert new_id != object_id
    assert pipe.db.get_detection(int(second["detection_id"]))["track_id"] == new_id
    assert pipe.db.get_detection(int(first["detection_id"]))["track_id"] == object_id
    assert pipe.db.get_track(new_id)["label"] == "另一个盒子"
