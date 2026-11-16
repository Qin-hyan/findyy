"""本地服务 → 云端观测同步：隐私边界、发件箱重试、真实云端集成。"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from cloud.server.app import create_app as create_cloud_app
from cloud.server.config import CloudSettings
from findy.cloud_sync import CloudSyncClient
from findy.sources import CaptureMeta

TZ = ZoneInfo("Asia/Shanghai")


def make_frame() -> bytes:
    im = Image.new("RGB", (320, 240), (120, 120, 124))
    d = ImageDraw.Draw(im)
    d.rectangle((20, 100, 100, 190), fill=(150, 60, 50))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def meta(source: str = "upload", iso: str = "2026-11-16T01:00:00Z") -> CaptureMeta:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return CaptureMeta(
        source=source,
        source_ref="cloud-sync-test.jpg",
        camera_name="test",
        time_synced=True,
        time_source="client",
        captured_at_utc=iso,
        captured_at_local=dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        epoch_s=dt.timestamp(),
    )


def enable_cloud(config, *, consent: bool = True, token: str = "fdev_test") -> None:
    config.cloud.enabled = True
    config.cloud.consent = consent
    config.cloud.device_token = token
    config.cloud.base_url = "http://cloud-test"
    config.cloud.include_replay = False


class FakePost:
    def __init__(self, status: int = 201, body: str = "{}", raises: bool = False):
        self.status = status
        self.body = body
        self.raises = raises
        self.calls: list[dict] = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        if self.raises:
            raise ConnectionError("network down")
        return self.status, self.body


def _capture_one(pipeline) -> int:
    pipeline.cfg.quality.enabled = False
    result = pipeline.observe(make_frame(), meta())
    assert result.ok and result.detections
    return result.capture_id


# ---------------- 隐私与开关 ----------------


def test_disabled_by_default_skips_sync(pipeline):
    # 默认 cloud.enabled=False / consent=False：不应有任何网络调用或入队
    fake = FakePost()
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    capture_id = _capture_one(pipeline)
    result = sync.sync_capture(capture_id)
    assert result["skipped"] is True
    assert fake.calls == []
    assert pipeline.db.cloud_outbox_stats()["pending"] == 0


def test_consent_false_skips_sync(pipeline):
    enable_cloud(pipeline.cfg, consent=False)
    fake = FakePost()
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    capture_id = _capture_one(pipeline)
    result = sync.sync_capture(capture_id)
    assert result["skipped"] is True
    assert fake.calls == []


def test_missing_device_token_skips_sync(pipeline):
    enable_cloud(pipeline.cfg, token="")
    fake = FakePost()
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    capture_id = _capture_one(pipeline)
    assert sync.sync_capture(capture_id)["skipped"] is True
    assert fake.calls == []


def test_replay_source_not_uploaded_by_default(pipeline):
    enable_cloud(pipeline.cfg)
    fake = FakePost()
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    pipeline.cfg.quality.enabled = False
    result = pipeline.observe(make_frame(), meta(source="replay"))
    out = sync.sync_capture(result.capture_id)
    assert out["skipped"] is True
    assert fake.calls == []
    # 显式允许后才上传，并在 meta 里如实标明 replay（模拟数据）
    pipeline.cfg.cloud.include_replay = True
    out2 = sync.sync_capture(result.capture_id)
    assert out2["sent"] >= 1
    assert all(p["payload"]["meta"]["source_kind"] == "replay" for p in fake.calls)


# ---------------- 上传内容：只元数据 ----------------


def test_sync_uploads_metadata_only(pipeline):
    enable_cloud(pipeline.cfg)
    fake = FakePost(status=201)
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    capture_id = _capture_one(pipeline)
    out = sync.sync_capture(capture_id)
    assert out["sent"] == 2 and out["failed"] == 0
    assert len(fake.calls) == 2
    payload = fake.calls[0]["payload"]
    assert set(payload) == {
        "client_event_id", "category", "confidence", "captured_at",
        "object_ref", "region", "bbox", "meta",
    }
    text = str(payload).lower()
    for forbidden in ("image", "jpeg", "file_path", "crops", ".jpg", "base64", "http://127.0.0.1:8765"):
        assert forbidden not in text
    assert payload["meta"]["source_kind"] == "upload"
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer fdev_test"
    assert fake.calls[0]["url"].endswith("/api/v1/observations")
    # 重复同步不会重复上传（client_event_id 幂等）
    again = sync.sync_capture(capture_id)
    assert again["sent"] == 0
    assert len(fake.calls) == 2


def test_failure_is_recorded_and_retried(pipeline):
    enable_cloud(pipeline.cfg)
    fake = FakePost(raises=True)
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    capture_id = _capture_one(pipeline)
    out = sync.sync_capture(capture_id)
    assert out["failed"] == 2
    stats = pipeline.db.cloud_outbox_stats()
    assert stats["failed"] == 2 and "network down" in (stats["last_error"] or "")
    status = sync.status()
    assert status["configured"] is True
    assert status["outbox"]["failed"] == 2
    # 网络恢复后手动 flush 重试成功
    fake.raises = False
    fake.status = 201
    flushed = sync.flush()
    assert flushed["sent"] == 2
    assert pipeline.db.cloud_outbox_stats()["sent"] == 2


def test_http_error_kept_as_failed(pipeline):
    enable_cloud(pipeline.cfg)
    fake = FakePost(status=403, body='{"error":{"code":"CONSENT_REQUIRED"}}')
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, fake)
    capture_id = _capture_one(pipeline)
    out = sync.sync_capture(capture_id)
    assert out["failed"] == 2
    stats = pipeline.db.cloud_outbox_stats()
    assert "HTTP 403" in (stats["last_error"] or "")


# ---------------- 与真实云端服务的集成 ----------------


def test_end_to_end_local_to_cloud(pipeline, tmp_path):
    cloud_settings = CloudSettings(
        db_path=tmp_path / "cloud.sqlite",
        provisioning_key=None,
        token_pepper="",
    )
    cloud_client = TestClient(create_cloud_app(cloud_settings))

    reg = cloud_client.post(
        "/api/v1/devices/register",
        json={"display_name": "本地同步测试设备", "model": "ESP32-S3-EYE"},
    )
    assert reg.status_code == 201, reg.text
    device = reg.json()
    user = cloud_client.post("/api/v1/users", json={"display_name": "测试用户"}).json()
    bound = cloud_client.post(
        "/api/v1/devices/bind",
        json={"device_id": device["device_id"], "pairing_code": device["pairing_code"]},
        headers={"Authorization": f"Bearer {user['user_token']}"},
    )
    assert bound.status_code == 200, bound.text

    def post_to_cloud(url, headers, payload, timeout):
        path = urlsplit(url).path
        resp = cloud_client.post(path, headers=headers, json=payload)
        return resp.status_code, resp.text

    enable_cloud(pipeline.cfg, token=device["device_token"])
    sync = CloudSyncClient(pipeline.cfg, pipeline.db, post_to_cloud)
    capture_id = _capture_one(pipeline)
    out = sync.sync_capture(capture_id)
    assert out["sent"] == 2 and out["failed"] == 0

    listed = cloud_client.get(
        "/api/v1/observations",
        headers={"Authorization": f"Bearer {device['device_token']}"},
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["count"] == 2

    # 云端幂等：同 client_event_id 重复上报返回 deduplicated，不重复入库
    payload = fake_payload = sync.build_events(capture_id)[0]
    again = cloud_client.post(
        "/api/v1/observations",
        json=payload,
        headers={"Authorization": f"Bearer {device['device_token']}"},
    )
    assert again.status_code in {200, 201}
    assert again.json()["deduplicated"] is True
    assert fake_payload["client_event_id"]

# ---------------- API 层：默认关闭时状态可见、flush 安全 ----------------


def test_api_status_and_flush_default_off(api_client):
    status = api_client.get("/api/status").json()
    assert status["cloud"]["enabled"] is False
    assert status["cloud"]["configured"] is False
    flushed = api_client.post("/api/cloud/flush")
    assert flushed.status_code == 200
    assert flushed.json()["ok"] is True
    assert "outbox" in flushed.json()


def test_api_capture_reports_cloud_skip_when_disabled(api_client):
    body = api_client.post("/api/capture").json()
    assert body["ok"] is True
    assert body["cloud_sync"]["skipped"] is True
