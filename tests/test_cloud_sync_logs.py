"""本地用户日志 → 云端：默认关闭、仅文本、用户令牌。"""

from __future__ import annotations

from findy.cloud_sync import CloudSyncClient
from findy.user_logs import UserLogStore

from tests.test_cloud_sync import FakePost, _capture_one, enable_cloud


def _make_log(pipeline) -> dict:
    capture_id = _capture_one(pipeline)
    det = pipeline.db.detections_for_capture(capture_id)[0]
    return UserLogStore(pipeline.db, pipeline.cfg.data_dir, pipeline.cfg).create(
        object_id=int(det["track_id"]), title="日志同步测试", body="只同步文本，不同步图片"
    )


def test_logs_sync_disabled_by_default(pipeline):
    fake = FakePost()
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    _make_log(pipeline)
    assert sync.sync_logs()["skipped"] is True
    assert fake.calls == []
    assert sync.status()["include_logs"] is False


def test_logs_sync_uses_user_token_and_no_image(pipeline):
    enable_cloud(pipeline.cfg)
    pipeline.cfg.cloud.user_token = "fusr_test"
    pipeline.cfg.cloud.include_logs = True
    log = _make_log(pipeline)
    fake = FakePost(status=201)
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    result = sync.sync_logs()
    assert result["sent"] == 1 and result["failed"] == 0
    call = fake.calls[0]
    assert call["url"].endswith("/api/v1/logs")
    assert call["headers"]["Authorization"] == "Bearer fusr_test"
    assert call["payload"]["client_log_id"] == f"findy-local-log-{log['id']}"
    assert call["payload"]["body"] == "只同步文本，不同步图片"
    assert "image" not in call["payload"] and "image_url" not in call["payload"]


def test_logs_sync_without_user_token_skips(pipeline):
    enable_cloud(pipeline.cfg)
    pipeline.cfg.cloud.include_logs = True
    fake = FakePost()
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    _make_log(pipeline)
    assert sync.sync_logs()["skipped"] is True
    assert fake.calls == []
