"""v8 architecture tests: pure VLM chain, Observation/Object separation, migration."""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from findy.config import Config
from findy.db import Database
from findy.refactor.capture import V8CaptureEngine
from findy.refactor.identity import ObjectIdentityEngine
from findy.refactor.memory import V8MemoryEngine
from findy.refactor.migrate import run_shadow_migration
from findy.refactor.observations import V8ObservationEngine
from findy.refactor.pipeline import V8VisionPipeline
from findy.refactor.runtime import V8Runtime
from findy.sources import CaptureMeta


def _jpeg(color=(150, 80, 60), size=(320, 240)) -> bytes:
    image = Image.new("RGB", size, (120, 120, 124))
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 100, 100, 190), fill=color)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _meta(iso: str = "2026-11-23T01:00:00Z") -> CaptureMeta:
    return CaptureMeta(
        source="upload",
        source_ref="v8-test.jpg",
        camera_name="v8-test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local="2026-11-23 09:00:00",
        device_id="test-device",
    )


def _fake_vision(*, category="红色盒子", bbox=None, confidence=0.9, background=True):
    def call(jpeg, cfg, capture_id=None):
        return {
            "ok": True,
            "schema_valid": True,
            "provider": "fake",
            "model_id": "fake-vlm",
            "model_version": "test",
            "prompt_version": "v2",
            "latency_ms": 8,
            "background": (
                {"description": "灰色桌面", "color": "灰色", "material": "木质",
                 "texture": "平滑", "confidence": 0.9}
                if background else {}
            ),
            "detections": [
                {
                    "observation_candidate_id": "d1",
                    "category": category,
                    "description": f"{category}可见外观",
                    "appearance_features": {"color": "红色"},
                    "bbox": bbox or [0.05, 0.35, 0.35, 0.85],
                    "confidence": confidence,
                    "identification_status": "identified" if confidence >= 0.5 else "unknown",
                    "uncertainty_reason": "" if confidence >= 0.5 else "低置信度",
                }
            ],
            "uncertainty": "low",
            "evidence_level": "direct_visual",
            "error": None,
        }
    return call


