"""身份关联 v2：top-2 margin、灰区挂起、类别解耦、合并原型、确认/拒绝、去重计数。

全部使用 MockDetector + 可控向量 Embedder，不依赖真实模型/设备。
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageDraw

from findy.db import Database
from findy.detector import MockDetector
from findy.matcher import decide_with_margin
from findy.pipeline import FindyPipeline
from findy.query import answer
from findy.sources import CaptureMeta

TZ = ZoneInfo("Asia/Shanghai")
CUP_BBOX = [20.0, 100.0, 100.0, 190.0]


def make_frame(color=(150, 60, 50), size=(320, 240)) -> bytes:
    im = Image.new("RGB", size, (25, 25, 28))
    d = ImageDraw.Draw(im)
    d.rectangle((20, 100, 100, 190), fill=color)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def meta(iso: str = "2026-10-28T02:00:00Z") -> CaptureMeta:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return CaptureMeta(
        source="upload",
        source_ref="unit-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local=dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


class VecEmbedder:
    """按队列返回固定 unit 向量；用完后返回零向量（便于测试灰区/新物品）。"""

    name = "vec"

    def __init__(self, vectors: list[list[float]]):
        self.queue = [np.asarray(v, dtype=np.float32) for v in vectors]

    def embed(self, crops) -> np.ndarray:
        out = []
        for _ in crops:
            if self.queue:
                vec = self.queue.pop(0)
            else:
                vec = np.zeros(4, dtype=np.float32)
            norm = float(np.linalg.norm(vec))
            out.append(vec / norm if norm > 0 else vec)
        return np.stack(out) if out else np.zeros((0, 4), dtype=np.float32)

    def load(self) -> None:
        return None

    def status(self) -> dict:
        return {"backend": self.name, "loaded": True}


def strict_pipeline(config, db, catalog, regions, vectors):
    """构造一个 close 阈值 + 有 margin 的管线，用于稳定复现灰区。"""
    config.matching.accept_threshold = 0.92
    config.matching.uncertain_threshold = 0.5
    config.matching.match_margin = 0.02
    # 本文件测的是身份关联逻辑，关闭质量门控避免合成暗图被跳过
    config.quality.enabled = False
    detector = MockDetector(catalog, [{"class_zh": "杯子", "confidence": 0.9, "bbox_px": CUP_BBOX}])
    pipe = FindyPipeline(config, db, catalog, detector, VecEmbedder(vectors), regions)
    pipe.initialize()
    return pipe


# ---------------- 纯函数：margin 判据 ----------------


def test_decide_with_margin_cases():
    assert decide_with_margin(0.90) == "matched"
    assert decide_with_margin(0.86) == "matched"
    assert decide_with_margin(0.75) == "ambiguous"
    assert decide_with_margin(0.40) == "new"
    # top1 与 top2 太接近：即使 best 超过 accept 也不强行匹配
    assert decide_with_margin(0.90, second_score=0.89) == "ambiguous"
    assert decide_with_margin(0.90, second_score=0.80) == "matched"
    # 阈值边界
    assert decide_with_margin(0.70, accept_threshold=0.70) == "matched"


# ---------------- 管线：灰区不再新建 track ----------------


def test_ambiguous_observation_is_pending_not_new_track(config, db, catalog, regions):
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    cup1 = next(d for d in first.detections if d["class"] == "杯子")
    assert cup1["link_status"] == "new"
    track_id = cup1["track_id"]

    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    cup2 = next(d for d in second.detections if d["class"] == "杯子")
    # 灰区：不新建物品、不强行匹配；观测挂起
    assert cup2["link_status"] == "ambiguous"
    assert cup2["track_id"] is None
    assert cup2["pending_link_id"] is not None
    assert any("挂起待确认" in w for w in second.warnings)
    assert pipe.db.track_sighting_count(track_id) == 1  # 未把灰区观测强行算到旧物品
    pending = pipe.db.list_pending_links(status="pending")
    assert len(pending) == 1 and int(pending[0]["detection_id"]) == int(cup2["detection_id"])
    # 没有新建 track
    assert len(pipe.db.active_tracks_for_class(pipe.class_ids["杯子"])) == 1


def test_rejecting_pending_creates_new_track(config, db, catalog, regions):
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]],
    )
    pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    cup2 = next(d for d in second.detections if d["class"] == "杯子")
    pending_id = int(cup2["pending_link_id"])

    det = pipe.db.get_detection(int(cup2["detection_id"]))
    emb = np.frombuffer(det["embedding"], dtype=np.float32)
    hist = np.frombuffer(det["color_hist"], dtype=np.float32)
    new_track_id = pipe.db.create_track(
        class_id=int(det["class_id"]),
        label="杯子",
        color=None,
        color_hex=det.get("color_hex"),
        prototype=emb,
        color_hist=hist,
        seen_iso=det.get("captured_at_utc"),
        capture_id=int(det["capture_id"]),
        region_id=det.get("region_id"),
        bbox_norm=det.get("bbox_norm"),
        user_confirmed=True,
    )
    pipe.db.attach_detection(int(det["id"]), new_track_id, 0.0, "pending_reject_new", "manual")
    pipe.db.resolve_pending_link(pending_id, "rejected", new_track_id)
    assert pipe.db.list_pending_links(status="pending") == []
    assert pipe.db.track_sighting_count(new_track_id) == 1
    assert len(pipe.db.active_tracks_for_class(pipe.class_ids["杯子"])) == 2


# ---------------- 类别解耦候选池 ----------------


def test_class_group_lets_identity_match_across_confusable_classes(config, db, catalog, regions):
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]],
    )
    # 第一帧检测成「键盘」，第二帧同一外观检测成「笔记本电脑」（类别抖动）
    pipe.detector.annotations = [{"class_zh": "键盘", "confidence": 0.9, "bbox_px": [20, 100, 100, 190]}]
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    keyboard_track = first.detections[0]["track_id"]
    assert first.detections[0]["link_status"] == "new"

    pipe.detector.annotations = [
        {"class_zh": "笔记本电脑", "confidence": 0.9, "bbox_px": [20, 100, 100, 190]}
    ]
    second = pipe.observe(make_frame(), meta("2026-10-28T02:05:00Z"))
    laptop = second.detections[0]
    # 跨类匹配必须留下痕迹：匹配到键盘 track 或进入灰区（跨类降权后 0.85*0.92 可能低于 accept）
    assert laptop["link_status"] in {"matched", "ambiguous"}
    if laptop["link_status"] == "matched":
        assert laptop["track_id"] == keyboard_track
    else:
        assert laptop["track_id"] is None
    # 候选池确实包含键盘类别（组内允许身份匹配）
    assert pipe.class_ids["键盘"] in pipe.class_group_ids["笔记本电脑"]
    assert set(pipe.class_group_ids["笔记本电脑"]) == {
        pipe.class_ids["键盘"],
        pipe.class_ids["笔记本电脑"],
    }


# ---------------- 合并：原型/颜色/时间 ----------------


def test_merge_tracks_recomputes_prototype_and_keeps_identity_matching(config, db, catalog, regions):
    pipe = strict_pipeline(
        config, db, catalog, regions,
        [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
    )
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    t1 = first.detections[0]["track_id"]
    second = pipe.observe(make_frame(color=(60, 60, 150)), meta("2026-10-28T02:05:00Z"))
    t2 = second.detections[0]["track_id"]
    assert t1 != t2

    pipe.db.merge_tracks(int(t2), int(t1))
    source = pipe.db.get_track(int(t2))
    target = pipe.db.get_track(int(t1))
    assert source["status"] == "merged"
    assert target["prototype_n"] == 2
    # 合并后的原型是两个 unit 向量的归一化加权（各 1 次观测 → 45° 方向）
    merged = np.frombuffer(target["prototype"], dtype=np.float32)
    assert abs(float(np.linalg.norm(merged)) - 1.0) < 1e-5
    assert abs(float(merged[0]) - 0.7071) < 1e-3
    assert target["first_seen_utc"] == "2026-10-28T02:00:00Z"
    assert target["last_seen_utc"] == "2026-10-28T02:05:00Z"
    events = pipe.db.track_events(int(t1), limit=10)
    assert any(e["kind"] == "merged" for e in events)
    # 观测已经归到 target
    assert pipe.db.track_sighting_count(int(t1)) == 2


def _make_track(pipe, capture_id: int, class_zh: str, prototype: list[float], label: str) -> int:
    class_id = pipe.class_ids[class_zh]
    vec = np.asarray(prototype, dtype=np.float32)
    vec = vec / float(np.linalg.norm(vec))
    return pipe.db.create_track(
        class_id=class_id,
        label=label,
        color=None,
        color_hex="#808080",
        prototype=vec,
        color_hist=np.zeros(24, dtype=np.float32),
        seen_iso="2026-10-28T02:10:00Z",
        capture_id=capture_id,
        region_id=None,
        bbox_norm="0.1,0.1,0.3,0.3",
    )


def test_duplicate_suspects_detects_similar_tracks_and_clears_after_merge(config, db, catalog, regions):
    pipe = strict_pipeline(config, db, catalog, regions, [[1.0, 0.0, 0.0, 0.0]])
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    t1 = int(first.detections[0]["track_id"])
    # 人为再建一条外观高度相似的第二条 track（模拟重复身份）
    t2 = _make_track(pipe, first.capture_id, "杯子", [0.99, 0.1, 0.0, 0.0], "杯子2")
    suspects = pipe.db.duplicate_track_suspects(threshold=0.9)
    assert any({s["track_a"], s["track_b"]} == {t1, t2} for s in suspects)
    pipe.db.merge_tracks(t2, t1)
    assert pipe.db.duplicate_track_suspects(threshold=0.9) == []


def test_count_answer_mentions_track_count_and_inferred_dedup(config, db, catalog, regions):
    pipe = strict_pipeline(config, db, catalog, regions, [[1.0, 0.0, 0.0, 0.0]])
    first = pipe.observe(make_frame(), meta("2026-10-28T02:00:00Z"))
    _make_track(pipe, first.capture_id, "杯子", [0.99, 0.1, 0.0, 0.0], "杯子2")
    result = answer(pipe.db, config, catalog, regions, "杯子有几个？")
    assert result["status"] == "found"
    assert "2 条" in result["answer"]
    assert "约为 1 件" in result["answer"] and "推断" in result["answer"]


# ---------------- API：pending 列表 / 确认 / 拒绝 ----------------


def _pending_pipeline(api_client, accept=0.92, uncertain=0.5, margin=0.02):
    pipe = api_client.app.state.pipeline
    pipe.cfg.matching.accept_threshold = accept
    pipe.cfg.matching.uncertain_threshold = uncertain
    pipe.cfg.matching.match_margin = margin
    pipe.cfg.quality.enabled = False  # 本文件测身份关联，不回放质量门控
    pipe.detector.annotations = [{"class_zh": "杯子", "confidence": 0.9, "bbox_px": CUP_BBOX}]
    return pipe


def test_pending_links_api_confirm(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder([[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]]).embed

    first = api_client.post("/api/capture").json()
    cup1 = next(d for d in first["detections"] if d["class"] == "杯子")
    track_id = cup1["track_id"]
    second = api_client.post("/api/capture").json()
    cup2 = next(d for d in second["detections"] if d["class"] == "杯子")
    assert cup2["link_status"] == "ambiguous" and cup2["track_id"] is None
    pending_id = cup2["pending_link_id"]

    listing = api_client.get("/api/links/pending").json()
    assert listing["count"] == 1 and listing["pending"][0]["pending_link_id"] == pending_id
    assert listing["pending"][0]["candidates"]

    confirmed = api_client.post(f"/api/links/{pending_id}/confirm", json={})
    assert confirmed.status_code == 200
    body = confirmed.json()
    assert body["track_id"] == track_id
    # 已落定：观测归属旧物品，pending 清空，轨迹观测数 +1
    detail = api_client.get(f"/api/tracks/{track_id}").json()
    assert detail["track"]["sightings"] == 2
    assert api_client.get("/api/links/pending").json()["count"] == 0
    # 重复确认返回 409（幂等语义：不重复产生副作用）
    again = api_client.post(f"/api/links/{pending_id}/confirm", json={})
    assert again.status_code == 409


def test_pending_links_api_reject_creates_new_track(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder([[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]]).embed

    api_client.post("/api/capture")
    second = api_client.post("/api/capture").json()
    pending_id = next(d for d in second["detections"] if d["class"] == "杯子")["pending_link_id"]

    rejected = api_client.post(
        f"/api/links/{pending_id}/reject", json={"create_new": True}
    )
    assert rejected.status_code == 200
    body = rejected.json()
    assert body["new_track_id"] is not None
    new_track = api_client.get(f"/api/tracks/{body['new_track_id']}").json()
    assert new_track["track"]["sightings"] == 1
    assert new_track["detections"][0]["link_status"] == "manual"
    objects = api_client.get("/api/objects").json()["objects"]
    assert len(objects) == 2


def test_status_reports_pending_and_identity_config(api_client):
    pipe = _pending_pipeline(api_client)
    pipe.embedder.embed = VecEmbedder([[1.0, 0.0, 0.0, 0.0], [0.6, 0.8, 0.0, 0.0]]).embed
    api_client.post("/api/capture")
    api_client.post("/api/capture")
    status = api_client.get("/api/status").json()
    identity = status["identity"]
    assert identity["pending_links"] == 1
    assert identity["match_margin"] == 0.02
    assert identity["class_groups"]
    assert isinstance(identity["duplicate_suspects"], list)
