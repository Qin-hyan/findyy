"""用户物品日志：文字/图片、编辑、软删除/硬删除、隐私路径不暴露、输入校验。"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from findy.sources import CaptureMeta
from findy.user_logs import MAX_IMAGE_BYTES, UserLogStore

TZ = ZoneInfo("Asia/Shanghai")


def _jpeg(size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (90, 120, 160)).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _frame() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (120, 120, 124)).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _meta() -> CaptureMeta:
    dt = datetime(2026, 10, 28, 2, 0, tzinfo=timezone.utc)
    return CaptureMeta(
        source="upload",
        source_ref="log-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc="2026-10-28T02:00:00Z",
        captured_at_local=dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


@pytest.fixture()
def object_id(pipeline):
    pipeline.cfg.quality.enabled = False
    result = pipeline.observe(_frame(), _meta())
    return int(result.detections[0]["track_id"])


@pytest.fixture()
def logs(config, db):
    return UserLogStore(db, config.data_dir, config)


def test_create_list_get_and_update(logs, object_id):
    log = logs.create(object_id=object_id, title="第一天", body="耳机放在显示器左边")
    assert log["object_id"] == object_id
    assert log["body"] == "耳机放在显示器左边"
    assert log["has_image"] is False
    listed = logs.list(object_id)
    assert len(listed) == 1 and listed[0]["id"] == log["id"]

    updated = logs.update(int(log["id"]), body="耳机后来挪到了右边", title="更新")
    assert updated["body"] == "耳机后来挪到了右边"
    assert updated["title"] == "更新"
    assert updated["updated_at_utc"] >= log["updated_at_utc"]


def test_image_saved_and_url_exposed_without_absolute_path(logs, object_id):
    log = logs.create(object_id=object_id, body="有图的日志", image=_jpeg())
    assert log["has_image"] is True
    assert log["image_url"].startswith(f"/api/objects/{object_id}/logs/")
    assert "image_path" not in log
    path = logs.image_file(int(log["id"]))
    assert path is not None and path.exists()
    assert path.read_bytes().startswith(b"\xff\xd8\xff")


def test_validation_errors(logs, object_id):
    with pytest.raises(ValueError):
        logs.create(object_id=object_id, body="   ")
    with pytest.raises(ValueError):
        logs.create(object_id=object_id, body="x" * 5000)
    with pytest.raises(ValueError):
        logs.create(object_id=object_id, body="坏图片", image=b"not-an-image")
    with pytest.raises(ValueError):
        logs.create(object_id=object_id, body="超大图片", image=b"\xff\xd8\xff" + b"x" * (MAX_IMAGE_BYTES + 1))
    with pytest.raises(KeyError):
        logs.create(object_id=999999, body="不存在物品")


def test_soft_delete_hides_but_keeps_row_and_image(logs, object_id):
    log = logs.create(object_id=object_id, body="准备删除", image=_jpeg())
    path = logs.image_file(int(log["id"]))
    assert logs.delete(int(log["id"])) is True
    assert logs.get(int(log["id"])) is None
    assert logs.list(object_id) == []
    raw = logs.get(int(log["id"]), include_deleted=True)
    assert raw is not None and raw["is_deleted"] is True
    assert path is not None and path.exists(), "软删除不能破坏用户图片"


def test_hard_delete_removes_row_and_owned_image(logs, object_id):
    log = logs.create(object_id=object_id, body="彻底删除", image=_jpeg())
    path = logs.image_file(int(log["id"]))
    assert logs.delete(int(log["id"]), hard=True) is True
    assert logs.get(int(log["id"]), include_deleted=True) is None
    assert path is not None and not path.exists()


def test_pin_and_related_event_fields_persist(logs, object_id):
    log = logs.create(object_id=object_id, body="固定日志", is_pinned=True)
    assert log["is_pinned"] is True
    updated = logs.update(int(log["id"]), is_pinned=False)
    assert updated["is_pinned"] is False
