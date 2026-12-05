"""手动录入（enrollment）：用户把物品在镜头前转一圈，Fin'dy 记下它的多视图。

为什么需要
----------
自动识别有两个天然短板：小物体看不清、同一物品不同角度会被当成不同东西。
手动录入绕开这两点：**用户告诉系统"这是什么"，系统负责把各个角度都拍下来**。

流程
----
1. `start(name)`：开一个录入会话（内存里，带过期时间）；
2. `capture_frame(session_id)`：从 Pi 当前相机抓一帧，登记为一次观察
   （类别/名称由用户给定，置信度记 1.0 并标记为"用户声明"）；
3. 用户每转一个角度拍一帧（建议 6–12 帧）；
4. `finish(session_id)`：建物品（user_confirmed=True），把本次所有观察挂到它下面，
   用第一帧作为封面。

边界
----
* 只写 captures / observations / objects，不改 identity 候选逻辑；
* 录入期间**不调用云端**（省费用，且用户已经给出了名字）；
* 会话默认 10 分钟过期，避免内存泄漏。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from ..util import utc_now_iso

SESSION_TTL_S = 600.0
MAX_FRAMES = 24


@dataclass
class EnrollmentFrame:
    capture_id: int
    observation_uid: str
    image_path: str
    captured_at_utc: str


@dataclass
class EnrollmentSession:
    session_id: str
    name: str
    category: str | None = None
    created_at: float = field(default_factory=time.time)
    frames: list[EnrollmentFrame] = field(default_factory=list)
    finished: bool = False

    def expired(self, now: float | None = None) -> bool:
        return ((now or time.time()) - self.created_at) > SESSION_TTL_S

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "name": self.name,
            "category": self.category,
            "frame_count": len(self.frames),
            "finished": self.finished,
            "frames": [
                {"capture_id": f.capture_id, "captured_at_utc": f.captured_at_utc}
                for f in self.frames
            ],
        }


class EnrollmentService:
    """手动录入服务（线程安全；会话存在内存里）。"""

    def __init__(
        self,
        cfg: Any,
        db: Any,
        store: Any,
        capture_engine: Any,
        observation_engine: Any,
        source_getter: Callable[[], Any],
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.store = store
        self.capture_engine = capture_engine
        self.observations = observation_engine
        self.source_getter = source_getter
        self._sessions: dict[str, EnrollmentSession] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    def _gc(self) -> None:
        now = time.time()
        dead = [sid for sid, s in self._sessions.items() if s.expired(now) and not s.finished]
        for sid in dead:
            self._sessions.pop(sid, None)

    def start(self, *, name: str, category: str | None = None) -> dict[str, Any]:
        clean = (name or "").strip()
        if not clean:
            raise ValueError("请先给物品起个名字")
        with self._lock:
            self._gc()
            session_id = uuid.uuid4().hex[:12]
            session = EnrollmentSession(
                session_id=session_id, name=clean, category=(category or "").strip() or None
            )
            self._sessions[session_id] = session
        return session.to_dict()

    def get(self, session_id: str) -> EnrollmentSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError("录入会话不存在或已过期")
        if session.expired():
            self._sessions.pop(session_id, None)
            raise KeyError("录入会话已过期")
        return session

    def capture_frame(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session.finished:
            raise ValueError("该录入会话已完成")
        if len(session.frames) >= MAX_FRAMES:
            raise ValueError(f"最多 {MAX_FRAMES} 帧，请直接完成录入")

        source = self.source_getter()
        frame = source.capture()
        result = self.capture_engine.capture(
            frame.jpeg, frame.meta, enqueue=False, cloud_authorized=False
        )
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "抓拍失败")
        capture = result["capture"]
        capture_id = int(capture["id"])

        # 用户已声明类别：用整幅 bbox 生成一条观察，置信度记为 1.0
        created = self.observations.create_many(
            capture=capture,
            vision={
                "detections": [
                    {
                        "category": session.name,
                        "description": f"用户手动录入：{session.name}",
                        # 要求用户把物品放在画面中央：用中心区域裁切，
                        # 这样颜色/外观指纹取的是"物品本身"而不是整张桌面
                        "bbox": [0.25, 0.20, 0.75, 0.80],
                        "confidence": 1.0,
                        "identification_status": "identified",
                        "appearance_features": {"source": "enrollment"},
                    }
                ],
                "prompt_version": "enrollment-v1",
                "model_version": "user",
            },
            image=_load_image(capture.get("file_path")),
        )
        if not created:
            raise RuntimeError("登记观察失败")
        observation = created[0]
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE observations SET recognition_status='recognized', identity_status='enrolled'"
                " WHERE observation_uid=?",
                (observation["observation_uid"],),
            )
        item = EnrollmentFrame(
            capture_id=capture_id,
            observation_uid=str(observation["observation_uid"]),
            image_path=str(capture.get("file_path") or ""),
            captured_at_utc=str(capture.get("captured_at_utc") or utc_now_iso()),
        )
        session.frames.append(item)
        return {
            "ok": True,
            "session_id": session_id,
            "frame_count": len(session.frames),
            "capture_id": capture_id,
            "observation_uid": item.observation_uid,
        }

    def finish(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session.finished:
            raise ValueError("该录入会话已完成")
        if not session.frames:
            raise ValueError("还没有拍到任何帧")
        obj = self.store.create_object(
            display_name=session.name,
            category=session.category or session.name,
            description=f"用户手动录入（{len(session.frames)} 个角度）",
            user_confirmed=True,
            cover_path=session.frames[0].image_path or None,
        )
        with self.db.connect() as conn:
            for item in session.frames:
                self.store.assign_observation(
                    item.observation_uid,
                    obj["object_uid"],
                    identity_status="enrolled",
                    conn=conn,
                )
            self.store.add_event(
                event_type="object_enrolled",
                object_uid=obj["object_uid"],
                actor="user",
                payload={"frames": len(session.frames), "name": session.name},
                conn=conn,
            )
            self.store.refresh_object_summary(obj["object_uid"], conn=conn)
        session.finished = True
        result = {
            "ok": True,
            "object_uid": obj["object_uid"],
            "name": session.name,
            "observation_count": len(session.frames),
        }
        self._sessions.pop(session_id, None)
        return result


def _load_image(path: str | None):
    """把 capture 的图片读成 PIL（Observation Engine 需要原图做裁切/颜色）。"""
    from pathlib import Path

    from PIL import Image

    if not path:
        raise RuntimeError("capture 缺少图片路径")
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    if not candidate.is_file():
        raise RuntimeError(f"图片不存在：{candidate}")
    return Image.open(candidate).convert("RGB")