@pytest.fixture()
def v8(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "v8.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.privacy.use_yolo = False
    cfg.privacy.detect_faces = False
    cfg.privacy.detect_people = False
    cfg.privacy.detect_screens = False
    cfg.superres.enabled = False
    cfg.vision.v2_cloud_upload_authorized = True
    # 单测里多次处理间隔是 0 秒，关掉云端限流闸门；限流本身有专门用例覆盖
    cfg.vision.vlm_min_interval_seconds = 0
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    runtime = V8Runtime(cfg, db)
    return runtime


def _capture(runtime, color=(150, 80, 60), iso="2026-11-23T01:00:00Z"):
    return runtime.capture.capture(
        _jpeg(color), _meta(iso), enqueue=False, cloud_authorized=True
    )


def test_capture_creates_unresolved_observation_not_object(v8):
    result = _capture(v8)
    assert result["ok"] is True
    assert result["capture"]["pipeline_version"] == "v8"
    assert result["capture"]["original_path"] is None
    v8.vision.vision_callable = _fake_vision()
    processed = v8.vision.process_capture(result["capture_id"])
    assert processed["ok"] is True
    assert processed["count"] == 1
    observations = v8.store.list_observations(limit=10)
    assert len(observations) == 1
    assert observations[0]["identity_status"] == "unresolved"
    assert observations[0]["object_uid"] is None
    assert v8.store.list_objects() == []
    assert v8.store.vision_result_for_capture(result["capture_id"])["status"] == "ok"


def test_unknown_detection_is_kept_in_pending(v8):
    result = _capture(v8)
    v8.vision.vision_callable = _fake_vision(category="未知物品-模糊块", confidence=0.2)
    v8.vision.process_capture(result["capture_id"])
    pending = v8.identity.pending_items()
    assert len(pending) == 1
    assert pending[0]["recognition_status"] == "unknown"
    assert pending[0]["object_uid"] is None
    assert v8.store.list_objects() == []


def test_claim_creates_stable_object_and_links_history(v8):
    first = _capture(v8, iso="2026-11-23T01:00:00Z")
    v8.vision.vision_callable = _fake_vision()
    v8.vision.process_capture(first["capture_id"])
    second = _capture(v8, color=(152, 82, 62), iso="2026-11-23T01:05:00Z")
    v8.vision.process_capture(second["capture_id"])
    observations = v8.store.list_observations(limit=10)
    assert len(observations) == 2
    obs_uid = observations[-1]["observation_uid"] if observations[-1]["observed_at_utc"] <= observations[0]["observed_at_utc"] else observations[0]["observation_uid"]
    # choose the earlier observation explicitly
    obs_uid = sorted(observations, key=lambda o: o["observed_at_utc"])[0]["observation_uid"]
    claim = v8.identity.create_object_from_observation(obs_uid, name="ESP32 盒子")
    assert claim["object_uid"].startswith("obj-")
    obj = v8.store.get_object(claim["object_uid"])
    assert obj["status"] == "ACTIVE"
    assert obj["first_observation_uid"] == obs_uid
    timeline = v8.identity.object_timeline(claim["object_uid"])
    assert timeline["observation_count"] >= 1
    # The second unresolved observation is either auto-linked by the claim
    # backfill or retained as a candidate; both are valid, but it must never
    # create a second Object.
    assert len(v8.store.list_objects()) == 1


def test_backfill_includes_observations_assigned_to_another_object(v8):
    first = _capture(v8, iso="2026-11-23T01:00:00Z")
    v8.vision.vision_callable = _fake_vision(category="黑色盒子")
    v8.vision.process_capture(first["capture_id"])
    obs1 = v8.store.list_observations(limit=1)[0]
    obj1 = v8.identity.create_object_from_observation(obs1["observation_uid"], name="盒子 A")

    second = _capture(v8, color=(10, 10, 10), iso="2026-11-23T01:05:00Z")
    v8.vision.process_capture(second["capture_id"])
    obs2 = v8.store.list_observations(limit=1)[0]
    obj2 = v8.identity.create_object_from_observation(obs2["observation_uid"], name="盒子 B")
    assert obj2["object_uid"] != obj1["object_uid"]

    result = v8.identity.backfill(obj1["object_uid"], actor="test")
    assert result["reassign_candidates"] >= 1
    # Assigned observations are never silently moved.
    assert v8.store.get_observation(obs2["observation_uid"])["object_uid"] == obj2["object_uid"]


def test_merge_split_and_undo_are_audited(v8):
    cap1 = _capture(v8, iso="2026-11-23T01:00:00Z")
    v8.vision.vision_callable = _fake_vision()
    v8.vision.process_capture(cap1["capture_id"])
    cap2 = _capture(v8, iso="2026-11-23T01:05:00Z")
    v8.vision.process_capture(cap2["capture_id"])
    obs = sorted(v8.store.list_observations(limit=10), key=lambda o: o["observed_at_utc"])
    obj1 = v8.identity.create_object_from_observation(
        obs[0]["observation_uid"], name="合并源", backfill=False
    )
    obj2 = v8.identity.create_object_from_observation(
        obs[1]["observation_uid"], name="合并目标", backfill=False
    )
    merged = v8.identity.merge_objects(obj1["object_uid"], obj2["object_uid"])
    assert merged["moved_observations"] >= 1
    assert v8.store.get_object(obj1["object_uid"])["status"] == "MERGED"
    assert v8.store.get_observation(obs[0]["observation_uid"])["object_uid"] == obj2["object_uid"]

    split = v8.identity.split_object(obj2["object_uid"], [obs[0]["observation_uid"]], name="拆分物")
    assert split["new_object_uid"] != obj2["object_uid"]
    assert v8.store.get_observation(obs[0]["observation_uid"])["object_uid"] == split["new_object_uid"]
    events = v8.store.list_events(limit=100)
    assert any(e["event_type"] == "objects_merged" for e in events)
    assert any(e["event_type"] == "object_split" for e in events)

    # Use a dedicated claim to verify undo keeps the observation evidence.
    cap3 = _capture(v8, iso="2026-11-23T01:10:00Z")
    v8.vision.process_capture(cap3["capture_id"])
    o3 = v8.store.list_observations(limit=1)[0]
    c3 = v8.identity.create_object_from_observation(o3["observation_uid"], name="撤销物")
    undone = v8.identity.undo_claim(c3["claim_uid"])
    assert undone["ok"] is True
    assert v8.store.get_observation(o3["observation_uid"])["object_uid"] is None
    assert v8.db.get_capture(o3["capture_id"]) is not None


def test_subsequent_observation_links_confirmed_object(v8):
    first = _capture(v8, iso="2026-11-23T01:00:00Z")
    v8.vision.vision_callable = _fake_vision()
    v8.vision.process_capture(first["capture_id"])
    obs1 = v8.store.list_observations(limit=1)[0]
    obj = v8.identity.create_object_from_observation(obs1["observation_uid"], name="持续物品")
    second = _capture(v8, iso="2026-11-23T01:06:00Z")
    v8.vision.process_capture(second["capture_id"])
    observations = v8.store.list_observations(limit=10)
    linked = [o for o in observations if o["observation_uid"] != obs1["observation_uid"]]
    assert linked and linked[0]["object_uid"] == obj["object_uid"]
    assert v8.identity.object_timeline(obj["object_uid"])["observation_count"] >= 2


def test_same_class_different_objects_can_remain_separate(v8):
    v8.cfg.vision.v2_auto_link_existing = False
    first = _capture(v8, color=(160, 40, 40), iso="2026-11-23T01:00:00Z")
    v8.vision.vision_callable = _fake_vision(category="同款盒子")
    v8.vision.process_capture(first["capture_id"])
    obs1 = v8.store.list_observations(limit=1)[0]
    obj1 = v8.identity.create_object_from_observation(obs1["observation_uid"], name="盒子一")

    second = _capture(v8, color=(30, 50, 170), iso="2026-11-23T01:03:00Z")
    v8.vision.process_capture(second["capture_id"])
    obs2 = [o for o in v8.store.list_observations(limit=10) if o["observation_uid"] != obs1["observation_uid"]][0]
    # No silent merge: the second observation is still unresolved/candidate.
    assert v8.store.get_observation(obs2["observation_uid"])["object_uid"] is None
    obj2 = v8.identity.create_object_from_observation(obs2["observation_uid"], name="盒子二")
    assert obj2["object_uid"] != obj1["object_uid"]
    assert len(v8.store.list_objects()) == 2


def test_capture_records_source_and_privacy_without_original(v8):
    result = _capture(v8)
    cap = v8.db.get_capture(result["capture_id"])
    assert cap["source_kind"] == "upload"
    assert cap["privacy_status"] == "passed"
    assert cap["original_path"] is None
    assert cap["pipeline_version"] == "v8"


def test_v8_api_unauthorized_upload_does_not_call_vlm(api_config, monkeypatch):
    monkeypatch.setenv("FINDY_MOCK_ANNOTATIONS", json.dumps([]))
    from fastapi.testclient import TestClient
    from findy.api import create_app

    app = create_app(str(api_config))
    with TestClient(app) as client:
        response = client.post(
            "/api/v2/captures/upload",
            files={"file": ("x.jpg", _jpeg(), "image/jpeg")},
            data={
                "captured_at_utc": "2026-11-23T01:00:00Z",
                "source_type": "upload",
                "authorize_cloud": "false",
                "process": "true",
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True
        assert body["vision"]["skipped"] == "cloud_upload_not_authorized"
        capture_id = body["capture"]["id"]
        assert app.state.db.get_capture(capture_id)["processing_status"] == "skipped"
        assert app.state.v8.store.list_observations(limit=10) == []


def test_default_app_disables_legacy_write_and_never_initializes_owl_dino(api_config, tmp_path, monkeypatch):
    text = Path(api_config).read_text(encoding="utf-8")
    text = text.replace("architecture:\n  enabled: true\n  legacy_api_enabled: true", "architecture:\n  enabled: true\n  legacy_api_enabled: false")
    path = tmp_path / "v8_default.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("FINDY_MOCK_ANNOTATIONS", json.dumps([]))
    from fastapi.testclient import TestClient
    from findy.api import create_app

    app = create_app(str(path))
    assert app.state.pipeline.detector.name == "mock"
    assert app.state.pipeline.embedder.name == "hash"
    with TestClient(app) as client:
        assert client.post("/api/capture").status_code == 410
        assert client.post("/api/observe", files={"file": ("x.jpg", _jpeg(), "image/jpeg")}).status_code == 410
        status = client.get("/api/v2/status")
        assert status.status_code == 200
        assert status.json()["architecture"] == "v8"


def test_vision_result_v2_rejects_missing_confidence():
    from findy.refactor.models import validate_vision_payload

    obj, errors = validate_vision_payload(
        {
            "background": {"description": "桌面"},
            "detections": [
                {"observation_candidate_id": "d1", "category": "盒子", "bbox": [0.1, 0.1, 0.2, 0.2]}
            ],
            "uncertainty": "low",
            "evidence_level": "direct_visual",
        }
    )
    assert obj is None
    assert any("confidence" in e for e in errors)


def test_vision_engine_returns_background_and_structured_candidates(v8):
    from findy.refactor.vision import analyze_vision
    from findy.vlm.providers import VlmResult

    class FakeProvider:
        def generate(self, request):
            return VlmResult(
                provider="fake", model_id="fake-v2", ok=True, schema_valid=True,
                payload={
                    "background": {
                        "description": "浅木色桌面", "color": "浅木色", "material": "木质",
                        "texture": "木纹", "confidence": 0.9,
                    },
                    "detections": [{
                        "observation_candidate_id": "d1", "category": "白色键盘",
                        "description": "白色按键", "appearance_features": {"color": "白色"},
                        "bbox": [0.1, 0.2, 0.5, 0.7], "confidence": 0.84,
                        "identification_status": "identified", "uncertainty_reason": "",
                    }],
                    "uncertainty": "low", "evidence_level": "direct_visual",
                },
                latency_ms=5,
            )

        def close(self):
            pass

    result = analyze_vision(
        _jpeg(), v8.cfg,
        provider_override=("fake", {"model_id": "fake-v2"}, FakeProvider()),
    )
    assert result["ok"] is True
    assert result["background"]["color"] == "浅木色"
    assert result["detections"][0]["confidence"] == 0.84
    assert result["prompt_version"]


def test_replay_is_marked_replay_and_goes_through_privacy(v8):
    demo = Path(__file__).resolve().parent.parent / "data" / "demo_frames"
    if not demo.exists():
        pytest.skip("demo frames are not present")
    v8.cfg.capture.source = "replay"
    v8.cfg.capture.replay.dir = str(demo)
    v8.service.reset_source()
    result = v8.service.capture_once()
    assert result["ok"] is True
    cap = v8.db.get_capture(result["capture_id"])
    assert cap["source_kind"] == "replay"
    assert cap["privacy_status"] == "passed"
    assert cap["pipeline_version"] == "v8"


def test_refactor_modules_do_not_import_owl_or_dino():
    root = Path(__file__).resolve().parent.parent / "findy" / "refactor"
    forbidden = {"findy.detector", "findy.embedder", "findy.pipeline"}
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
            elif isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
        for module in imports:
            assert not any(module == bad or module.startswith(bad + ".") for bad in forbidden), (
                path.name, module
            )


def test_shadow_migration_is_idempotent(tmp_path, catalog):
    cfg = Config()
    cfg.app.db_path = str(tmp_path / "legacy.sqlite")
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO cameras(name, source, model, width, height, tz_name, created_at_utc)"
            " VALUES ('legacy','replay','x',0,0,'Asia/Shanghai','2026-01-01T00:00:00Z')"
        )
        camera_id = int(conn.execute("SELECT id FROM cameras WHERE name='legacy'").fetchone()[0])
        cls = conn.execute("SELECT id FROM object_classes LIMIT 1").fetchone()
        if cls is None:
            conn.execute(
                "INSERT INTO object_classes(name_zh,name_en,is_open_vocab) VALUES ('杯子','cup',1)"
            )
            class_id = int(conn.execute("SELECT id FROM object_classes LIMIT 1").fetchone()[0])
        else:
            class_id = int(cls[0])
        conn.execute(
            "INSERT INTO captures(camera_id,received_at_utc,file_path,image_width,image_height,"
            "image_bytes,time_source,status,pipeline_version) VALUES (?,?,?,?,?,?,?,?,?)",
            (camera_id, "2026-01-01T00:00:00Z", "x.jpg", 100, 100, 10, "manual", "ok", "legacy"),
        )
        cap_id = int(conn.execute("SELECT id FROM captures LIMIT 1").fetchone()[0])
        conn.execute(
            "INSERT INTO tracks(class_id,label,prototype,color_hist,prototype_n,first_seen_utc,"
            "last_seen_utc,last_capture_id,status,user_confirmed,created_at_utc,object_uid,"
            "first_capture_id,first_detection_id)"
            " VALUES (?,?,?,?,1,?,?,?, 'active',1,?,?,?,NULL)",
            (class_id, "旧杯子", np.ones(4, dtype=np.float32).tobytes(),
             np.ones(4, dtype=np.float32).tobytes(), "2026-01-01T00:00:00Z",
             "2026-01-01T00:00:00Z", cap_id,
             "2026-01-01T00:00:00Z", "obj-old-1", cap_id),
        )
        track_id = int(conn.execute("SELECT id FROM tracks LIMIT 1").fetchone()[0])
        conn.execute(
            "INSERT INTO detections(capture_id,track_id,class_id,region_name,bbox_norm,bbox_px,"
            "conf,created_at_utc) VALUES (?,?,?,?,?,?,?,?)",
            (cap_id, track_id, class_id, "未知", "0.1,0.1,0.3,0.3", "10,10,30,30", 0.9,
             "2026-01-01T00:00:00Z"),
        )
    first = run_shadow_migration(db, make_backup=False)
    second = run_shadow_migration(db, make_backup=False)
    assert first["legacy_tracks"] == 1
    assert first["observations"] == 1
    assert first["objects_active"] == 1
    assert second["skipped"] is True
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1


def test_v8_api_claim_and_timeline(api_config, monkeypatch):
    """Use the real app wiring with a fake VLM callable."""
    monkeypatch.setenv("FINDY_MOCK_ANNOTATIONS", json.dumps([]))
    from fastapi.testclient import TestClient
    from findy.api import create_app

    app = create_app(str(api_config))
    assert app.state.v8 is not None
    app.state.v8.vision.vision_callable = _fake_vision()
    with TestClient(app) as client:
        response = client.post(
            "/api/v2/captures/upload",
            files={"file": ("x.jpg", _jpeg(), "image/jpeg")},
            data={
                "captured_at_utc": "2026-11-23T01:00:00Z",
                "source_type": "upload",
                "authorize_cloud": "true",
                "process": "true",
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True
        assert body["vision"]["count"] == 1
        pending = client.get("/api/v2/pending")
        assert pending.status_code == 200
        items = pending.json()["items"]
        assert len(items) == 1
        obs_uid = items[0]["observation_uid"]
        claim = client.post(
            f"/api/v2/observations/{obs_uid}/claim", json={"name": "我的红盒"}
        )
        assert claim.status_code == 200, claim.text
        object_uid = claim.json()["object_uid"]
        detail = client.get(f"/api/v2/objects/{object_uid}")
        assert detail.status_code == 200
        assert detail.json()["object"]["display_name"] == "我的红盒"
        timeline = client.get(f"/api/v2/objects/{object_uid}/timeline")
        assert timeline.status_code == 200
        assert timeline.json()["observation_count"] == 1


# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 自动建物品（用户 2026-12-05 决定：不再逐个人工认领）
# ---------------------------------------------------------------------------
def _capture_and_process(runtime, iso="2026-12-05T01:00:00Z"):
    result = _capture(runtime, iso=iso)
    assert result["ok"] is True
    processed = runtime.vision.process_capture(result["capture_id"])
    assert processed["ok"] is True, processed
    return processed


def test_auto_create_disabled_keeps_observation_unresolved(v8):
    v8.cfg.vision.v2_auto_create_enabled = False
    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    _capture_and_process(v8)
    assert v8.store.list_objects(status="ACTIVE", limit=10) == []
    assert v8.store.unassigned_observations(limit=10)[0]["object_uid"] is None


def test_auto_create_creates_object_named_by_category(v8):
    v8.cfg.vision.v2_auto_create_enabled = True
    v8.cfg.vision.v2_auto_create_threshold = 0.6
    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    _capture_and_process(v8)

    objects = v8.store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1, "应自动建一个物品"
    assert objects[0]["display_name"] == "耳机盒"
    assert objects[0]["user_confirmed"] in (False, 0), "自动建立的物品应标记为非人工确认"
    assert objects[0]["observation_count"] >= 1


def test_auto_create_links_same_category_instead_of_duplicating(v8):
    v8.cfg.vision.v2_auto_create_enabled = True
    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    _capture_and_process(v8, iso="2026-12-05T01:00:00Z")
    _capture_and_process(v8, iso="2026-12-05T01:05:00Z")

    objects = v8.store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1, "同类物品应自动关联，而不是每帧新建一个"
    assert objects[0]["observation_count"] == 2


def test_auto_create_skips_low_confidence(v8):
    v8.cfg.vision.v2_auto_create_enabled = True
    v8.cfg.vision.v2_auto_create_threshold = 0.8
    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.5)
    _capture_and_process(v8)
    assert v8.store.list_objects(status="ACTIVE", limit=10) == []


def test_auto_create_skips_junk_category(v8):
    v8.cfg.vision.v2_auto_create_enabled = True
    v8.vision.vision_callable = _fake_vision(category="未知物品", confidence=0.95)
    _capture_and_process(v8)
    assert v8.store.list_objects(status="ACTIVE", limit=10) == []

# ---------------------------------------------------------------------------
# 云端识别限流（v8 链路此前没有间隔门槛，Pi 上实测每 47 秒一次真实调用）
# ---------------------------------------------------------------------------
def test_vision_interval_gate_skips_second_capture(v8):
    v8.cfg.vision.vlm_min_interval_seconds = 600
    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    first = _capture(v8, iso="2026-12-05T01:00:00Z")
    assert v8.vision.process_capture(first["capture_id"])["ok"] is True

    second = _capture(v8, iso="2026-12-05T01:01:00Z")
    result = v8.vision.process_capture(second["capture_id"])
    assert result.get("skipped") == "vlm_interval_gate"

    with v8.db.connect() as conn:
        rows = conn.execute("SELECT status FROM vision_results").fetchall()
    assert len(rows) == 1, "第二次不应产生真实的视觉调用记录"
    # 抓拍本身仍然入库，只是不做识别
    assert v8.db.get_capture(second["capture_id"])["processing_status"] == "skipped"


def test_vision_interval_gate_allows_when_disabled(v8):
    v8.cfg.vision.vlm_min_interval_seconds = 0
    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    first = _capture(v8, iso="2026-12-05T01:00:00Z")
    second = _capture(v8, iso="2026-12-05T01:01:00Z")
    assert v8.vision.process_capture(first["capture_id"])["ok"] is True
    assert v8.vision.process_capture(second["capture_id"])["ok"] is True
    with v8.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM vision_results").fetchone()["c"] == 2

# ---------------------------------------------------------------------------
# 变化区域裁剪识别（detail pass）：整图漏掉的小物体靠裁剪放大补回来
# ---------------------------------------------------------------------------
def test_detail_pass_creates_extra_observation(v8, monkeypatch):
    """整图识别返回空，但变化区域裁剪识别能补出「耳机盒」。"""
    v8.cfg.vision.vlm_detail_enabled = True
    v8.cfg.vision.v2_auto_create_enabled = True

    # 第一帧建立参照；第二帧右下方多出一个白色小方块
    base = Image.new("RGB", (640, 480), (200, 200, 200))
    with_box = base.copy()
    ImageDraw.Draw(with_box).rectangle((430, 320, 470, 360), fill=(252, 252, 252))

    def to_jpeg(img):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92)
        return buf.getvalue()

    first = v8.capture.capture(to_jpeg(base), _meta("2026-12-05T02:00:00Z"),
                               enqueue=False, cloud_authorized=True)
    v8.vision.vision_callable = _fake_vision(category="桌面", confidence=0.3)
    v8.vision.process_capture(first["capture_id"])

    # 第二次：整图识别什么也没看到
    def empty_vision(*a, **k):
        return {"ok": True, "schema_valid": True, "provider": "fake", "model_id": "m",
                "prompt_version": "v2", "latency_ms": 1,
                "background": {"description": "灰", "color": "灰", "material": "木"},
                "detections": [], "uncertainty": "low",
                "evidence_level": "direct_visual", "error": None}

    v8.vision.vision_callable = empty_vision

    calls = {"n": 0}

    def fake_detail(crop_jpeg, cfg, capture_id=None):
        calls["n"] += 1
        return {"ok": True, "provider": "fake", "model_id": "m",
                "raw_text": '{"objects":[{"category":"耳机盒","description":"白色小方盒",'
                            '"bbox":[0.2,0.2,0.8,0.8],"confidence":0.9}]}'}

    monkeypatch.setattr("findy.refactor.vision.analyze_detail", fake_detail)

    second = v8.capture.capture(to_jpeg(with_box), _meta("2026-12-05T02:05:00Z"),
                                enqueue=False, cloud_authorized=True)
    processed = v8.vision.process_capture(second["capture_id"])
    assert processed["ok"] is True
    assert calls["n"] >= 1, "应至少对一个变化区域做裁剪识别"

    objects = v8.store.list_objects(status="ACTIVE", limit=10)
    names = {o["display_name"] for o in objects}
    assert "耳机盒" in names, f"裁剪识别应补出耳机盒，实际: {names}"

# ---------------------------------------------------------------------------
# 外观嵌入：翻面/改名后仍认作同一件（不依赖真实 ONNX，注入假嵌入）
# ---------------------------------------------------------------------------
class _FakeEmbedding:
    """按图片主色给出确定性向量：同色→同向，不同色→近似正交。"""

    def __init__(self, cfg, mapping):
        self.cfg = cfg
        self.mapping = mapping  # color tuple -> vector

    def embed(self, image):
        from findy.refactor.appearance_embed import EmbeddingResult

        color = image.convert("RGB").resize((1, 1)).getpixel((0, 0))
        vec = self.mapping.get(color, [0.0, 0.0, 1.0])
        return EmbeddingResult(vector=list(vec), dim=len(vec), model_id="fake")


def _install_fake_embedding(v8, monkeypatch, mapping):
    v8.cfg.embedding.enabled = True
    v8.cfg.embedding.link_threshold = 0.9
    v8.cfg.embedding.score_weight = 0.2
    v8.cfg.vision.v2_auto_create_enabled = True
    fake = _FakeEmbedding(v8.cfg, mapping)
    monkeypatch.setattr(type(v8.observations), "embedder", property(lambda self: fake), raising=False)


def test_embedding_links_same_item_with_new_category(v8, monkeypatch):
    """第一次叫「耳机盒」，翻面后叫「白色充电盒」——应归到同一件。"""
    same = [1.0, 0.0, 0.0]
    _install_fake_embedding(v8, monkeypatch, {(200, 200, 200): same, (90, 90, 90): same})

    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    _capture_and_process(v8, iso="2026-12-06T01:00:00Z")
    assert len(v8.store.list_objects(status="ACTIVE", limit=10)) == 1

    v8.vision.vision_callable = _fake_vision(category="白色充电盒", confidence=0.9)
    _capture_and_process(v8, iso="2026-12-06T01:05:00Z")

    objects = v8.store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1, "外观指纹相同应归为同一件，而不是新建"
    assert objects[0]["observation_count"] == 2

def test_claim_merges_identical_pending(v8):
    """认领一条后，同款的待确认观察应被并入，不再留在待确认页。"""
    v8.vision.vision_callable = _fake_vision(category="像素风装饰品", confidence=0.9)
    for i in range(3):
        _capture_and_process(v8, iso=f"2026-12-06T02:0{i}:00Z")

    pending = v8.store.unassigned_observations(limit=20)
    assert len(pending) == 3, f"应先有 3 条待确认，实际 {len(pending)}"

    claimed = v8.identity.create_object_from_observation(
        pending[0]["observation_uid"], name="像素风装饰品"
    )
    assert claimed["ok"] is True
    merged = claimed.get("merged_identical") or {}
    backfill = claimed.get("backfill") or {}
    # 未开启外观嵌入时，认领不应仅凭类别把同类观察并掉（避免"两只不同瓶子"被合并）
    assert int(merged.get("merged") or 0) == 0, f"无指纹时不应自动合并，实际 {merged}"
    # 但历史回溯(backfill)可以命中，或用户手动合并时再处理
    handled = int(merged.get("merged") or 0) + int(backfill.get("linked") or 0)
    assert handled <= 3
    objects = v8.store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1
    assert objects[0]["observation_count"] == 3


def test_merge_identical_pending_works_without_backfill(v8):
    """关掉历史自动关联，只靠"同款合并"也要把重复条目清掉。"""
    v8.cfg.vision.v2_auto_link_existing = False
    v8.vision.vision_callable = _fake_vision(category="药瓶", confidence=0.9)
    for i in range(4):
        _capture_and_process(v8, iso=f"2026-12-06T03:0{i}:00Z")

    pending = v8.store.unassigned_observations(limit=20)
    assert len(pending) == 4

    claimed = v8.identity.create_object_from_observation(
        pending[0]["observation_uid"], name="药瓶"
    )
    merged = claimed.get("merged_identical") or {}
    assert int(merged.get("merged") or 0) == 0, "无指纹时认领不自动合并"
    manual = v8.identity.merge_identical_pending(claimed["object_uid"], allow_category_only=True)
    assert manual["merged"] == 3, f"手动合并应处理 3 条，实际 {manual}"
    assert v8.store.unassigned_observations(limit=20) == []


def test_merge_identical_endpoint(v8):
    uid = None
    v8.vision.vision_callable = _fake_vision(category="钥匙", confidence=0.9)
    _capture_and_process(v8, iso="2026-12-06T04:00:00Z")
    pending = v8.store.unassigned_observations(limit=5)
    claimed = v8.identity.create_object_from_observation(
        pending[0]["observation_uid"], name="钥匙"
    )
    uid = claimed["object_uid"]
    result = v8.identity.merge_identical_pending(uid)
    assert result["ok"] is True
    assert result["category"] == "钥匙"

def test_group_identical_pending_collapses_duplicates(v8):
    """待确认里同类多条应自动收敛成一件物品。"""
    v8.cfg.vision.v2_auto_link_existing = False
    v8.vision.vision_callable = _fake_vision(category="像素风装饰品", confidence=0.9)
    for i in range(5):
        _capture_and_process(v8, iso=f"2026-12-06T05:0{i}:00Z")
    assert len(v8.store.unassigned_observations(limit=20)) == 5

    plan = v8.identity.group_identical_pending(dry_run=True)
    assert plan["groups"][0]["category"] == "像素风装饰品"
    assert plan["groups"][0]["count"] == 5

    result = v8.identity.group_identical_pending()
    assert result["objects_created"] == 1
    assert result["pending_left"] == 0
    objects = v8.store.list_objects(status="ACTIVE", limit=10)
    assert len(objects) == 1
    assert objects[0]["display_name"] == "像素风装饰品"
    assert objects[0]["observation_count"] == 5

def test_embedding_saved_when_enabled(v8):
    """开启外观嵌入后，每条观察都应落一条指纹（用真实 MobileNetV2，存在则跑）。"""
    from pathlib import Path

    from findy.refactor.appearance_embed import AppearanceEmbedder

    model = Path("models/mobilenet_v2.onnx")
    if not model.is_file():
        import pytest as _pytest

        _pytest.skip("本地没有 ONNX 模型")

    v8.cfg.embedding.enabled = True
    probe = AppearanceEmbedder(v8.cfg)
    ok, reason = probe.available()
    if not ok:
        import pytest as _pytest

        _pytest.skip(f"嵌入不可用：{reason}")

    v8.vision.vision_callable = _fake_vision(category="耳机盒", confidence=0.9)
    _capture_and_process(v8)
    with v8.db.connect() as conn:
        rows = conn.execute("SELECT observation_uid, dim FROM observation_embeddings").fetchall()
    assert len(rows) == 1, "应保存一条外观指纹"
    assert rows[0]["dim"] == 1001


def test_local_fallback_used_when_cloud_fails(v8, monkeypatch):
    """云端失败时，开启兜底应改用本地识别，而不是直接记失败。"""
    from pathlib import Path

    if not Path("models/mobilenet_v2.onnx").is_file():
        import pytest as _pytest

        _pytest.skip("本地没有 ONNX 模型")

    v8.cfg.vision.local_fallback_enabled = True
    v8.cfg.vision.local_min_confidence = 0.0  # 测试里只要出结果即可

    def broken_cloud(*a, **k):
        return {"ok": False, "stage": "provider", "error": "网络错误: 连接超时"}

    v8.vision.vision_callable = broken_cloud
    _capture_and_process(v8)

    with v8.db.connect() as conn:
        row = conn.execute("SELECT provider FROM vision_results ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None
    assert row["provider"] == "local-mobilenet", "应记录为本地识别"
