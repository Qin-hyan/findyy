"""秩序卡：整理后记录一次"应当的摆放"，之后对照找出不在原位的物品。

产品语义（用户原话）
--------------------
「秩序卡（整理后记录一次照片，下次照着摆）」——它不是"监控"，而是"对照"：
* 建卡：把当前每件物品的**位置**（分区 + 归一化框）冻结成一张卡；
* 对照：把现在的状态和卡比，回答"哪些东西不在原位、少了几件、多了几件"。

刻意保守
--------
* 只读 observations / objects，不写归属、不动 identity；
* 判定"挪位"用中心点位移 + 分区变化，阈值可配（默认 0.08 归一化距离）；
* 卡里的物品若已无任何观测 → 记为 missing；卡外新出现的物品 → 记为 extra。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..db import Database
from ..util import utc_now_iso
from .store import V8Store, new_uid

DEFAULT_MOVE_THRESHOLD = 0.08   # 归一化中心位移阈值（画面宽度的 8%）


def _parse_bbox(text: str | None) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in str(text).split(","))
    except ValueError:
        return None
    return x1, y1, x2, y2


def _center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    x1, y1, x2, y2 = bbox
    return (x1 + x2) / 2.0, (y1 + y2) / 2.0


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


@dataclass
class OrderDiff:
    card_uid: str
    ok_count: int = 0
    moved: list[dict[str, Any]] = field(default_factory=list)
    missing: list[dict[str, Any]] = field(default_factory=list)
    extra: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_orderly(self) -> bool:
        return not (self.moved or self.missing or self.extra)

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_uid": self.card_uid,
            "orderly": self.is_orderly,
            "ok_count": self.ok_count,
            "moved": self.moved,
            "missing": self.missing,
            "extra": self.extra,
            "summary": self._summary(),
        }

    def _summary(self) -> str:
        if self.is_orderly:
            return f"一切都在原位（{self.ok_count} 件）。"
        parts = []
        if self.moved:
            parts.append(f"{len(self.moved)} 件挪了位置")
        if self.missing:
            parts.append(f"{len(self.missing)} 件不在视野/已离开")
        if self.extra:
            parts.append(f"{len(self.extra)} 件是新出现的")
        return "；".join(parts) + f"；{self.ok_count} 件在原位。"


class OrderCardService:
    def __init__(self, db: Database, *, move_threshold: float = DEFAULT_MOVE_THRESHOLD) -> None:
        self.db = db
        self.store = V8Store(db)
        self.move_threshold = float(move_threshold)

    # ------------------------------------------------------------------
    def snapshot(self, *, name: str = "", note: str | None = None) -> dict[str, Any]:
        """把当前每件已登记物品的位置冻结成一张秩序卡。"""
        objects = [o for o in self.store.list_objects(limit=500) if o.get("last_observation")]
        card_uid = new_uid("card")
        now = utc_now_iso()
        clean_name = (name or "").strip() or f"秩序卡 {now[:16].replace('T', ' ')}"
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO order_cards(card_uid, name, item_count, note, created_at_utc)"
                " VALUES (?,?,?,?,?)",
                (card_uid, clean_name, len(objects), note, now),
            )
            for obj in objects:
                last = obj["last_observation"]
                conn.execute(
                    "INSERT INTO order_card_items(card_uid, object_uid, display_name,"
                    " bbox_norm, region_name, created_at_utc) VALUES (?,?,?,?,?,?)",
                    (
                        card_uid,
                        obj.get("object_uid"),
                        obj.get("display_name") or obj.get("category") or "未命名物品",
                        last.get("bbox_norm"),
                        last.get("region_name"),
                        now,
                    ),
                )
        return self.get(card_uid)

    def list_cards(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM order_cards ORDER BY created_at_utc DESC, id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def get(self, card_uid: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            card = conn.execute(
                "SELECT * FROM order_cards WHERE card_uid=?", (card_uid,)
            ).fetchone()
            if card is None:
                return None
            items = conn.execute(
                "SELECT * FROM order_card_items WHERE card_uid=? ORDER BY id", (card_uid,)
            ).fetchall()
        data = dict(card)
        data["items"] = [dict(i) for i in items]
        return data

    # ------------------------------------------------------------------
    def diff(self, card_uid: str) -> OrderDiff:
        card = self.get(card_uid)
        if card is None:
            raise KeyError(f"秩序卡不存在：{card_uid}")
        current = {
            o.get("object_uid"): o
            for o in self.store.list_objects(limit=500)
            if o.get("last_observation")
        }
        result = OrderDiff(card_uid=card_uid)
        seen: set[str] = set()

        for item in card["items"]:
            uid = item.get("object_uid")
            obj = current.get(uid)
            if obj is None:
                result.missing.append({
                    "object_uid": uid,
                    "name": item.get("display_name"),
                    "expected_region": item.get("region_name"),
                })
                continue
            seen.add(uid or "")
            last = obj["last_observation"]
            expected_bbox = _parse_bbox(item.get("bbox_norm"))
            actual_bbox = _parse_bbox(last.get("bbox_norm"))
            moved = False
            shift = None
            if expected_bbox and actual_bbox:
                shift = _distance(_center(expected_bbox), _center(actual_bbox))
                moved = shift > self.move_threshold
            region_changed = (item.get("region_name") or None) != (last.get("region_name") or None)
            if moved or region_changed:
                result.moved.append({
                    "object_uid": uid,
                    "name": obj.get("display_name") or item.get("display_name"),
                    "expected_region": item.get("region_name"),
                    "actual_region": last.get("region_name"),
                    "center_shift": round(shift, 4) if shift is not None else None,
                    "capture_id": last.get("capture_id"),
                })
            else:
                result.ok_count += 1

        for uid, obj in current.items():
            if uid in seen:
                continue
            last = obj["last_observation"]
            result.extra.append({
                "object_uid": uid,
                "name": obj.get("display_name") or obj.get("category"),
                "region": last.get("region_name"),
                "capture_id": last.get("capture_id"),
            })
        return result