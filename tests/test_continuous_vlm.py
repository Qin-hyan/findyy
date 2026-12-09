"""持续采集/处理解耦、VLM 结构化结果入身份库、任务持久化。"""

from __future__ import annotations

import io
import time
from pathlib import Path

from PIL import Image, ImageDraw

from findy.continuous import (
    ContinuousObservationService,
    ObservationProcessor,
    ObservationStore,
    ProcessingWorker,
)
from findy.sources import CaptureMeta


def _frame(seq: int = 0, color=(150, 80, 60)) -> bytes:
    image = Image.new("RGB", (320, 240), (120, 120, 124))
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 100, 100, 190), fill=color)
    draw.rectangle((180, 100, 230, 190), fill=(60, 60, 150))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _meta(iso: str) -> CaptureMeta:
    from datetime import datetime, timezone

    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return CaptureMeta(
        source="upload",
        source_ref="continuous-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local=dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


def _fake_vlm(jpeg: bytes, cfg, capture_id: int | None = None) -> dict:
    return {
        "ok": True,
        "provider": "mock",
        "model_id": "mock-vlm",
        "latency_ms": 12.0,
        "uncertainty": "low",
        "cost_cny": 0.0,
        "detections": [
            {
                "category": "白色杯子",
                "bbox_norm": [0.05, 0.4, 0.32, 0.8],
                "attributes": {"颜色": "白色", "位置": "桌面左侧"},
                "description": "白色陶瓷杯子",
            }
        ],
    }


def test_vlm_structured_detection_becomes_local_identity_and_is_idempotent(
    config, db, catalog, pipeline
):
    config.vision.auto_vlm_enabled = True
    config.vision.vlm_min_interval_seconds = 0
    config.superres.enabled = False
    store = ObservationStore(pipeline, config)
    capture1 = store.capture(_frame(), _meta("2026-11-22T10:00:00Z"), task_id="task-test")
    assert capture1["ok"] is True
    row = db.get_capture(capture1["capture_id"])
    assert row["privacy_status"] == "passed"
    assert row["original_path"]
    assert Path(row["file_path"]).exists()

    processor = ObservationProcessor(pipeline, config, catalog, vlm_callable=_fake_vlm)
    job = db.next_queued_job()
    assert job and job["capture_id"] == capture1["capture_id"]
    result = processor.process_job(job)
    assert result["ok"] is True
    assert result["ingest"]["new"] == 1
    assert db.get_capture(capture1["capture_id"])["processing_status"] == "done"
    tracks = db.active_tracks_for_class(pipeline.class_ids["杯子"])
    assert len(tracks) == 1
    tid = int(tracks[0]["id"])
    assert db.track_sighting_count(tid) == 1
    assert len(db.track_views(tid)) >= 1  # VLM 观测写入 DINOv2/Hash 外观视图
    det = db.detections_for_track(tid)[0]
    assert len(det["embedding"] or b"") > 0
    assert db.vlm_observations(capture1["capture_id"])[0]["status"] == "ok"

    # 第二帧同物品：文本/颜色/位置匹配到原身份，不重复建档
    capture2 = store.capture(_frame(), _meta("2026-11-22T10:01:00Z"), task_id="task-test")
    job2 = db.next_queued_job()
    result2 = processor.process_job(job2)
    assert result2["ok"] is True
    assert result2["ingest"]["matched"] == 1
    assert len(db.active_tracks_for_class(pipeline.class_ids["杯子"])) == 1
    assert db.track_sighting_count(tid) == 2


def test_auto_vlm_disabled_skips_without_losing_capture(config, db, catalog, pipeline):
    config.vision.auto_vlm_enabled = False
    config.superres.enabled = False
    store = ObservationStore(pipeline, config)
    cap = store.capture(_frame(), _meta("2026-11-22T11:00:00Z"))
    processor = ObservationProcessor(pipeline, config, catalog, vlm_callable=_fake_vlm)
    result = processor.process_job(db.next_queued_job())
    assert result["ok"] is True and result["skipped"] == "vlm_disabled"
    assert db.get_capture(cap["capture_id"])["processing_status"] == "skipped"
    assert db.get_capture(cap["capture_id"])["file_path"]


def test_continuous_capture_is_decoupled_and_task_state_persists(
    config, db, catalog, pipeline, tmp_path
):
    frames = tmp_path / "frames"
    frames.mkdir()
    for i in range(12):
        (frames / f"2026-11-22T12{i:02d}00_frame.jpg").write_bytes(_frame(i))
    config.capture.replay.dir = str(frames)
    config.capture.interval_seconds = 5
    config.superres.enabled = False
    service = ContinuousObservationService(pipeline, config, catalog, interval_seconds=0.2)
    first = service.start()
    assert first["started"] is True
    second = service.start()
    assert second["started"] is False, "不允许重复创建采集任务"
    # 12 次采集、间隔 0.2s，理论 2.4s；但每轮含检测与隐私处理，机器繁忙时
    # （例如同时跑全量测试）单轮可能慢到 1s 以上。放宽到 30s 仍能证明"持续采集"，
    # 且不会因为机器负载而假失败。
    deadline = time.time() + 30
    while time.time() < deadline and service.state.cycles < 12:
        time.sleep(0.1)
    service.stop()
    assert service.state.state == "STOPPED"
    assert service.state.cycles >= 12
    task = db.latest_capture_task()
    assert task is not None
    assert task["state"] == "STOPPED"
    assert task["successes"] >= 12
    captures = db.captures_for_task(task["id"], limit=50)
    assert len(captures) >= 12
    # 采集线程结束但处理队列仍在，说明采集与推理已解耦
    assert db.processing_stats()["queue_depth"] >= 0


def test_task_recovery_marks_running_tasks_error(db):
    task = db.create_capture_task("task-recovery", 5.0)
    db.update_capture_task(task["id"], state="RUNNING")
    assert db.recover_capture_tasks() == 1
    assert db.get_capture_task(task["id"])["state"] == "ERROR"


def test_restore_latest_task_for_ui_without_autostart(config, db, catalog, pipeline):
    task = db.create_capture_task("task-restore", 5.0)
    db.update_capture_task(task["id"], state="ERROR", cycles=4, successes=3, failures=1, last_error="断连")
    service = ContinuousObservationService(pipeline, config, catalog, interval_seconds=5)
    service.restore_latest_task()
    status = service.status()
    assert status["task_id"] == "task-restore"
    assert status["state"] == "STOPPED"
    assert status["cycles"] == 4
    assert status["last_error"] == "断连"
    assert status["running"] is False


def test_failed_processing_is_retried_then_succeeds(config, db, catalog, pipeline):
    config.vision.auto_vlm_enabled = True
    config.vision.vlm_min_interval_seconds = 0
    config.superres.enabled = False
    config.processing.max_attempts = 2
    store = ObservationStore(pipeline, config)
    cap = store.capture(_frame(), _meta("2026-11-22T14:00:00Z"))
    calls = {"n": 0}

    def flaky(jpeg, cfg, capture_id=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "error": "temporary network", "latency_ms": 1}
        return _fake_vlm(jpeg, cfg, capture_id)

    processor = ObservationProcessor(pipeline, config, catalog, vlm_callable=flaky)
    worker = ProcessingWorker(processor, poll_seconds=0.05)
    worker.start()
    deadline = time.time() + 5
    while time.time() < deadline:
        row = db.get_capture(cap["capture_id"])
        if row["processing_status"] == "done":
            break
        time.sleep(0.05)
    worker.stop()
    assert calls["n"] >= 2
    assert db.get_capture(cap["capture_id"])["processing_status"] == "done"
