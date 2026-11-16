"""身份 v3：灰区挂起观测的“强证据自动落定”。

复用 test_identity_v2 的可控向量/管线构造；只验证自动确认的保守条件与审计事件。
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


def test_pending_for_track_lookup(config, db, catalog, regions):
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    track_id = first.detections[0]["track_id"]
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    assert second.detections[0]["link_status"] == "ambiguous"
    rows = pipe.db.pending_links_for_track(int(track_id))
    assert len(rows) == 1
    assert int(rows[0]["detection_id"]) == int(second.detections[0]["detection_id"])
    assert pipe.db.pending_links_for_track(99999) == []


def test_strong_reobservation_auto_confirms_pending(config, db, catalog, regions):
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [
            [1.0, 0.0, 0.0, 0.0],   # 第 1 帧：新建物品
            [0.6, 0.8, 0.0, 0.0],   # 第 2 帧：灰区挂起
            [1.0, 0.01, 0.0, 0.0],  # 第 3 帧：强匹配同一物品 → 自动落定
        ],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    track_id = first.detections[0]["track_id"]
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    pending_id = second.detections[0]["pending_link_id"]
    assert pending_id is not None

    third = pipe.observe(make_frame(), meta("2026-10-28T02:10:00Z"))
    cup3 = third.detections[0]
    assert cup3["link_status"] == "matched"
    assert cup3["track_id"] == track_id
    assert any("自动确认" in w for w in third.warnings)

    # 挂起已解决、观测已归入该物品、原型被该视图更新（sightings=3）
    assert pipe.db.list_pending_links(status="pending") == []
    row = pipe.db.get_pending_link(int(pending_id))
    assert row["status"] == "confirmed"
    assert int(row["resolved_track_id"]) == int(track_id)
    assert pipe.db.track_sighting_count(int(track_id)) == 3
    events = pipe.db.track_events(int(track_id), limit=20)
    confirmed = [e for e in events if e["kind"] == "link_confirmed"]
    assert confirmed
    assert confirmed[-1]["detail"]["method"] == "auto_corroborated"
    assert confirmed[-1]["detail"]["pending_link_id"] == int(pending_id)


def test_auto_corroborate_can_be_disabled(config, db, catalog, regions):
    config.matching.auto_corroborate = False
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0], [1.0, 0.01, 0.0, 0.0]],
    )
    pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    assert second.detections[0]["pending_link_id"] is not None
    pipe.observe(make_frame(), meta("2026-10-28T02:10:00Z"))
    # 未开启自动落定：挂起仍存在，等待用户确认
    assert len(pipe.db.list_pending_links(status="pending")) == 1


def test_auto_corroborate_respects_min_score(config, db, catalog, regions):
    config.matching.auto_corroborate_min_score = 1.01  # 任何分数都不够高
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0], [1.0, 0.01, 0.0, 0.0]],
    )
    pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    assert second.detections[0]["pending_link_id"] is not None
    pipe.observe(make_frame(), meta("2026-10-28T02:10:00Z"))
    assert len(pipe.db.list_pending_links(status="pending")) == 1


def test_auto_corroborate_does_not_cross_class(config, db, catalog, regions):
    """不同类别的挂起观测不应被自动确认（避免类别抖动导致错误合并）。"""
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0], [1.0, 0.01, 0.0, 0.0]],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    track_id = first.detections[0]["track_id"]
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    pending = pipe.db.get_pending_link(int(second.detections[0]["pending_link_id"]))
    # 人为把挂起观测改成另一类别（仍挂在同一 best_track 上）
    with pipe.db.connect() as conn:
        other_class = conn.execute(
            "SELECT id FROM object_classes WHERE name_zh != '杯子' AND context_only=0 LIMIT 1"
        ).fetchone()["id"]
        conn.execute(
            "UPDATE detections SET class_id=? WHERE id=?",
            (other_class, pending["detection_id"]),
        )
    third = pipe.observe(make_frame(), meta("2026-10-28T02:10:00Z"))
    assert third.detections[0]["link_status"] == "matched"
    assert len(pipe.db.list_pending_links(status="pending")) == 1  # 跨类别不自动确认
