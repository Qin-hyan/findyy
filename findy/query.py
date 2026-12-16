"""中文自然语言查询：意图解析 + 执行 + 带证据的中文回答。

设计：规则解析为主干（零依赖、可预测、离线可用），LLM 只作为未来增强；
解析结果统一成 QueryPlan，执行器只认 QueryPlan，因此后续换解析器不影响查询逻辑。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .classes import ObjectCatalog
from .config import Config
from .refactor.labels import display_name_for
from .db import Database
from .util import humanize_delta, local_display, parse_iso
from .zones import Region

INTENTS = {
    "last_seen": "最后位置",
    "history": "历史记录",
    "list": "区域清单",
    "count": "数量",
    "moved": "是否移动",
    "presence": "是否存在",
    "help": "帮助",
}

_LOC_WORDS = ("在哪", "哪里", "哪儿", "位置", "放哪", "找不到", "在什么地方", "在何处")
_HISTORY_WORDS = ("什么时候", "时间", "历史", "记录", "上次", "最后一次", "出现过", "几次", "轨迹", "时间线")
_MOVED_WORDS = ("移动过", "动过", "搬过", "换过地方", "位置变", "位置变化", "挪过")
_COUNT_WORDS = ("几个", "多少", "数量", "几件", "一共")
_PRESENCE_WORDS = ("在不在", "有没有", "还在吗", "还在不在", "是不是还在")
_LIST_WORDS = ("有哪些", "有什么", "都有啥", "列出", "清单", "都有什么", "都有些什么", "都有哪些")
_HELP_WORDS = ("帮助", "怎么用", "你能做什么", "能问什么", "怎么问")


@dataclass
class QueryPlan:
    raw_text: str
    intent: str = "help"
    class_zh: str | None = None
    color: str | None = None
    region: str | None = None
    time_window: str | None = None
    time_start_utc: str | None = None
    time_end_utc: str | None = None
    limit: int = 5
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "raw_text": self.raw_text,
            "intent": self.intent,
            "intent_zh": INTENTS.get(self.intent, self.intent),
            "class_zh": self.class_zh,
            "color": self.color,
            "region": self.region,
            "time_window": self.time_window,
            "time_start_utc": self.time_start_utc,
            "time_end_utc": self.time_end_utc,
            "limit": self.limit,
            "notes": self.notes,
        }


def _now_local(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def _window_to_utc(start_local: datetime, end_local: datetime) -> tuple[str, str]:
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return (
        start_local.astimezone(timezone.utc).strftime(fmt),
        end_local.astimezone(timezone.utc).strftime(fmt),
    )


def resolve_time_window(text: str, tz_name: str) -> tuple[str | None, str | None, str | None]:
    """返回 (window_name, start_utc_iso, end_utc_iso)。"""
    now = _now_local(tz_name)
    start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if any(w in text for w in ("今天", "今日", "当天")):
        start, end, name = start_today, start_today + timedelta(days=1), "today"
    elif any(w in text for w in ("昨天", "昨日")):
        start, end, name = start_today - timedelta(days=1), start_today, "yesterday"
    elif any(w in text for w in ("本周", "这周", "这个星期")):
        monday = start_today - timedelta(days=start_today.weekday())
        start, end, name = monday, monday + timedelta(days=7), "this_week"
    elif any(w in text for w in ("最近", "近期", "刚才", "刚刚", "这会儿")):
        start, end, name = now - timedelta(days=1), now + timedelta(minutes=5), "recent_24h"
    else:
        return None, None, None
    s, e = _window_to_utc(start, end)
    return name, s, e


def detect_intent(text: str) -> str:
    t = text.lower()
    if any(w in t for w in _HELP_WORDS):
        return "help"
    if any(w in t for w in _MOVED_WORDS):
        return "moved"
    has_loc = any(w in t for w in _LOC_WORDS)
    has_time = any(w in t for w in ("什么时候", "时间", "几点"))
    if has_loc and not has_time:
        return "last_seen"
    if has_time or any(w in t for w in _HISTORY_WORDS):
        return "history"
    if any(w in t for w in _COUNT_WORDS):
        return "count"
    if any(w in t for w in _PRESENCE_WORDS):
        return "presence"
    if any(w in t for w in _LIST_WORDS):
        return "list"
    if any(w in t for w in ("在哪儿", "在哪", "位置")):
        return "last_seen"
    return "last_seen"


def parse_query(text: str, catalog: ObjectCatalog, regions: list[Region] | None = None, tz_name: str = "Asia/Shanghai") -> QueryPlan:
    raw = (text or "").strip()
    plan = QueryPlan(raw_text=raw)
    if not raw:
        plan.intent = "help"
        plan.notes.append("查询为空")
        return plan

    plan.intent = detect_intent(raw)
    t = raw.lower()

    # 实体：只匹配非 context_only 的物品类别
    entity = catalog.match_alias(raw)
    if entity is not None and entity.context_only:
        entity = None
    if entity is not None:
        plan.class_zh = entity.zh

    plan.color = catalog.normalize_color(raw)

    for region in regions or []:
        if region.name in raw:
            plan.region = region.name
            break

    window, start, end = resolve_time_window(raw, tz_name)
    plan.time_window, plan.time_start_utc, plan.time_end_utc = window, start, end

    m = re.search(r"最近\s*(\d+)\s*(?:次|个|条|件)", raw)
    if m:
        plan.limit = max(1, min(50, int(m.group(1))))
    elif any(w in raw for w in ("所有", "全部", "都有")):
        plan.limit = 20

    if plan.intent == "list" and plan.class_zh and not plan.region:
        plan.region = None
    # 需要物品名的意图，如果没解析出物品，降级为帮助（而不是硬猜一个类别）。
    # 自由名（用户自起名）的查询由 answer() 在 help 分支里再兜一次。
    if plan.intent in {"last_seen", "history", "presence", "count", "moved"} and not plan.class_zh:
        plan.intent = "help"
        plan.notes.append("没有识别出要查询的物品名称，已改为展示使用说明")
    return plan


# ---------------- 执行 ----------------
def _track_label(track: dict) -> str:
    label = track.get("label") or ""
    class_zh = track.get("name_zh") or track.get("class_zh") or "物品"
    if label:
        return label
    color = track.get("color")
    return f"{color}{class_zh}" if color else class_zh


def _last_detection(db: Database, track_id: int) -> dict | None:
    rows = db.detections_for_track(track_id, limit=1)
    return rows[0] if rows else None


def _in_window(observed_iso: str | None, start: str | None, end: str | None) -> bool:
    if not start or not end:
        return True
    dt = parse_iso(observed_iso)
    if dt is None:
        return False
    return parse_iso(start) <= dt < parse_iso(end)  # type: ignore[operator]


def _result_from_track(db: Database, cfg: Config, track: dict, last: dict) -> dict:
    synced = bool(last.get("time_synced"))
    region = last.get("region_name") or db.region_name(track.get("last_region_id")) or "未分区"
    local = last.get("captured_at_local") or local_display(last.get("captured_at_utc"), cfg.app.tz)
    ago = humanize_delta(last.get("captured_at_utc"), cfg.app.tz) if synced else None
    uncertainty = None
    if last.get("link_status") == "ambiguous":
        uncertainty = f"该次观测与历史记录的关联不确定（相似度 {float(last.get('link_score') or 0):.2f}）"
    bbox = [float(v) for v in str(last.get("bbox_norm") or "0,0,1,1").split(",")]
    return {
        "track_id": int(track["id"]),
        "label": _track_label(track),
        "class_zh": track.get("name_zh") or track.get("class_zh"),
        "color": track.get("color"),
        "zone": region,
        "time_local": local,
        "time_utc": last.get("captured_at_utc"),
        "time_synced": synced,
        "time_ago": ago,
        "source_kind": last.get("source_kind") or "unknown",
        "confidence": round(float(last.get("conf") or 0), 4),
        "link_score": round(float(last.get("link_score") or 0), 4),
        "link_status": last.get("link_status"),
        "uncertainty": uncertainty,
        "sightings": db.track_sighting_count(int(track["id"])),
        "evidence_image_url": f"/api/captures/{last.get('capture_id')}/image",
        "evidence_crop_url": f"/api/detections/{last.get('id')}/crop?enhanced=1",
        "bbox_norm": bbox,
        "capture_id": last.get("capture_id"),
        "detection_id": last.get("id"),
    }


def _suggestions(catalog: ObjectCatalog, limit: int = 6) -> list[str]:
    examples = catalog.example_queries[:4] if catalog.example_queries else []
    names = [c.zh for c in catalog.detectable][: limit]
    return examples + ([f"{names[0]}在哪？"] if names else [])


_QUERY_STOPWORDS = (
    "我的", "我", "那个", "这个", "请问", "帮我", "找一下", "找找", "看看",
    "在哪", "在哪里", "在哪儿", "放哪", "放哪了", "放到哪", "哪儿", "哪里",
    "上次", "最后", "还", "呢", "吗", "？", "?", "。", "，", ",",
)


def _strip_query_words(text: str) -> str:
    """从中文问句里剥出物品名：「我的耳机盒在哪」→「耳机盒」。"""
    name = (text or "").strip()
    for word in _QUERY_STOPWORDS:
        name = name.replace(word, "")
    return name.strip()


def _answer_last_seen_v8(
    db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan, text: str,
) -> dict | None:
    """v8 路径：按 Object 的 display_name/category 查最近位置（含证据图）。

    与 legacy 的 ``_answer_last_seen`` 并存：v8 新建的物品（observations→objects）
    没有 legacy track/detection 行，只能走这条分支；查不到时返回 None 让调用方回落。
    """
    from .refactor.store import V8Store

    store = V8Store(db)
    name = _strip_query_words(text) or (plan.class_zh or "")
    if not name:
        return None
    objects = store.list_objects(limit=500)

    def _match_score(obj: dict) -> float:
        """名字匹配打分：精确 > 长度接近的子串 > 类别包含。

        之前用"子串包含"直接判断，导致问"鼠标"会命中"黑色鼠标垫"并答错物品。
        这里按匹配质量排序：完全相等最高；子串匹配按"名字长度与查询长度的差"
        递减（越接近越可信）；类别精确匹配作为强信号。
        """
        display = str(obj.get("display_name") or "")
        category = str(obj.get("category") or "")
        if display == name or category == name:
            return 100.0
        score = 0.0
        for value, base in ((display, 60.0), (category, 45.0)):
            if not value:
                continue
            if name in value or value in name:
                score = max(score, base - abs(len(value) - len(name)) * 6.0)
        return max(0.0, score)

    scored = [(_match_score(o), o) for o in objects]
    scored = [(s, o) for s, o in scored if s > 0]
    if plan.class_zh:
        for idx, (score, obj) in enumerate(scored):
            if str(obj.get("category") or "") == plan.class_zh:
                scored[idx] = (max(score, 80.0), obj)
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    best_score = scored[0][0]
    # 只保留与最佳匹配同档的候选，避免把"鼠标垫"当成"鼠标"的答案
    matched = [o for score, o in scored if score >= max(50.0, best_score - 15.0)]
    if plan.color:
        colored = [o for o in matched if str(o.get("color") or "") == plan.color]
        matched = colored or matched
    matched = [o for o in matched if o.get("last_observation")] or matched
    if not matched:
        return None

    results: list[dict] = []
    for obj in matched:
        last = obj.get("last_observation") or {}
        capture_id = last.get("capture_id")
        local = local_display(last.get("observed_at_utc"), cfg.app.tz)
        ago = humanize_delta(last.get("observed_at_utc"), cfg.app.tz)
        bbox_text = last.get("bbox_norm") or "0,0,1,1"
        try:
            bbox = [float(v) for v in str(bbox_text).split(",")]
        except ValueError:
            bbox = [0.0, 0.0, 1.0, 1.0]
        results.append({
            "object_uid": obj.get("object_uid"),
            "label": obj.get("display_name") or obj.get("category") or "未知物品",
            "class_zh": obj.get("category"),
            "color": obj.get("color"),
            "zone": last.get("region_name") or "未分区",
            "time_local": local,
            "time_utc": last.get("observed_at_utc"),
            "time_synced": True,
            "time_ago": ago,
            "source_kind": "edge" if last.get("capture_id") else "unknown",
            "confidence": round(float(last.get("confidence") or 0), 4),
            "link_score": round(float(obj.get("link_score") or 0), 4),
            "link_status": obj.get("identity_status") or "claimed",
            "uncertainty": None,
            "sightings": int(obj.get("observation_count") or 0),
            "evidence_image_url": f"/api/captures/{capture_id}/image" if capture_id else None,
            "evidence_crop_url": None,
            "bbox_norm": bbox,
            "capture_id": capture_id,
            "detection_id": None,
        })

    results.sort(key=lambda r: str(r.get("time_utc") or ""), reverse=True)

    # 呈现层去重（用户 2026-12-09 原则）：同名物品只给一条结果，
    # 否则"头戴式耳机"会返回 6 条，用户看到的是噪音而不是答案。
    def _label_key(item: dict) -> str:
        return str(item.get("label") or item.get("class_zh") or "").strip()

    deduped: list[dict] = []
    seen: dict[str, dict] = {}
    for item in results:
        key = _label_key(item)
        if key in seen:
            kept = seen[key]
            kept["sightings"] = int(kept.get("sightings") or 0) + int(item.get("sightings") or 0)
            kept["_merged_count"] = int(kept.get("_merged_count") or 1) + 1
            continue
        seen[key] = item
        deduped.append(item)
    results = deduped

    top = results[0]
    merged = int(top.get("_merged_count") or 1)
    suffix = f"（同名记录合并了 {merged} 个）" if merged > 1 else ""
    if len(results) > 1:
        status = "ambiguous"
        answer_text = (
            f"最可能是「{top['label']}」：最后出现在「{top['zone']}」，"
            f"{top['time_local']}（{top['time_ago']}）{suffix}。"
        )
    else:
        status = "found"
        answer_text = (
            f"「{top['label']}」最后出现在「{top['zone']}」，"
            f"时间 {top['time_local']}（{top['time_ago']}）。"
            f"依据：最近一次记录（置信度 {top['confidence']:.2f}），共记录 {top['sightings']} 次。"
            f"{suffix}"
        )
    return {
        "ok": True,
        "status": status,
        "answer": answer_text,
        "results": results,
        "notes": [],
        "suggestions": _suggestions(catalog),
    }


def _answer_last_seen(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict:
    class_map = db.class_id_map()
    class_id = class_map.get(plan.class_zh or "")
    results: list[dict] = []
    notes: list[str] = []
    if class_id is None:
        return _not_found(db, cfg, catalog, plan, reason="词表里没有这个物品，无法查询")

    tracks = db.active_tracks_for_class(class_id)
    colored_but_filtered = 0
    for track in tracks:
        if plan.color and track.get("color") and track.get("color") != plan.color:
            colored_but_filtered += 1
            continue
        last = _last_detection(db, int(track["id"]))
        if last is None:
            continue
        if not _in_window(last.get("captured_at_utc"), plan.time_start_utc, plan.time_end_utc):
            continue
        if plan.region and (last.get("region_name") or "") != plan.region:
            continue
        results.append(_result_from_track(db, cfg, track, last))

    # 按"最近一次入库的观测"排序：detection_id 单调递增，即使设备时间未同步也不会颠倒顺序
    results.sort(key=lambda r: int(r["detection_id"] or 0), reverse=True)

    if not results:
        reason = f"没有找到「{plan.color or ''}{plan.class_zh}」的记录"
        if colored_but_filtered:
            notes.append(f"数据库里有 {colored_but_filtered} 个同类物品，但颜色不是「{plan.color}」")
        return _not_found(db, cfg, catalog, plan, reason=reason, notes=notes)

    top = results[0]
    status = "found"
    answer_parts: list[str] = []
    if len(results) > 1:
        status = "ambiguous"
        answer_parts.append(
            f"找到 {len(results)} 个可能的「{plan.color or ''}{plan.class_zh}」，最可能是「{top['label']}」："
        )
    else:
        answer_parts.append(f"「{top['label']}」最后出现在「{top['zone']}」。")

    if top["time_synced"]:
        answer_parts.append(f"时间：{top['time_local']}（{top['time_ago']}）。")
    else:
        answer_parts.append("设备时间未同步，无法给出真实墙钟时间；只能确认这是最近一次记录（按采集顺序）。")

    answer_parts.append(
        f"依据：最近一次抓拍中检测到该物品（置信度 {top['confidence']:.2f}），"
        f"与历史外观关联相似度 {top['link_score']:.2f}，共记录到 {top['sightings']} 次。"
    )
    if top["uncertainty"]:
        answer_parts.append(f"注意：{top['uncertainty']}。")
        status = "ambiguous"

    return {
        "ok": True,
        "status": status,
        "answer": "".join(answer_parts),
        "results": results[: plan.limit],
        "notes": notes,
        "suggestions": _suggestions(catalog),
    }


def _answer_history(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict:
    class_map = db.class_id_map()
    class_id = class_map.get(plan.class_zh or "")
    if class_id is None:
        return _not_found(db, cfg, catalog, plan, reason="词表里没有这个物品，无法查询")
    tracks = db.active_tracks_for_class(class_id)
    track = None
    for candidate in tracks:
        if plan.color and candidate.get("color") and candidate.get("color") != plan.color:
            continue
        if _last_detection(db, int(candidate["id"])) is not None:
            track = candidate
            break
    if track is None:
        return _not_found(db, cfg, catalog, plan, reason=f"没有找到「{plan.color or ''}{plan.class_zh}」的历史记录")

    total = db.track_sighting_count(int(track["id"]))
    dets = db.detections_for_track(int(track["id"]), limit=plan.limit)
    events = []
    for d in dets:
        synced = bool(d.get("time_synced"))
        events.append(
            {
                "time_local": d.get("captured_at_local") or local_display(d.get("captured_at_utc"), cfg.app.tz),
                "time_utc": d.get("captured_at_utc"),
                "time_synced": synced,
                "time_ago": humanize_delta(d.get("captured_at_utc"), cfg.app.tz) if synced else None,
                "zone": d.get("region_name") or "未分区",
                "confidence": round(float(d.get("conf") or 0), 4),
                "source_kind": d.get("source_kind") or "unknown",
                "evidence_image_url": f"/api/captures/{d.get('capture_id')}/image",
                "evidence_crop_url": f"/api/detections/{d.get('id')}/crop?enhanced=1",
                "bbox_norm": [float(v) for v in str(d.get("bbox_norm") or "0,0,1,1").split(",")],
                "capture_id": d.get("capture_id"),
            }
        )

    if not events:
        return _not_found(db, cfg, catalog, plan, reason="没有可展示的历史记录")

    lines = [f"「{_track_label(track)}」共记录到 {total} 次，最近 {len(events)} 次如下："]
    for e in events[: plan.limit]:
        when = e["time_local"] if e["time_synced"] else "时间未同步"
        lines.append(f"- {when} 在「{e['zone']}」（置信度 {e['confidence']:.2f}）")
    return {
        "ok": True,
        "status": "found",
        "answer": "\n".join(lines),
        "results": [
            {
                "track_id": int(track["id"]),
                "label": _track_label(track),
                "class_zh": track.get("name_zh"),
                "events": events,
            }
        ],
        "notes": [],
        "suggestions": _suggestions(catalog),
    }


def _cluster_similar_tracks(tracks: list[dict], threshold: float) -> list[list[dict]]:
    """按外观原型把同一类别的轨迹聚类（贪心，只在相似度 >= threshold 时合并）。

    用途：回答"有几个"时避免把同一实物因重复 track 而数成多个；聚类结果只作为
    "按外观去重后的数量"，答案中必须同时保留原始轨迹数，避免把推断说成确认。
    """
    import numpy as np

    clusters: list[list[dict]] = []
    vectors: list[np.ndarray] = []
    for track in tracks:
        proto = (
            np.frombuffer(track["prototype"], dtype=np.float32) if track.get("prototype") else None
        )
        if proto is None or proto.size == 0:
            clusters.append([track])
            vectors.append(np.zeros(0, dtype=np.float32))
            continue
        norm = float(np.linalg.norm(proto))
        if norm > 0:
            proto = proto / norm
        best_idx = -1
        best_sim = -1.0
        for i, vec in enumerate(vectors):
            if vec.size != proto.size or vec.size == 0:
                continue
            sim = float(np.clip(float(np.dot(vec, proto)), -1.0, 1.0))
            if sim > best_sim:
                best_sim, best_idx = sim, i
        if best_idx >= 0 and best_sim >= threshold:
            clusters[best_idx].append(track)
        else:
            clusters.append([track])
            vectors.append(proto)
    return clusters


def _answer_count(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict:
    class_map = db.class_id_map()
    class_id = class_map.get(plan.class_zh or "")
    if class_id is None:
        return _not_found(db, cfg, catalog, plan, reason="词表里没有这个物品，无法统计")
    tracks = db.active_tracks_for_class(class_id)
    if plan.color:
        tracks = [t for t in tracks if not t.get("color") or t.get("color") == plan.color]
    if not tracks:
        return _not_found(db, cfg, catalog, plan, reason=f"没有找到「{plan.color or ''}{plan.class_zh}」的记录")
    total_sightings = sum(db.track_sighting_count(int(t["id"])) for t in tracks)
    ambiguous = 0
    for t in tracks:
        last = _last_detection(db, int(t["id"]))
        if last and last.get("link_status") == "ambiguous":
            ambiguous += 1
    clusters = _cluster_similar_tracks(
        tracks, float(getattr(cfg.matching, "duplicate_suspect_threshold", 0.92))
    )
    deduped = len(clusters)
    # 只统计"尚未被确认的灰区观测"；这类观测被挂起、不建新档案，单独提示。
    pending_count = sum(
        1
        for d in db.list_pending_links(limit=200, status="pending")
        if int(d.get("class_id") or 0) == int(class_id)
    )
    answer = f"已记录 {len(tracks)} 条「{plan.color or ''}{plan.class_zh}」物品轨迹，合计出现 {total_sightings} 次。"
    if deduped != len(tracks):
        answer += (
            f"其中按外观相似度合并后约为 {deduped} 件（这是推断，不是人工确认；"
            "可在物品详情中人工合并重复轨迹）。"
        )
    if ambiguous:
        answer += f"另有 {ambiguous} 条轨迹的最后一次关联仍不确定。"
    if pending_count:
        answer += f"还有 {pending_count} 次灰区观测被挂起等待确认，未计入物品数。"
    notes = []
    if deduped != len(tracks):
        notes.append(f"外观去重：{len(tracks)} 条轨迹 → 约 {deduped} 件（推断）")
    if ambiguous:
        notes.append(f"{ambiguous} 条轨迹的最近关联待确认")
    if pending_count:
        notes.append(f"{pending_count} 次灰区观测待确认（pending_links）")
    return {
        "ok": True,
        "status": "found",
        "answer": answer,
        "results": [],
        "notes": notes,
        "suggestions": _suggestions(catalog),
    }


def _answer_moved(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict:
    class_map = db.class_id_map()
    class_id = class_map.get(plan.class_zh or "")
    if class_id is None:
        return _not_found(db, cfg, catalog, plan, reason="词表里没有这个物品，无法判断")
    tracks = db.active_tracks_for_class(class_id)
    moved_lines: list[str] = []
    results: list[dict] = []
    for track in tracks:
        history = db.track_region_history(int(track["id"]))
        if len(history) < 2:
            continue
        transitions = []
        prev = history[0]
        for cur in history[1:]:
            if plan.time_start_utc and not _in_window(cur.get("seen_at"), plan.time_start_utc, plan.time_end_utc):
                prev = cur
                continue
            if (cur.get("region_id") or -1) != (prev.get("region_id") or -1) or (
                cur.get("region_name") != prev.get("region_name")
            ):
                transitions.append({"from": prev.get("region_name"), "to": cur.get("region_name"), "time_utc": cur.get("seen_at")})
            prev = cur
        if not transitions:
            continue
        readable_parts = []
        for t in transitions[:6]:
            when = local_display(t.get("time_utc"), cfg.app.tz) if t.get("time_utc") else None
            part = f"「{t['from']}」→「{t['to']}」"
            if when:
                part += f"（{when}）"
            readable_parts.append(part)
        moved_lines.append(f"「{_track_label(track)}」移动过 {len(transitions)} 次：" + "、".join(readable_parts))
        results.append(
            {
                "track_id": int(track["id"]),
                "label": _track_label(track),
                "class_zh": track.get("name_zh"),
                "transitions": transitions,
            }
        )
    if not moved_lines:
        label = f"{plan.color or ''}{plan.class_zh}"
        return {
            "ok": True,
            "status": "found",
            "answer": f"没有发现「{label}」的位置变化（已记录的出现都在同一区域，或记录次数不足）。",
            "results": [],
            "notes": [],
            "suggestions": _suggestions(catalog),
        }
    return {"ok": True, "status": "found", "answer": "\n".join(moved_lines), "results": results, "notes": [], "suggestions": _suggestions(catalog)}


def _answer_presence(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict:
    class_map = db.class_id_map()
    class_id = class_map.get(plan.class_zh or "")
    if class_id is None:
        return _not_found(db, cfg, catalog, plan, reason="词表里没有这个物品，无法判断")
    tracks = db.active_tracks_for_class(class_id)
    if plan.color:
        tracks = [t for t in tracks if not t.get("color") or t.get("color") == plan.color]
    label = f"{plan.color or ''}{plan.class_zh}"
    if not tracks:
        return {
            "ok": True,
            "status": "not_found",
            "answer": f"没有「{label}」的记录，无法判断它现在是否还在。",
            "results": [],
            "notes": [],
            "suggestions": _suggestions(catalog),
        }
    last = _last_detection(db, int(tracks[0]["id"]))
    zone = (last or {}).get("region_name") or "未分区"
    when = local_display((last or {}).get("captured_at_utc"), cfg.app.tz) if last and last.get("time_synced") else "时间未同步"
    return {
        "ok": True,
        "status": "found",
        "answer": f"记录显示「{label}」上次出现在「{zone}」（{when}）。我无法判断此刻是否还在，只能确认最后一次看见的位置。",
        "results": [],
        "notes": ["这是历史记录判断，不是实时状态"],
        "suggestions": _suggestions(catalog),
    }


def _answer_list(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict:
    """回答"桌上都有哪些东西"：基于 v8 的 observations（不是 legacy detections）。

    之前查的是 legacy `detections` 表——v8 下该表是空的，所以永远答"没有识别到物品"。
    """
    with db.connect() as conn:
        row = conn.execute(
            "SELECT c.id AS cid, c.captured_at_local, c.captured_at_utc,"
            "       COUNT(o.id) AS n"
            " FROM captures c JOIN observations o ON o.capture_id = c.id"
            " WHERE o.object_uid IS NOT NULL"
            " GROUP BY c.id ORDER BY c.id DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            obs_rows = conn.execute(
                "SELECT category, region_name, confidence, capture_id, image_path"
                " FROM observations WHERE capture_id=? AND object_uid IS NOT NULL"
                " ORDER BY confidence DESC LIMIT 30",
                (int(row["cid"]),),
            ).fetchall()
        else:
            obs_rows = []
        total_objects = int(
            conn.execute("SELECT COUNT(*) c FROM objects WHERE status='ACTIVE'").fetchone()["c"]
        )

    if row is None:
        legacy = _answer_list_legacy(db, cfg, catalog, plan)
        if legacy is not None:
            return legacy
        return {
            "ok": True,
            "status": "empty",
            "answer": (
                f"最近还没有「物品+位置」的记录（库里已有 {total_objects} 件物品）。"
                "等下一次识别完成后就能列出画面里的东西。"
            ),
            "results": [],
            "notes": [],
            "suggestions": _suggestions(catalog),
        }

    when = row["captured_at_local"] or local_display(row["captured_at_utc"], cfg.app.tz) or "时间未知"
    items: list[dict] = []
    seen: set[str] = set()
    for obs in obs_rows:
        label = display_name_for(str(obs["category"] or "")).strip()
        if not label or label in seen:
            continue
        seen.add(label)
        items.append(
            {
                "label": label,
                "zone": obs["region_name"] or "未分区",
                "time_local": when,
                "confidence": float(obs["confidence"] or 0),
                "capture_id": obs["capture_id"],
            }
        )
    if not items:
        return {
            "ok": True,
            "status": "empty",
            "answer": f"最近一次识别（{when}）没有识别到物品。",
            "results": [],
            "notes": [],
            "suggestions": _suggestions(catalog),
        }
    names = "、".join(f"「{it['label']}」（{it['zone']}）" for it in items[:8])
    return {
        "ok": True,
        "status": "found",
        "answer": f"最近一次识别（{when}）看到 {len(items)} 种物品：{names}。",
        "results": items,
        "notes": [],
        "suggestions": _suggestions(catalog),
    }
def _answer_help(catalog: ObjectCatalog) -> dict:
    examples = catalog.example_queries or ["我的钥匙最后出现在哪里？", "红色杯子在哪？", "桌上都有哪些东西？"]
    answer = (
        "我可以根据摄像头的历史记录回答：物品最后出现在哪个区域、什么时候出现过、是否移动过、某个区域有哪些东西。\n"
        "例如：\n" + "\n".join(f"- {q}" for q in examples[:6]) +
        "\n注意：我只能查询词表里已配置的物品；时间来自设备 SNTP，未同步时会明确标注。"
    )
    return {"ok": True, "status": "help", "answer": answer, "results": [], "notes": [], "suggestions": examples}


def _not_found(
    db: Database,
    cfg: Config,
    catalog: ObjectCatalog,
    plan: QueryPlan,
    reason: str,
    notes: list[str] | None = None,
) -> dict:
    existing = []
    total_objects = 0
    with db.connect() as conn:
        # v8 物品存在 objects 表（legacy 的 tracks 表在 v8 下是空的，
        # 之前用它判断"有没有记录"，导致明明有 194 件物品却说"还没有任何记录"）
        row = conn.execute("SELECT COUNT(*) c FROM objects WHERE status='ACTIVE'").fetchone()
        total_objects = int(row["c"] if row else 0)
        rows = conn.execute(
            "SELECT DISTINCT display_name FROM objects WHERE status='ACTIVE'"
            " ORDER BY updated_at_utc DESC LIMIT 12"
        ).fetchall()
        existing = [r["display_name"] for r in rows if r["display_name"]]
    if existing:
        hint = f"当前已记录 {total_objects} 件物品，例如：{'、'.join(existing[:8])}。"
    else:
        hint = "当前还没有任何物品记录。"
    answer = f"{reason}。{hint}可能原因：物品不在摄像头视野内、词表未覆盖该物品，或还没有采集到。"
    return {
        "ok": True,
        "status": "not_found",
        "answer": answer,
        "results": [],
        "notes": notes or [],
        "suggestions": _suggestions(catalog),
    }


_EXECUTORS = {
    "last_seen": _answer_last_seen,
    "history": _answer_history,
    "count": _answer_count,
    "moved": _answer_moved,
    "presence": _answer_presence,
    "list": _answer_list,
}


def answer(
    db: Database,
    cfg: Config,
    catalog: ObjectCatalog,
    regions: list[Region],
    text: str,
) -> dict:
    started = time.perf_counter()
    plan = parse_query(text, catalog, regions, cfg.app.tz)
    if plan.intent == "help":
        # 兜底：词表里没有的类别（用户自起名）也允许按已登记物品名称查一次；
        # 查不到再展示使用说明，保持原有帮助行为不变。
        free = None
        if any(w in (text or "") for w in ("在哪", "哪里", "哪儿", "放哪")):
            free = _answer_last_seen_v8(db, cfg, catalog, plan, text)
        payload = free or _answer_help(catalog)
    elif plan.intent == "last_seen":
        # 先按 v8 Object 名称查（用户自己起的名字也能查）；查不到再走 legacy track。
        payload = _answer_last_seen_v8(db, cfg, catalog, plan, text) or _EXECUTORS[
            plan.intent
        ](db, cfg, catalog, plan)
    else:
        payload = _EXECUTORS[plan.intent](db, cfg, catalog, plan)
    elapsed = int((time.perf_counter() - started) * 1000)
    payload.update(
        {
            "query": text,
            "intent": plan.intent,
            "intent_zh": INTENTS.get(plan.intent, plan.intent),
            "parsed": plan.to_dict(),
            "latency_ms": elapsed,
        }
    )
    payload.setdefault("results", [])
    payload.setdefault("notes", [])
    payload.setdefault("suggestions", [])
    try:
        payload["query_log_id"] = db.log_query(
            raw_text=text,
            plan=plan.to_dict(),
            parser="rule",
            result_count=len(payload.get("results") or []),
            answer=str(payload.get("answer", "")),
            latency_ms=elapsed,
        )
    except Exception:
        payload["query_log_id"] = None
    return payload


def _answer_list_legacy(db: Database, cfg: Config, catalog: ObjectCatalog, plan: QueryPlan) -> dict | None:
    """legacy 链路（detections 表）的"桌上有什么"，供旧 pipeline 兼容使用。

    v8 是产品主路径；这里只在 v8 没有任何 observation 时兜底，避免旧数据/旧测试失效。
    """
    captures = db.list_captures(limit=5)
    if not captures:
        return None
    target = None
    for cap in captures:
        if int(cap.get("det_count") or 0) > 0:
            target = cap
            break
    if target is None:
        cap = captures[0]
        when = (
            cap.get("captured_at_local")
            or local_display(cap.get("captured_at_utc"), cfg.app.tz)
            or "时间未知"
        )
        return {
            "ok": True,
            "status": "empty",
            "answer": f"最近一次抓拍（{when}）没有识别到物品。可能是画面里没有词表内的物品，或光线/距离不理想。",
            "results": [],
            "notes": [],
            "suggestions": _suggestions(catalog),
        }
    dets = db.detections_for_capture(int(target["id"]))
    items: list[dict] = []
    seen: set[tuple] = set()
    for d in dets:
        key = (d.get("name_zh"), d.get("region_name"))
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "class_zh": d.get("name_zh"),
                "label": d.get("name_zh"),
                "confidence": round(float(d.get("conf") or 0), 4),
                "zone": d.get("region_name") or "未分区",
                "capture_id": target["id"],
            }
        )
    if plan.region:
        items = [i for i in items if i["zone"] == plan.region]
    when = (
        target.get("captured_at_local")
        or local_display(target.get("captured_at_utc"), cfg.app.tz)
        or "时间未知"
    )
    if not items:
        return {
            "ok": True,
            "status": "empty",
            "answer": f"最近一次有物品的抓拍（{when}）里没有符合条件的结果。",
            "results": [],
            "notes": [],
            "suggestions": _suggestions(catalog),
        }
    grouped: dict[str, list[str]] = {}
    for item in items:
        grouped.setdefault(str(item["class_zh"]), [])
        if item["zone"] not in grouped[str(item["class_zh"])]:
            grouped[str(item["class_zh"])].append(item["zone"])
    parts = []
    for cls, zones in grouped.items():
        parts.append(f"{cls}（{'、'.join(zones)}）")
    return {
        "ok": True,
        "status": "found",
        "answer": f"最近一次抓拍（{when}）识别到：" + "、".join(parts) + "。",
        "results": items,
        "notes": [],
        "suggestions": _suggestions(catalog),
    }