"""位置学习循环存储：额度、FIFO、保护样本、用户日志不受影响、统计随淘汰更新。"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from findy.position_memory import PositionMemoryStore
from findy.sources import CaptureMeta
from findy.user_logs import UserLogStore

TZ = ZoneInfo("Asia/Shanghai")


def _jpeg_bytes(size=(40, 40), color=(80, 120, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _frame() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (120, 120, 124)).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _meta(iso: str = "2026-10-28T02:00:00Z") -> CaptureMeta:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return CaptureMeta(
        source="upload",
        source_ref="position-memory-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local=dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


def _track_id(pipeline) -> int:
    pipeline.cfg.quality.enabled = False
    pipeline.cfg.memory.record_observations = False  # 测试手动控制样本/事件写入
    result = pipeline.observe(_frame(), _meta())
    assert result.ok and result.detections
    return int(result.detections[0]["track_id"])


@pytest.fixture()
def store(config, db):
    config.memory.default_storage_bytes = 4096
    config.memory.warning_threshold = 0.8
    return PositionMemoryStore(db, config.data_dir, config)


def test_storage_config_defaults_and_validation(store):
    cfg = store.storage_config()
    assert cfg["max_storage_bytes"] == 4096
    assert cfg["default_storage_bytes"] == 4096
    assert cfg["eviction_policy"] == "FIFO"
    assert cfg["used_storage_bytes"] == 0
    with pytest.raises(ValueError):
        store.set_max_storage_bytes(0)
    with pytest.raises(ValueError):
        store.set_max_storage_bytes(10**15)  # 超过 64GB 上限保护


def test_fifo_evicts_oldest_unprotected_and_keeps_latest(store, pipeline):
    object_id = _track_id(pipeline)
    blob = b"x" * 2000  # 存储层不校验图片格式；固定字节便于精确计算额度
    first = store.record_sample(
        object_id=object_id,
        detection_id=None,
        capture_id=None,
        region_id=None,
        region_name="桌面左侧",
        observed_at_utc="2026-01-01T00:00:00Z",
        roi_image=blob,
        feature_bytes=100,
    )
    second = store.record_sample(
        object_id=object_id,
        detection_id=None,
        capture_id=None,
        region_id=None,
        region_name="桌面中央",
        observed_at_utc="2026-01-02T00:00:00Z",
        roi_image=blob,
        feature_bytes=100,
    )
    rows = {int(r["id"]): r for r in store.list_samples(object_id)}
    assert len(rows) == 1
    kept = next(iter(rows.values()))
    assert int(kept["id"]) == second
    assert int(kept["protected"]) == 1
    assert first not in rows
    assert store.storage_config()["sample_count"] == 1


def test_explicitly_protected_sample_is_not_evicted(store, pipeline):
    object_id = _track_id(pipeline)
    with store.db.connect() as conn:
        conn.execute(
            "INSERT INTO position_samples(object_id, image_bytes, feature_bytes, region_name,"
            " observed_at_utc, created_at_utc, protected) VALUES (?,?,?,?,?,?,1)",
            (object_id, 2000, 100, "受保护证据", "2020-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO position_samples(object_id, image_bytes, feature_bytes, region_name,"
            " observed_at_utc, created_at_utc, protected) VALUES (?,?,?,?,?,?,0)",
            (object_id, 2000, 100, "可淘汰旧样本", "2021-01-01T00:00:00Z", "2021-01-01T00:00:00Z"),
        )
    evicted = store.enforce_quota()
    assert evicted["evicted"] >= 1
    with store.db.connect() as conn:
        protected = conn.execute(
            "SELECT COUNT(*) AS n FROM position_samples WHERE protected=1"
        ).fetchone()["n"]
        unprotected = conn.execute(
            "SELECT COUNT(*) AS n FROM position_samples WHERE protected=0"
        ).fetchone()["n"]
    assert protected == 1, "显式 protected=1 的样本不能被淘汰"
    assert unprotected == 0


def test_single_sample_larger_than_quota_kept_with_over_quota(store, pipeline):
    object_id = _track_id(pipeline)
    store.record_sample(
        object_id=object_id,
        detection_id=None,
        capture_id=None,
        region_id=None,
        region_name="大样本",
        observed_at_utc="2026-03-01T00:00:00Z",
        roi_image=b"y" * 5000,
        feature_bytes=1,
    )
    cfg = store.storage_config()
    assert cfg["over_quota"] is True
    assert cfg["sample_count"] == 1, "单条大于额度时保留，不应无限清理"


def test_raising_quota_limit_does_not_delete_data(store, pipeline):
    object_id = _track_id(pipeline)
    store.record_sample(
        object_id=object_id,
        detection_id=None,
        capture_id=None,
        region_id=None,
        region_name="A",
        observed_at_utc="2026-04-01T00:00:00Z",
        roi_image=b"z" * 100,
        feature_bytes=50,
    )
    before = store.sample_count()
    cfg = store.set_max_storage_bytes(10 * 1024 * 1024)
    assert cfg["max_storage_bytes"] == 10 * 1024 * 1024
    assert store.sample_count() == before


def test_stats_based_on_retained_samples_only(store, pipeline):
    object_id = _track_id(pipeline)
    for i in range(6):
        store.record_sample(
            object_id=object_id,
            detection_id=None,
            capture_id=None,
            region_id=1 if i < 3 else 2,
            region_name="桌面左侧" if i < 3 else "桌面右侧",
            observed_at_utc=f"2026-05-{i + 1:02d}T0{i % 4 + 8}:00:00Z",
            roi_image=b"s" * 2000,
            feature_bytes=50,
        )
    stats = store.stats(object_id)
    assert stats["based_on"] == "current_retained_samples"
    assert stats["sample_count"] == store.sample_count()
    assert stats["sample_count"] <= 6
    store.set_max_storage_bytes(4096)
    stats2 = store.stats(object_id)
    assert stats2["sample_count"] == store.sample_count()
    assert sum(stats2["region_counts"].values()) == stats2["sample_count"]
    if stats2["sample_count"] < 5:
        assert stats2["insufficient_samples"] is True


def test_user_logs_and_images_survive_fifo(store, pipeline, config):
    object_id = _track_id(pipeline)
    logs = UserLogStore(store.db, config.data_dir, config)
    log = logs.create(object_id=object_id, body="这是用户日志，不能被清理", image=_jpeg_bytes())
    image_path = logs.image_file(int(log["id"]))
    assert image_path is not None and image_path.exists()
    for i in range(20):
        store.record_sample(
            object_id=object_id,
            detection_id=None,
            capture_id=None,
            region_id=None,
            region_name=f"位置{i}",
            observed_at_utc=f"2026-06-{i + 1:02d}T00:00:00Z",
            roi_image=b"t" * 1200,
            feature_bytes=100,
        )
    store.enforce_quota()
    assert logs.get(int(log["id"])) is not None, "用户日志不能被 FIFO 清理"
    assert image_path.exists(), "用户日志图片不能被 FIFO 清理"
