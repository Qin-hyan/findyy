"""本地服务 → 云端观测同步（阶段 4 第一步真实链路）。

职责边界与隐私约束：
- **默认关闭**：必须 `cloud.enabled=true` 且 `cloud.consent=true` 且配置设备令牌才会同步；
- **只上传元数据**：类别、置信度、归一化 bbox、区域、时间、来源种类、关联状态；
  绝不上传图像字节、文件名、绝对路径或用户原始桌面图；
- **回放/模拟数据默认不上云**（`include_replay=false`），避免把 DEMO_SIMULATED 当真实设备数据；
- 上传失败不影响本地抓拍：失败进入本地 SQLite 发件箱（`cloud_outbox`），
  下次抓拍/手动 flush 时重试，超过 `max_attempts` 后保留 failed 供排查，不无限重试；
- 云端侧另有设备认证、设备-用户绑定与可撤销授权；未绑定/撤销后服务端会 403，客户端如实记录。

本模块不做任何网络请求的隐式失败吞掉：错误写入 outbox.last_error 并通过 /api/status 暴露。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from .config import CloudConfig, Config
from .db import Database

log = logging.getLogger(__name__)

PostFn = Callable[[str, dict, dict, float], tuple[int, str]]


def _httpx_post(url: str, headers: dict, payload: dict, timeout: float) -> tuple[int, str]:
    import httpx

    resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
    return resp.status_code, resp.text[:500]


@dataclass
class SyncOutcome:
    attempted: int = 0
    sent: int = 0
    failed: int = 0
    skipped: int = 0

    def to_dict(self) -> dict:
        return {
            "attempted": self.attempted,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
        }


class CloudSyncClient:
    def __init__(
        self,
        cfg: Config,
        db: Database,
        post_fn: PostFn | None = None,
    ):
        self.cfg = cfg
        self.db = db
        self.cloud: CloudConfig = cfg.cloud
        self.post_fn = post_fn or _httpx_post

    # ---------------- 状态 ----------------
    @property
    def configured(self) -> bool:
        return bool(
            self.cloud.enabled
            and self.cloud.consent
            and self.cloud.base_url.strip()
            and self.cloud.device_token.strip()
        )

    @property
    def logs_configured(self) -> bool:
        """用户日志同步还需独立的用户令牌 + 显式 include_logs 开关。"""
        return bool(
            self.cloud.enabled
            and self.cloud.consent
            and self.cloud.include_logs
            and self.cloud.base_url.strip()
            and self.cloud.user_token.strip()
        )

    def _source_allowed(self, source_kind: str) -> bool:
        if source_kind == "esp32":
            return True
        if source_kind == "upload":
            return True  # 用户主动上传的图片，视为用户主动提供的数据（仍需 consent）
        if source_kind == "replay":
            return bool(self.cloud.include_replay)
        return False

    def status(self) -> dict:
        return {
            "enabled": bool(self.cloud.enabled),
            "configured": self.configured,
            "consent": bool(self.cloud.consent),
            "token_configured": bool(self.cloud.device_token.strip()),
            "user_token_configured": bool(self.cloud.user_token.strip()),
            "include_logs": bool(self.cloud.include_logs),
            "logs_configured": self.logs_configured,
            "base_url": self.cloud.base_url if self.cloud.enabled else None,
            "include_replay": bool(self.cloud.include_replay),
            "outbox": self.db.cloud_outbox_stats(),
        }

    # ---------------- 构造与入队 ----------------
    def build_events(self, capture_id: int) -> list[dict]:
        """把一次抓拍的检测结果转成云端观测事件（仅元数据）。不合格时返回空列表。"""
        if not self.configured:
            return []
        capture = self.db.get_capture(capture_id)
        if not capture:
            return []
        source_kind = str(capture.get("source_kind") or "unknown")
        if not self._source_allowed(source_kind):
            return []
        captured_at = capture.get("captured_at_utc") or capture.get("received_at_utc")
        if not captured_at:
            return []
        quality = _parse_json(capture.get("quality_json"))
        quality_flags = list((quality or {}).get("flags") or [])
        sha = str(capture.get("sha256") or f"capture{capture_id}")[:16]
        events: list[dict] = []
        for det in self.db.detections_for_capture(capture_id):
            try:
                bbox = [float(v) for v in str(det.get("bbox_norm") or "").split(",")]
            except (TypeError, ValueError):
                bbox = []
            track_id = det.get("track_id")
            payload = {
                "client_event_id": f"findy-{sha}-d{det['id']}",
                "category": det.get("name_zh") or "未知",
                "confidence": float(det.get("conf") or 0.0),
                "captured_at": captured_at,
                "object_ref": str(track_id) if track_id is not None else None,
                "region": det.get("region_name"),
                "bbox": bbox if len(bbox) == 4 else None,
                "meta": {
                    "source_kind": source_kind,
                    "time_synced": bool(capture.get("time_synced")),
                    "device_seq": capture.get("device_seq"),
                    "link_status": det.get("link_status"),
                    "link_score": det.get("link_score"),
                    "quality_flags": quality_flags,
                    "capture_sha256_prefix": sha,
                },
            }
            events.append(payload)
        return events

    def sync_capture(self, capture_id: int) -> dict:
        """抓拍后调用：入队并立即尝试 flush（失败不影响本地流程）。"""
        if not self.configured:
            return {
                **SyncOutcome().to_dict(),
                "ok": True,
                "skipped": True,
                "reason": "cloud sync 未启用或未授权",
            }
        events = self.build_events(capture_id)
        if not events:
            return {
                **SyncOutcome().to_dict(),
                "ok": True,
                "skipped": True,
                "reason": "该抓拍来源不允许上云（replay 默认不上云）",
            }
        for payload in events:
            self.db.enqueue_cloud_event(capture_id, payload["client_event_id"], payload)
        outcome = self.flush()
        return {"ok": True, "skipped": False, "enqueued": len(events), **outcome, "logs": self.sync_logs()}

    def sync_logs(self, limit: int = 20) -> dict:
        """把本地用户日志推到云端（仅文本；默认关闭，需 include_logs + 用户令牌）。

        不做本地日志发件箱：云端以 ``client_log_id`` 幂等，重复推送安全。
        """
        if not self.logs_configured:
            return {"attempted": 0, "sent": 0, "failed": 0, "skipped": True, "reason": "日志云同步未启用"}
        from .user_logs import UserLogStore

        url = self.cloud.base_url.rstrip("/") + "/api/v1/logs"
        headers = {
            "Authorization": f"Bearer {self.cloud.user_token}",
            "Content-Type": "application/json",
        }
        attempted = sent = failed = 0
        for item in UserLogStore(self.db, self.cfg.data_dir, self.cfg).list_all(
            limit=max(1, min(int(limit), 100))
        ):
            attempted += 1
            payload = {
                "client_log_id": f"findy-local-log-{item['id']}",
                "object_ref": str(item["object_id"]),
                "title": item.get("title"),
                "body": item.get("body") or "",
                "created_at": item["created_at_utc"],
            }
            try:
                code, body = self.post_fn(url, headers, payload, float(self.cloud.timeout_seconds))
            except Exception as exc:
                failed += 1
                log.warning("日志云同步失败 log=%s: %s", item["id"], exc)
                continue
            if 200 <= int(code) < 300:
                sent += 1
            else:
                failed += 1
                log.warning("日志云同步被拒绝 log=%s: HTTP %s %s", item["id"], code, str(body)[:200])
        return {"attempted": attempted, "sent": sent, "failed": failed, "skipped": False}

    # ---------------- 上传 ----------------
    def flush(self, limit: int = 20) -> dict:
        outcome = SyncOutcome()
        if not self.configured:
            outcome.skipped = len(self.db.pending_cloud_events(limit))
            return {**outcome.to_dict(), "outbox": self.db.cloud_outbox_stats()}
        url = self.cloud.base_url.rstrip("/") + "/api/v1/observations"
        headers = {
            "Authorization": f"Bearer {self.cloud.device_token}",
            "Content-Type": "application/json",
        }
        for item in self.db.pending_cloud_events(limit):
            if int(item.get("attempts") or 0) >= int(self.cloud.max_attempts):
                outcome.skipped += 1
                continue
            outcome.attempted += 1
            payload = item.get("payload") or {}
            try:
                code, body = self.post_fn(url, headers, payload, float(self.cloud.timeout_seconds))
            except Exception as exc:  # 断网/DNS/超时：记录真实错误，不吞
                error = f"{type(exc).__name__}: {exc}"
                self.db.mark_cloud_event(int(item["id"]), "failed", error)
                outcome.failed += 1
                log.warning("云端同步失败 event=%s: %s", item["client_event_id"], error)
                continue
            if 200 <= int(code) < 300:
                self.db.mark_cloud_event(int(item["id"]), "sent", None)
                outcome.sent += 1
            else:
                error = f"HTTP {code}: {str(body)[:300]}"
                self.db.mark_cloud_event(int(item["id"]), "failed", error)
                outcome.failed += 1
                log.warning("云端同步被拒绝 event=%s: %s", item["client_event_id"], error)
        return {**outcome.to_dict(), "outbox": self.db.cloud_outbox_stats()}


def _parse_json(raw: str | None) -> dict | None:
    if not raw:
        return None
    import json

    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None
