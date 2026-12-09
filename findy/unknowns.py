"""云端盘点结果里的“待认物品”候选。

不新建检测链路：直接读取连续观察产生的云端结果 JSON，筛掉已存在类别/标签，
按类别+粗略位置聚合；第一次出现记录为这一候选的“首次发现”。
用户命名/日志/照片写入本地 JSON，不修改云端原图。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

STORE = Path("data/unknown_items.json")
PHOTO_DIR = Path("data/unknown_photos")


def load_store() -> dict[str, Any]:
    if not STORE.exists():
        return {"items": {}}
    try:
        data = json.loads(STORE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), dict):
            return data
    except Exception:
        pass
    return {"items": {}}


def save_store(data: dict[str, Any]) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STORE)


def is_known(category: str, known: set[str]) -> bool:
    cat = str(category or "").strip()
    if not cat:
        return True
    for token in known:
        token = str(token or "").strip()
        if not token:
            continue
        if token in cat or cat in token:
            return True
    return False


def _bbox(det: dict) -> list[float] | None:
    raw = det.get("bbox")
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        vals = [max(0.0, min(1.0, float(v))) for v in raw]
    except (TypeError, ValueError):
        return None
    if vals[2] <= vals[0] or vals[3] <= vals[1]:
        return None
    return vals


def candidate_id(category: str, bbox: list[float]) -> str:
    coarse = ",".join(f"{v:.1f}" for v in bbox)
    return hashlib.sha1(f"{category}|{coarse}".encode("utf-8")).hexdigest()[:14]


def scan(root: Path, known: set[str]) -> list[dict[str, Any]]:
    overrides = load_store().get("items", {})
    found: dict[str, dict[str, Any]] = {}
    for cloud_dir in sorted((root / "cloud").glob("*")):
        files = sorted(cloud_dir.glob("*.json"), key=lambda p: p.name)
        for path in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not data.get("ok") or not data.get("schema_valid"):
                continue
            frame = Path(str(data.get("frame") or ""))
            if not frame.is_absolute():
                frame = Path.cwd() / frame
            if not frame.exists():
                continue
            payload = data.get("payload") or {}
            for det in payload.get("detections") or []:
                category = str(det.get("category") or "").strip()
                bbox = _bbox(det)
                if not category or bbox is None or is_known(category, known):
                    continue
                cid = candidate_id(category, bbox)
                if cid in found:
                    continue
                override = overrides.get(cid) or {}
                photo = PHOTO_DIR / f"{cid}.jpg"
                found[cid] = {
                    "id": cid,
                    "category": category,
                    "name": override.get("name") or "",
                    "log": override.get("log") or "",
                    "bbox_norm": bbox,
                    "first_seen_utc": data.get("at"),
                    "first_frame": str(frame),
                    "first_image_url": f"/api/unknown/{cid}/image",
                    "crop_url": f"/api/unknown/{cid}/crop",
                    "photo_url": f"/api/unknown/{cid}/photo" if photo.exists() else "",
                    "description": det.get("description") or "",
                }
    return sorted(found.values(), key=lambda item: item.get("first_seen_utc") or "")


def get(root: Path, known: set[str], candidate: str) -> dict[str, Any] | None:
    for item in scan(root, known):
        if item["id"] == candidate:
            return item
    return None


def update(candidate: str, name: str | None = None, log: str | None = None) -> dict[str, Any]:
    data = load_store()
    items = data.setdefault("items", {})
    row = items.setdefault(candidate, {})
    if name is not None:
        row["name"] = name.strip()
    if log is not None:
        row["log"] = log.strip()
    row["updated_at"] = datetime.utcnow().isoformat() + "Z"
    save_store(data)
    return row


def photo_path(candidate: str) -> Path:
    return PHOTO_DIR / f"{candidate}.jpg"
