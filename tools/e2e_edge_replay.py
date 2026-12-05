"""端到端回放：真实帧序列 → 事件 → 双图识别 → observations → 认领 → 中文提问 → 证据图。

为什么要有这个脚本
------------------
单测分别验证了检测、事件、入库、查询，但**没有一条用例把它们串起来**。
产品要"跑通"，必须能回答：给定一段真实桌面录像，系统是否会
① 检出变化 → ② 记录成物品观察 → ③ 被认领成物品 → ④ 用中文问得到带证据图的答案。

用法
----
    # 默认用"假识别"（不联网、不花钱），只验证链路
    python tools/e2e_edge_replay.py --clip tests/fixtures/ground_truth/videos/20261201_desk1b_s2

    # 指定物品名与提问
    python tools/e2e_edge_replay.py --clip <dir> --name 耳机盒 --query "我的耳机盒在哪"

    # 用真实云 VLM（会产生费用，需已在设置里启用 provider）
    python tools/e2e_edge_replay.py --clip <dir> --vision real

输出
----
JSON 报告 + 人类可读摘要；退出码 0 表示四步全部通过。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from findy.classes import load_catalog  # noqa: E402
from findy.config import Config  # noqa: E402
from findy.db import Database  # noqa: E402
from findy.edge.change_detection import ChangeDetectionConfig, ChangePipeline  # noqa: E402
from findy.edge.event_ingest import EventIngestor  # noqa: E402
from findy.edge.events import EventStore  # noqa: E402
from findy.query import answer  # noqa: E402
from findy.refactor.identity import ObjectIdentityEngine  # noqa: E402
from findy.zones import load_regions  # noqa: E402

CATALOG_PATH = REPO_ROOT / "config" / "objects.yaml"
ZONES_PATH = REPO_ROOT / "config" / "zones.yaml"


def build_config(root: Path) -> Config:
    cfg = Config()
    cfg.app.data_dir = str(root / "data")
    cfg.app.db_path = str(root / "data" / "findy.sqlite")
    cfg.app.images_dir = str(root / "data" / "images")
    cfg.app.crops_dir = str(root / "data" / "crops")
    return cfg


def fake_vision(event, det_name: str, confidence: float = 0.82) -> dict:
    """不联网的假识别：用事件区域当检测框，类别用命令行给的名称。"""
    regions = event.get("regions") or []
    x1 = y1 = 0.2
    x2 = y2 = 0.6
    if regions:
        r = regions[0]
        x1, y1 = float(r.get("x", 0.2)), float(r.get("y", 0.2))
        w, h = float(r.get("w", 0.4)), float(r.get("h", 0.4))
        x2, y2 = min(1.0, x1 + w), min(1.0, y1 + h)
    return {
        "ok": True,
        "schema_valid": True,
        "provider": "fake",
        "model_id": "fake-pair-v1",
        "detections": [
            {
                "category": det_name,
                "description": f"回放测试识别为{det_name}",
                "bbox": [x1, y1, x2, y2],
                "confidence": confidence,
                "identification_status": "recognized",
                "appearance_features": {"source": "e2e_replay"},
            }
        ],
        "same_object": False,
        "position_changed": True,
    }


def real_vision(event, cfg: Config) -> dict:
    from findy.edge.pair_vision import analyze_pair

    data_dir = Path(cfg.app.data_dir)
    before = (data_dir / event["before_path"]).read_bytes() if event.get("before_path") else b""
    after = (data_dir / event["after_path"]).read_bytes() if event.get("after_path") else b""
    if not before or not after:
        return {"ok": False, "stage": "keyframe", "error": "关键帧缺失"}
    return analyze_pair(before, after, cfg, event_uid=event["event_uid"])


def replay_clip(clip: Path, cfg: Config, db: Database, store: EventStore, *, fps: float,
                camera_id: int, data_dir: Path, det_name: str, vision_mode: str,
                query_text: str, max_events: int = 1) -> dict:
    frames = sorted(clip.glob("frame_*.jpg"))
    if not frames:
        raise SystemExit(f"片段里没有 frame_*.jpg：{clip}")

    pipe = ChangePipeline(ChangeDetectionConfig())
    events: list[dict] = []
    last_stable = None
    # 回放的时间基准：把"第 i 帧"映射到"刚刚过去的第 i/fps 秒"，
    # 这样事件时间戳是真实的墙钟时间（而不是 1970），证据图时间才说得通。
    base_epoch = time.time() - len(frames) / max(1.0, fps)
    for i, path in enumerate(frames):
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            continue
        ts = base_epoch + i / fps
        assessment, event = pipe.process(image, ts=ts)
        if not assessment.has_change and last_stable is None:
            last_stable = image
        if not assessment.has_change:
            last_stable = image
        if event is None or len(events) >= max_events:
            continue

        # 落关键帧：before 用变化前的稳定帧，after 用当前帧
        folder = data_dir / "events" / event.event_uid
        folder.mkdir(parents=True, exist_ok=True)
        before_img = last_stable if last_stable is not None else image
        cv2.imwrite(str(folder / "before.jpg"), before_img, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        cv2.imwrite(str(folder / "after.jpg"), image, [int(cv2.IMWRITE_JPEG_QUALITY), 90])

        row = store.create(
            event,
            camera_id=camera_id,
            before_path=f"events/{event.event_uid}/before.jpg",
            after_path=f"events/{event.event_uid}/after.jpg",
            privacy_status="passed",
            upload_authorized=True,
        )
        store.set_state(row.event_uid, "queued", processing_status="queued")
        events.append(dict(store.get(row.event_uid)))

    if not events:
        return {"ok": False, "stage": "detect", "error": "回放未检出任何事件",
                "frames": len(frames), "stats": pipe.snapshot()}

    event = events[0]
    vision = fake_vision(event, det_name) if vision_mode == "fake" else real_vision(event, cfg)
    if not vision.get("ok"):
        return {"ok": False, "stage": "vision", "error": vision.get("error"),
                "detected": len(events)}

    ingestor = EventIngestor(db, cfg, store, data_dir=data_dir, zones_file=ZONES_PATH)
    report = ingestor.ingest(event, vision)
    if not report.ok:
        return {"ok": False, "stage": "ingest", "error": report.error}

    # 认领：模拟用户在 /unknown 页面点一下，给它起名
    identity = ObjectIdentityEngine(cfg, db)
    claimed = identity.create_object_from_observation(
        report.observation_uids[0], name=det_name, category=det_name
    )

    # 中文提问
    catalog = load_catalog(CATALOG_PATH)
    regions = load_regions(ZONES_PATH)
    reply = answer(db, cfg, catalog, regions, query_text)
    results = reply.get("results") or []
    evidence = results[0].get("evidence_image_url") if results else None
    evidence_ok = False
    if results:
        capture_id = results[0].get("capture_id") or results[0].get("last_capture_id")
        if capture_id:
            with db.connect() as conn:
                row = conn.execute("SELECT file_path FROM captures WHERE id=?", (int(capture_id),)).fetchone()
            if row and row["file_path"]:
                p = Path(row["file_path"])
                evidence_ok = (p if p.is_absolute() else REPO_ROOT / p).is_file()

    return {
        "ok": bool(results) and bool(evidence),
        "stage": "done",
        "clip": str(clip.name),
        "frames": len(frames),
        "events_detected": len(events),
        "detect_stats": pipe.snapshot(),
        "observation_uids": report.observation_uids,
        "object_uid": claimed.get("object_uid") or claimed.get("object", {}).get("object_uid"),
        "query": query_text,
        "intent": reply.get("intent"),
        "answer_text": reply.get("text") or reply.get("answer") or "",
        "result_count": len(results),
        "evidence_image_url": evidence,
        "evidence_file_exists": evidence_ok,
        "latency_ms": reply.get("latency_ms"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="端到端回放：检测→识别→入库→认领→提问")
    parser.add_argument("--clip", required=True, help="含 frame_*.jpg 的目录")
    parser.add_argument("--fps", type=float, default=5.0)
    parser.add_argument("--name", default="耳机盒", help="认领时使用的物品名")
    parser.add_argument("--query", default=None, help="中文提问，默认「我的<name>在哪」")
    parser.add_argument("--vision", choices=["fake", "real"], default="fake")
    parser.add_argument("--keep", action="store_true", help="保留临时数据目录便于排查")
    parser.add_argument("--json", default="", help="把报告写到该路径")
    args = parser.parse_args(argv)

    clip = Path(args.clip)
    if not clip.is_dir():
        raise SystemExit(f"片段目录不存在：{clip}")

    root = Path(tempfile.mkdtemp(prefix="findy_e2e_"))
    try:
        cfg = build_config(root)
        cfg.ensure_dirs()
        db = Database(str(cfg.db_path))
        db.init_schema()
        camera_id = db.ensure_camera("e2e", "edge", "replay", 1920, 1080, cfg.app.tz)
        store = EventStore(db)
        store.ensure_schema()

        report = replay_clip(
            clip, cfg, db, store, fps=args.fps, camera_id=camera_id,
            data_dir=Path(cfg.app.data_dir), det_name=args.name,
            vision_mode=args.vision, query_text=args.query or f"我的{args.name}在哪",
        )
    finally:
        if args.keep:
            print(f"[keep] 数据目录：{root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())