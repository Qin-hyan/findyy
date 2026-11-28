"""身份识别 v4：多视角、同款干扰、AMBIGUOUS 保护与稳定 Object ID。

全部为模拟向量 + MockDetector，属于离线验收，不冒充真实设备测试。
"""

from __future__ import annotations

import numpy as np

from test_identity_v2 import (
    CUP_BBOX,
    VecEmbedder,
    make_frame,
    meta,
    strict_pipeline,
)


def _pipe(config, db, catalog, regions, vectors):
    return strict_pipeline(config, db, catalog, regions, vectors)


def test_multi_view_recovers_novel_angle(config, db, catalog, regions):
    pipe = _pipe(
        config, db, catalog, regions,
        [
            [1.0, 0.0, 0.0, 0.0],  # 首见，建立主原型
            [0.0, 1.0, 0.0, 0.0],  # 新角度：与主原型正交，正常应判新物品
            [0.0, 1.0, 0.0, 0.0],  # 再次以该角度出现
        ],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    track_id = int(first.detections[0]["track_id"])
    det = pipe.db.get_detection(int(first.detections[0]["detection_id"]))
    # 模拟历史中已保存的第二视角（真实链路会在匹配后按多样性写入）
    pipe.db.add_track_view(
        track_id,
        np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),
        np.frombuffer(det["color_hist"], dtype=np.float32),
        detection_id=None,
        bbox_norm=det["bbox_norm"],
        observed_at_utc=det["captured_at_utc"],
    )
    third = pipe.observe(make_frame(), meta("2026-10-28T02:10:00Z"))
    cup = third.detections[0]
    assert cup["link_status"] == "matched"
    assert int(cup["track_id"]) == track_id
    assert "多视角" in cup["link_reason"]


def test_two_similar_items_are_not_merged(config, db, catalog, regions):
    pipe = _pipe(
        config, db, catalog, regions,
        [
            [1.0, 0.0, 0.0, 0.0],  # A
            [0.0, 1.0, 0.0, 0.0],  # B：同款不同实例
            [0.98, 0.2, 0.0, 0.0],  # A 的另一角度
            [0.2, 0.98, 0.0, 0.0],  # B 的另一角度
        ],
    )
    a = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z")).detections[0]
    b = pipe.observe(make_frame(), meta("2026-10-28T02:01:00Z")).detections[0]
    a2 = pipe.observe(make_frame(), meta("2026-10-28T02:02:00Z")).detections[0]
    b2 = pipe.observe(make_frame(), meta("2026-10-28T02:03:00Z")).detections[0]
    assert a["link_status"] == "new"
    assert b["link_status"] == "new"
    assert int(a2["track_id"]) == int(a["track_id"])
    assert int(b2["track_id"]) == int(b["track_id"])
    assert a["track_id"] != b["track_id"]
    assert len(pipe.db.active_tracks_for_class(pipe.class_ids["杯子"])) == 2


def test_ambiguous_observation_does_not_enter_existing_movement_history(config, db, catalog, regions):
    pipe = _pipe(
        config, db, catalog, regions,
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.707, 0.707, 0.0, 0.0],  # 与 A/B 都接近 → AMBIGUOUS
        ],
    )
    a = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z")).detections[0]
    pipe.observe(make_frame(), meta("2026-10-28T02:01:00Z"))
    amb = pipe.observe(make_frame(), meta("2026-10-28T02:02:00Z")).detections[0]
    assert amb["link_status"] == "ambiguous"
    assert amb["track_id"] is None
    with pipe.db.connect() as conn:
        moves = conn.execute(
            "SELECT COUNT(*) AS n FROM memory_events WHERE object_id=?", (int(a["track_id"]),)
        ).fetchone()["n"]
    assert moves == 0
    assert pipe.db.track_sighting_count(int(a["track_id"])) == 1


def test_object_uid_is_stable_and_first_observation_is_preserved(config, db, catalog, regions):
    pipe = _pipe(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.99, 0.1, 0.0, 0.0]],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    track_id = int(first.detections[0]["track_id"])
    first_cap = pipe.db.get_track(track_id)["first_capture_id"]
    uid = pipe.db.get_track(track_id)["object_uid"]
    second = pipe.observe(make_frame(), meta("2026-10-30T02:00:00Z"))
    assert int(second.detections[0]["track_id"]) == track_id
    track = pipe.db.get_track(track_id)
    assert track["object_uid"] == uid
    assert track["first_capture_id"] == first_cap
    assert track["first_bbox_norm"] == "0.06,0.42,0.31,0.79"


def test_same_object_keeps_identity_after_position_change(config, db, catalog, regions):
    pipe = _pipe(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.98, 0.2, 0.0, 0.0]],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    track_id = int(first.detections[0]["track_id"])
    pipe.detector.annotations = [
        {"class_zh": "杯子", "confidence": 0.9, "bbox_px": [250.0, 100.0, 290.0, 140.0]}
    ]
    second = pipe.observe(make_frame(), meta("2026-10-28T03:00:00Z"))
    cup = second.detections[0]
    assert cup["link_status"] == "matched"
    assert int(cup["track_id"]) == track_id
    assert cup["region"] != first.detections[0]["region"]


def test_identity_metrics_on_held_out_sequence(config, db, catalog, regions):
    """离线固定序列：不参与调参，只用于回归指标。"""
    pipe = _pipe(
        config, db, catalog, regions,
        [
            [1.0, 0.0, 0.0, 0.0],   # train A
            [0.0, 1.0, 0.0, 0.0],   # train B
            [0.94, 0.34, 0.0, 0.0], # held-out A
            [0.34, 0.94, 0.0, 0.0], # held-out B
            [0.0, 0.0, 1.0, 0.0],   # held-out new C
            [0.707, 0.707, 0.0, 0.0],  # held-out ambiguous
        ],
    )
    a = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z")).detections[0]
    b = pipe.observe(make_frame(), meta("2026-10-28T02:01:00Z")).detections[0]
    q1 = pipe.observe(make_frame(), meta("2026-10-28T02:02:00Z")).detections[0]
    q2 = pipe.observe(make_frame(), meta("2026-10-28T02:03:00Z")).detections[0]
    q3 = pipe.observe(make_frame(), meta("2026-10-28T02:04:00Z")).detections[0]
    q4 = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z")).detections[0]
    assert int(q1["track_id"]) == int(a["track_id"])
    assert int(q2["track_id"]) == int(b["track_id"])
    assert q3["link_status"] == "new"
    assert q4["link_status"] == "ambiguous"
    assert q4["track_id"] is None
    tracks = pipe.db.active_tracks_for_class(pipe.class_ids["杯子"])
    assert len(tracks) == 3  # A、B、C；无错误合并、无重复建档
    # 指标：4 个已确认身份查询中 2 个正确重识别、1 个新物品、1 个挂起。
    assert pipe.db.track_sighting_count(int(a["track_id"])) >= 1
    assert pipe.db.track_sighting_count(int(b["track_id"])) >= 1
