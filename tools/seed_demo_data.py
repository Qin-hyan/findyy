"""生成 README 用的演示数据（本地截图用，不写入真实数据目录）。"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from findy.config import Config  # noqa: E402
from findy.db import Database  # noqa: E402
from findy.refactor.store import V8Store  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
SOURCE_IMAGE = ROOT / "demo" / "desk.png"

OBJECTS = [
    ("白色耳机盒", "耳机盒", "桌面右侧", (0.84, 0.02, 0.98, 0.16)),
    ("白色键盘", "键盘", "桌面右侧", (0.58, 0.02, 0.90, 0.22)),
    ("鼠标", "鼠标", "桌面中央", (0.45, 0.03, 0.55, 0.16)),
    ("笔记本电脑", "笔记本电脑", "桌面中央", (0.60, 0.16, 0.98, 0.60)),
    ("毛绒玩具", "毛绒玩具", "桌面左侧", (0.32, 0.55, 0.45, 0.78)),
    ("纸盒", "纸盒", "桌面左侧", (0.30, 0.30, 0.44, 0.46)),
]

PENDING = [
    ("黑色数据线", (0.40, 0.40, 0.55, 0.55)),
    ("饮料瓶", (0.06, 0.40, 0.18, 0.55)),
]


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def crop_to(source: Image.Image, bbox, out_dir: Path) -> Path:
    width, height = source.size
    x1, y1, x2, y2 = bbox
    crop = source.crop((int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height)))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "d00.jpg"
    crop.save(path, quality=92)
    return path


def main() -> int:
    if not SOURCE_IMAGE.is_file():
        print("缺少素材图", SOURCE_IMAGE)
        return 1
    data_dir = DEMO / "data"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    for sub in ("images", "crops"):
        (data_dir / sub).mkdir(parents=True)

    cfg = Config()
    cfg.app.data_dir = str(data_dir)
    cfg.app.db_path = str(data_dir / "findy.sqlite")
    cfg.app.images_dir = str(data_dir / "images")
    cfg.app.crops_dir = str(data_dir / "crops")
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    store = V8Store(db)

    source = Image.open(SOURCE_IMAGE).convert("RGB")
    width, height = source.size
    base = datetime.now(timezone.utc) - timedelta(hours=3)

    full_dir = data_dir / "images" / "demo"
    full_dir.mkdir(parents=True, exist_ok=True)
    latest_path = full_dir / "latest.jpg"
    source.save(latest_path, quality=90)

    # 第一阶段：相机 / 区域 / 最近抓拍
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO cameras(id, name, source, width, height, tz_name, created_at_utc)"
            " VALUES (?,?,?,?,?,?,?)",
            (1, "演示相机", "demo", width, height, "Asia/Shanghai", iso(base)),
        )
        regions = [
            ("桌面左侧", [[0.0, 0.0], [0.36, 0.0], [0.36, 1.0], [0.0, 1.0]]),
            ("桌面中央", [[0.36, 0.0], [0.68, 0.0], [0.68, 1.0], [0.36, 1.0]]),
            ("桌面右侧", [[0.68, 0.0], [1.0, 0.0], [1.0, 1.0], [0.68, 1.0]]),
        ]
        for rid, (rname, polygon) in enumerate(regions, start=1):
            conn.execute(
                "INSERT OR IGNORE INTO regions(id, camera_id, name, polygon_norm, kind)"
                " VALUES (?,?,?,?,?)",
                (rid, 1, rname, json.dumps(polygon), "surface"),
            )
        conn.execute(
            "INSERT INTO captures(id, camera_id, captured_at_utc, captured_at_local, epoch_s,"
            " time_synced, time_source, received_at_utc, file_path, image_width, image_height,"
            " image_bytes, detections_count, status, processing_status, pipeline_version,"
            " vlm_upload_authorized) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                1, 1, iso(base), base.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                base.timestamp(), 1, "host", iso(base), str(latest_path), width, height,
                latest_path.stat().st_size, len(OBJECTS), "ok", "done", "v8", 0,
            ),
        )

    # 第二阶段：物品 + 观察 + 移动（每件物品单独连接，避免嵌套写事务）
    for index, (name, category, region, bbox) in enumerate(OBJECTS, start=1):
        obj = store.create_object(
            display_name=name, category=category,
            user_confirmed=(index % 2 == 0), cover_path=None,
        )
        crop_path = crop_to(source, bbox, data_dir / "crops" / f"demo{index}")
        obs_uid = f"obs-demo-{index:02d}"
        observed = base - timedelta(minutes=index * 7)
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO observations(observation_uid, capture_id, camera_id, observed_at_utc,"
                " image_path, bbox_norm, region_name, category, description, appearance_json,"
                " confidence, recognition_status, identity_status, object_uid, identification_status,"
                " created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    obs_uid, 1, 1, iso(observed), str(crop_path),
                    ",".join(f"{v:.4f}" for v in bbox), region, category,
                    f"{name}（演示数据）", "{}", 0.95, "recognized", "confirmed",
                    obj["object_uid"], "identified", iso(observed),
                ),
            )
            conn.execute(
                "UPDATE objects SET cover_path=?, first_observation_uid=?, last_observation_uid=?,"
                " updated_at_utc=? WHERE object_uid=?",
                (str(crop_path), obs_uid, obs_uid, iso(observed), obj["object_uid"]),
            )
            if index in (1, 2, 4):
                conn.execute(
                    "INSERT INTO object_moves(object_uid, from_region_name, to_region_name,"
                    " moved_at_utc, confidence, created_at_utc) VALUES (?,?,?,?,?,?)",
                    (obj["object_uid"], "桌面中央", region,
                     iso(observed - timedelta(minutes=30)), 0.9,
                     iso(observed - timedelta(minutes=30))),
                )

    # 第三阶段：待确认
    with db.connect() as conn:
        for j, (label, bbox) in enumerate(PENDING, start=1):
            crop_path = crop_to(source, bbox, data_dir / "crops" / f"pending{j}")
            observed = base - timedelta(minutes=j * 3)
            conn.execute(
                "INSERT INTO observations(observation_uid, capture_id, camera_id, observed_at_utc,"
                " image_path, bbox_norm, region_name, category, description, appearance_json,"
                " confidence, recognition_status, identity_status, identification_status,"
                " created_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"obs-pending-{j}", 1, 1, iso(observed), str(crop_path),
                    ",".join(f"{v:.4f}" for v in bbox), "桌面中央", label,
                    f"{label}（演示数据）", "{}", 0.55, "recognized", "unresolved",
                    "uncertain", iso(observed),
                ),
            )

    # 第四阶段：秩序卡
    from findy.refactor.order_card import OrderCardService

    try:
        OrderCardService(db).snapshot(name="收工后桌面", note="演示数据")
    except Exception as exc:  # noqa: BLE001
        print("秩序卡生成失败（不影响页面）:", exc)

    conn = sqlite3.connect(cfg.db_path)
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    print("captures:", q("SELECT COUNT(*) FROM captures"))
    print("observations:", q("SELECT COUNT(*) FROM observations"))
    print("objects:", q("SELECT COUNT(*) FROM objects WHERE status='ACTIVE'"))
    print("moves:", q("SELECT COUNT(*) FROM object_moves"))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())