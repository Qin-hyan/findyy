"""Object Identity Engine v8.
Hard separation:
- Observation is created before identity and may stay unresolved forever.
- Object is created only by a user claim (or an explicit legacy migration of a
  user-confirmed record).  A VLM response can never create an Object.
- Identity candidates are suggestions, not truth.  Auto-linking only applies to
  an already confirmed Object, never to creation.
"""


from __future__ import annotations

import logging

log = logging.getLogger(__name__)

import json
import math
import re
import sqlite3
from collections import Counter
from typing import Any

from ..config import Config
from ..db import Database
from .appearance_embed import AppearanceEmbedder, cosine
from ..util import utc_now_iso
from .store import V8Store, new_uid

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def _tokens(text: str) -> set[str]:
    text = (text or "").lower()
    out = {t for t in _TOKEN_RE.findall(text) if t.strip()}
    # 2-gram 对中文描述更稳，不依赖任何视觉模型。
    compact = re.sub(r"[^\w\u4e00-\u9fff]+", "", text)
    out.update(compact[i:i + 2] for i in range(max(0, len(compact) - 1)))
    return out


def _text_similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(max(1, min(len(ta), len(tb))))


def _color_hist(obs: dict) -> list[float]:
    appearance = obs.get("appearance") or {}
    raw = appearance.get("color_hist") if isinstance(appearance, dict) else None
    if not raw:
        try:
            raw = (json.loads(obs.get("appearance_json") or "{}")).get("color_hist")
        except (TypeError, ValueError):
            raw = None
    return [float(v) for v in raw] if isinstance(raw, list) else []


def _color_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.5
    sa, sb = sum(a), sum(b)
    if sa > 0:
        a = [v / sa for v in a]
    if sb > 0:
        b = [v / sb for v in b]
    return max(0.0, 1.0 - 0.5 * sum(abs(x - y) for x, y in zip(a, b)))


def _parse_bbox(value: str | None) -> tuple[float, float, float, float] | None:
    try:
        parts = tuple(float(v) for v in str(value or "").split(","))
    except ValueError:
        return None
    return parts if len(parts) == 4 else None


def _iou(a, b) -> float:
    if not a or not b:
        return 0.0
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    bb = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / (aa + bb - inter) if aa + bb - inter > 0 else 0.0


def _time_similarity(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 0.5
    from datetime import datetime

    try:
        da = datetime.fromisoformat(str(a).replace("Z", "+00:00"))
        db = datetime.fromisoformat(str(b).replace("Z", "+00:00"))
    except ValueError:
        return 0.5
    delta = abs((da - db).total_seconds())
    if delta <= 3600:
        return 1.0
    if delta <= 86400:
        return 0.8
    if delta <= 7 * 86400:
        return 0.6
    return 0.3


class ObjectIdentityEngine:
    def __init__(self, cfg: Config, db: Database):
        self.cfg = cfg
        self.db = db
        self.store = V8Store(db)

    # ---------------- scoring ----------------
    def _object_observations(self, object_uid: str) -> list[dict]:
        return self.store.list_observations(object_uid=object_uid, limit=500)

    def _score(self, observation: dict, target_observations: list[dict]) -> tuple[float, dict]:
        if not target_observations:
            return 0.0, {"reason": "目标 Object 没有观察证据"}
        incoming = " ".join(
            [
                str(observation.get("category") or ""),
                str(observation.get("description") or ""),
                json.dumps(observation.get("appearance") or {}, ensure_ascii=False),
            ]
        )
        in_color = _color_hist(observation)
        in_embedding = None
        if bool(getattr(getattr(self.cfg, "embedding", None), "enabled", False)):
            saved = self.store.get_embedding(str(observation.get("observation_uid") or ""))
            if saved:
                in_embedding = saved.get("vector")
        in_bbox = _parse_bbox(observation.get("bbox_norm"))
        best_text = best_color = best_iou = best_time = 0.0
        best_region = 0.0
        best_same_camera = 0.0
        best_embedding = 0.0
        for target in target_observations:
            target_text = " ".join(
                [
                    str(target.get("category") or ""),
                    str(target.get("description") or ""),
                    json.dumps(target.get("appearance") or {}, ensure_ascii=False),
                ]
            )
            best_text = max(best_text, _text_similarity(incoming, target_text))
            best_color = max(best_color, _color_similarity(in_color, _color_hist(target)))
            best_iou = max(best_iou, _iou(in_bbox, _parse_bbox(target.get("bbox_norm"))))
            best_time = max(
                best_time, _time_similarity(observation.get("observed_at_utc"), target.get("observed_at_utc"))
            )
            if observation.get("region_id") is not None and observation.get("region_id") == target.get("region_id"):
                best_region = 1.0
            elif observation.get("region_name") and observation.get("region_name") == target.get("region_name"):
                best_region = 1.0
            elif not observation.get("region_name") or not target.get("region_name"):
                best_region = max(best_region, 0.5)
            if observation.get("camera_id") is not None and observation.get("camera_id") == target.get("camera_id"):
                best_same_camera = 1.0
            if in_embedding:
                target_emb = self.store.get_embedding(str(target.get("observation_uid") or ""))
                if target_emb and target_emb.get("vector"):
                    # 多角度录入时逐个视角比，取最像的那个（翻面也能命中另一面）
                    best_embedding = max(best_embedding, cosine(in_embedding, target_emb["vector"]))
        emb_cfg = getattr(self.cfg, "embedding", None)
        emb_weight = 0.0
        if emb_cfg is not None and bool(getattr(emb_cfg, "enabled", False)):
            emb_weight = max(0.0, min(0.5, float(getattr(emb_cfg, "score_weight", 0.0) or 0.0)))
        scale = 1.0 - emb_weight
        score = (
            scale * 0.35 * best_text
            + scale * 0.25 * best_color
            + scale * 0.15 * best_region
            + scale * 0.10 * best_same_camera
            + scale * 0.10 * best_iou
            + scale * 0.05 * best_time
            + emb_weight * best_embedding
        )
        return float(score), {
            "text": round(best_text, 4),
            "color": round(best_color, 4),
            "region": round(best_region, 4),
            "same_camera": round(best_same_camera, 4),
            "embedding": round(best_embedding, 4),
            "bbox_iou": round(best_iou, 4),
            "time": round(best_time, 4),
        }

    # ---------------- pending / candidates ----------------
    def pending_items(self, limit: int = 100) -> list[dict]:
        rows = self.store.pending_observations(limit=max(1, min(limit, 500)))
        out = []
        for row in rows:
            candidates = self.store.list_candidates(row["observation_uid"])
            for candidate in candidates:
                if candidate.get("object_uid"):
                    candidate["candidate_object"] = self.store.get_object(candidate["object_uid"])
            out.append(
                {
                    **row,
                    "candidates": candidates,
                    "suggested_object": (
                        self.store.get_object(candidates[0]["object_uid"])
                        if candidates and candidates[0].get("object_uid")
                        else None
                    ),
                }
            )
            if len(out) >= limit:
                break
        return out

    def evaluate_observation(self, observation_uid: str) -> dict:
        observation = self.store.get_observation(observation_uid)
        if observation is None:
            raise KeyError("Observation 不存在")
        if observation.get("object_uid"):
            return {"observation_uid": observation_uid, "status": "already_linked"}
        objects = self.store.list_objects(status="ACTIVE", limit=2000)
        scored: list[tuple[float, dict, dict]] = []
        for obj in objects:
            target_obs = self._object_observations(obj["object_uid"])
            # 同一帧里已经有一个框属于该 Object 时，另一个框不可能是同一物品。
            if any(
                int(o.get("capture_id") or 0) == int(observation.get("capture_id") or 0)
                for o in target_obs
            ):
                continue
            score, evidence = self._score(observation, target_obs)
            if score > 0:
                scored.append((score, obj, evidence))
        scored.sort(key=lambda item: item[0], reverse=True)
        top = scored[: max(1, int(self.cfg.vision.v2_max_candidates))]
        margin = None
        if len(scored) >= 2:
            margin = scored[0][0] - scored[1][0]
        candidates = []
        for score, obj, evidence in top:
            if score < float(self.cfg.vision.v2_candidate_threshold):
                continue
            candidate = self.store.add_candidate(
                observation_uid=observation_uid,
                object_uid=obj["object_uid"],
                candidate_type="existing_object",
                score=score,
                margin=margin,
                reason=(
                    f"文本 {evidence['text']:.2f} / 颜色 {evidence['color']:.2f}"
                    f" / 区域 {evidence['region']:.2f} / 同相机 {evidence['same_camera']:.2f}"
                ),
                evidence=evidence,
            )
            candidates.append(candidate)
        if candidates:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE observations SET identity_status='candidate' WHERE observation_uid=?",
                    (observation_uid,),
                )
        auto = (
            bool(self.cfg.vision.v2_auto_link_existing)
            and len(scored) > 0
            and scored[0][0] >= float(self.cfg.vision.v2_auto_link_threshold)
            and (margin is None or margin >= float(self.cfg.vision.v2_match_margin))
            and observation.get("recognition_status") == "recognized"
            and (scored[0][1].get("status") == "ACTIVE")
        )
        if auto:
            object_uid = scored[0][1]["object_uid"]
            with self.db.connect() as conn:
                self.store.assign_observation(observation_uid, object_uid, identity_status="linked", conn=conn)
                self.store.add_event(
                    event_type="observation_auto_linked",
                    object_uid=object_uid,
                    observation_uid=observation_uid,
                    actor="system",
                    payload={"score": round(scored[0][0], 4), "margin": margin},
                    conn=conn,
                )
                self.store.refresh_object_summary(object_uid, conn=conn)
            return {
                "observation_uid": observation_uid,
                "status": "linked",
                "object_uid": object_uid,
                "score": round(scored[0][0], 4),
                "margin": margin,
                "candidates": candidates,
            }
        auto_created = self._auto_create_object(observation)
        if auto_created is not None:
            return {
                "observation_uid": observation_uid,
                "status": auto_created["status"],
                "object_uid": auto_created["object_uid"],
                "candidates": candidates,
                "auto_create": True,
            }
        return {
            "observation_uid": observation_uid,
            "status": "candidate" if candidates else "unresolved",
            "candidates": candidates,
            "top_score": round(scored[0][0], 4) if scored else 0.0,
            "margin": margin,
        }

    # ---------------- 自动建物品 ----------------
    _JUNK_CATEGORIES = {"", "未知物品", "未知", "其他", "物品", "桌面", "背景"}

    def _normalized_category(self, observation: dict) -> str:
        return str(observation.get("category") or "").strip()

    def _auto_create_object(self, observation: dict) -> dict | None:
        """自动建物品 / 自动关联同类物品（用户 2026-12-05 决定）。

        规则（刻意保守，避免物品表爆炸）：
        1. 开关关闭、或未识别、或置信度低于阈值 → 不动；
        2. 类别是"未知/其他/桌面"这类无意义值 → 不动；
        3. 已有同类 ACTIVE 物品且该物品**没有**在本帧出现过 → 关联到它（位置变化即移动）；
        4. 否则新建物品，名字用模型给的类别（user_confirmed=False，表示自动建立）。
        """
        if not bool(self.cfg.vision.v2_auto_create_enabled):
            return None
        if str(observation.get("recognition_status") or "") != "recognized":
            return None
        category = self._normalized_category(observation)
        if category in self._JUNK_CATEGORIES:
            return None
        try:
            confidence = float(observation.get("confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < float(self.cfg.vision.v2_auto_create_threshold):
            return None

        observation_uid = str(observation["observation_uid"])
        capture_id = int(observation.get("capture_id") or 0)

        # 先用外观指纹跨类别找：翻面后模型可能改名（"耳机盒"→"白色充电盒"），
        # 但视觉指纹仍接近同一件物品。命中就直接关联，不再新建。
        emb_cfg = getattr(self.cfg, "embedding", None)
        if emb_cfg is not None and bool(getattr(emb_cfg, "enabled", False)):
            in_emb = self.store.get_embedding(observation_uid)
            if in_emb and in_emb.get("vector"):
                threshold = float(getattr(emb_cfg, "link_threshold", 0.82))
                best_obj, best_score = None, 0.0
                for obj in self.store.list_objects(status="ACTIVE", limit=2000):
                    if any(
                        int(o.get("capture_id") or 0) == capture_id
                        for o in self._object_observations(obj["object_uid"])
                    ):
                        continue
                    for emb in self.store.embeddings_for_object(obj["object_uid"]):
                        score = cosine(in_emb["vector"], emb.get("vector") or [])
                        if score > best_score:
                            best_obj, best_score = obj, score
                if best_obj is not None and best_score >= threshold:
                    with self.db.connect() as conn:
                        self.store.assign_observation(
                            observation_uid, best_obj["object_uid"],
                            identity_status="embedding_linked", conn=conn,
                        )
                        self.store.add_event(
                            event_type="observation_embedding_linked",
                            object_uid=best_obj["object_uid"],
                            observation_uid=observation_uid,
                            actor="system",
                            payload={"cosine": round(best_score, 4),
                                     "category_seen": category,
                                     "category_known": best_obj.get("category")},
                            conn=conn,
                        )
                        self.store.refresh_object_summary(best_obj["object_uid"], conn=conn)
                    return {"status": "embedding_linked", "object_uid": best_obj["object_uid"]}

        same_category: list[dict] = []
        if bool(self.cfg.vision.v2_auto_link_same_category):
            for obj in self.store.list_objects(status="ACTIVE", limit=2000):
                if str(obj.get("category") or "").strip() != category:
                    continue
                if any(
                    int(o.get("capture_id") or 0) == capture_id
                    for o in self._object_observations(obj["object_uid"])
                ):
                    continue  # 同一帧里已有该物品的框，不能把一个框算成它
                same_category.append(obj)

        if same_category:
            same_category.sort(
                key=lambda o: str(o.get("last_observed_at_utc") or ""), reverse=True
            )
            target = same_category[0]
            with self.db.connect() as conn:
                self.store.assign_observation(
                    observation_uid, target["object_uid"], identity_status="auto_created", conn=conn
                )
                self.store.add_event(
                    event_type="observation_auto_linked_category",
                    object_uid=target["object_uid"],
                    observation_uid=observation_uid,
                    actor="system",
                    payload={"category": category, "confidence": round(confidence, 4),
                             "reason": "same_category"},
                    conn=conn,
                )
                self.store.refresh_object_summary(target["object_uid"], conn=conn)
            return {"status": "auto_linked", "object_uid": target["object_uid"]}

        obj = self.store.create_object(
            display_name=category,
            category=category,
            description=str(observation.get("description") or "") or None,
            user_confirmed=False,
        )
        with self.db.connect() as conn:
            self.store.assign_observation(
                observation_uid, obj["object_uid"], identity_status="auto_created", conn=conn
            )
            self.store.add_event(
                event_type="object_auto_created",
                object_uid=obj["object_uid"],
                observation_uid=observation_uid,
                actor="system",
                payload={"category": category, "confidence": round(confidence, 4)},
                conn=conn,
            )
            self.store.refresh_object_summary(obj["object_uid"], conn=conn)
        return {"status": "auto_created", "object_uid": obj["object_uid"]}

    # ---------------- object lifecycle ----------------
    def create_object_from_observation(
        self,
        observation_uid: str,
        *,
        name: str,
        description: str | None = None,
        category: str | None = None,
        actor: str = "user",
        backfill: bool = True,
    ) -> dict:
        obs = self.store.get_observation(observation_uid)
        if obs is None:
            raise KeyError("Observation 不存在")
        if obs.get("object_uid"):
            raise ValueError("Observation 已归属 Object，请使用重新归属/拆分")
        clean = (name or "").strip()
        if not clean:
            raise ValueError("物品名称不能为空")
        with self.db.connect() as conn:
            obj = self.store.create_object(
                display_name=clean,
                category=category or obs.get("category"),
                description=description,
                status="ACTIVE",
                user_confirmed=True,
                cover_path=obs.get("image_path"),
                conn=conn,
            )
            object_uid = obj["object_uid"]
            self.store.assign_observation(observation_uid, object_uid, identity_status="confirmed", conn=conn)
            claim = self.store.create_claim(
                observation_uid=observation_uid,
                object_uid=object_uid,
                user_name=clean,
                conn=conn,
            )
            self.store.add_event(
                event_type="object_created",
                object_uid=object_uid,
                observation_uid=observation_uid,
                actor=actor,
                payload={"claim_uid": claim["claim_uid"], "name": clean},
                conn=conn,
            )
            self.store.refresh_object_summary(object_uid, conn=conn)
        result = {
            "ok": True,
            "object_uid": object_uid,
            "claim_uid": claim["claim_uid"],
            "observation_uid": observation_uid,
            "created": True,
            "backfill": None,
        }
        if backfill:
            result["backfill"] = self.backfill(object_uid, actor=actor)
        # 认领后把"同款"待确认条目一并并入，避免同一物品在待确认页重复堆积
        try:
            result["merged_identical"] = self.merge_identical_pending(
                object_uid, allow_category_only=False
            )
        except Exception:  # noqa: BLE001 - 合并失败不影响认领结果
            log.warning("合并同款失败", exc_info=True)
        return result

    def merge_identical_pending(
        self, object_uid: str, *, limit: int = 2000, allow_category_only: bool = False
    ) -> dict:
        """把"同款"的待确认观察一次性并入该物品（用户 2026-12-06 要求）。

        场景：同一个物品在不同帧里被重复检测，认领其中一条后，剩下的"一模一样"
        条目本应自动消失。规则：
        * 类别名称相同（去空格、大小写不敏感）；
        * 不在该物品已有的帧里（同一帧不能有两个框属于同一物品）；
        * 若双方都有外观指纹，余弦需 ≥ merge_threshold，避免把"同名不同物"并进来。
        """
        target = self.store.get_object(object_uid)
        if target is None:
            raise KeyError("Object 不存在")
        category = str(target.get("category") or target.get("display_name") or "").strip()
        if not category:
            return {"ok": True, "merged": 0, "category": "", "skipped": "无可用类别"}

        emb_cfg = getattr(self.cfg, "embedding", None)
        emb_on = emb_cfg is not None and bool(getattr(emb_cfg, "enabled", False))
        merge_threshold = float(getattr(emb_cfg, "merge_threshold", 0.60)) if emb_cfg else 0.60
        # 没有外观指纹时，仅凭"类别相同"合并会把同类不同物并成一件
        # （例如两只不同的瓶子）。认领路径要求必须有指纹证据；
        # 用户手动触发（allow_category_only=True）才允许按类别合并。
        if not emb_on and not allow_category_only:
            return {"ok": True, "merged": 0, "category": category,
                    "skipped": "未开启外观嵌入，需手动合并"}

        target_observations = self._object_observations(object_uid)
        target_captures = {int(o["capture_id"]) for o in target_observations}
        target_embeddings = [
            e.get("vector") for e in self.store.embeddings_for_object(object_uid) if e.get("vector")
        ] if emb_on else []

        merged = 0
        skipped_embedding = 0
        for observation in self.store.unassigned_observations(limit=limit):
            obs_uid = str(observation["observation_uid"])
            if int(observation.get("capture_id") or 0) in target_captures:
                continue
            if str(observation.get("category") or "").strip().casefold() != category.casefold():
                continue
            if emb_on and target_embeddings:
                emb = self.store.get_embedding(obs_uid)
                if emb and emb.get("vector"):
                    best = max(cosine(emb["vector"], vec) for vec in target_embeddings)
                    if best < merge_threshold:
                        skipped_embedding += 1
                        continue
            with self.db.connect() as conn:
                try:
                    self.store.assign_observation(
                        obs_uid, object_uid, identity_status="merged_identical", conn=conn
                    )
                except ValueError:
                    # 同帧已经有该物品的框（target_captures 是循环开始时的快照，
                    # 合并过程中会新增帧），跳过即可，不能中断整批归并
                    continue
                self.store.add_event(
                    event_type="observation_merged_identical",
                    object_uid=object_uid,
                    observation_uid=obs_uid,
                    actor="system",
                    payload={"category": category},
                    conn=conn,
                )
            merged += 1
            target_captures.add(int(observation.get("capture_id") or 0))
        if merged:
            with self.db.connect() as conn:
                self.store.refresh_object_summary(object_uid, conn=conn)
        return {
            "ok": True,
            "merged": merged,
            "category": category,
            "skipped_embedding": skipped_embedding,
        }

    def dismiss_observation(self, observation_uid: str, *, actor: str = "user") -> dict:
        """把"根本不是物品"的待确认观察删掉（软删除，保留证据可追溯）。

        用户 2026-12-07 要求：待确认里有大量误检（桌面/背景/反光），需要能删。
        只允许删未归属的观察；已归属物品的要走拆分/重新归属。
        """
        observation = self.store.get_observation(observation_uid)
        if observation is None:
            raise KeyError("Observation 不存在")
        if observation.get("object_uid"):
            raise ValueError("该观察已归属物品，不能直接删除；请用拆分/重新归属")
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE observations SET identity_status='dismissed' WHERE observation_uid=?",
                (observation_uid,),
            )
            self.store.add_event(
                event_type="observation_dismissed",
                observation_uid=observation_uid,
                actor=actor,
                payload={"category": observation.get("category")},
                conn=conn,
            )
        return {"ok": True, "observation_uid": observation_uid, "status": "dismissed"}

    _NON_OBJECT_CATEGORIES = ("桌面", "桌面边缘", "背景", "未知物品", "未知", "物品", "其他")

    def dismiss_non_objects(
        self,
        *,
        categories: list[str] | None = None,
        limit: int = 500,
        dry_run: bool = False,
        actor: str = "user",
    ) -> dict:
        """批量清理"肯定不是物品"的待确认观察（默认：桌面/背景/未知等类别）。"""
        wanted = {
            str(c).strip()
            for c in (categories or list(self._NON_OBJECT_CATEGORIES))
            if str(c).strip()
        }
        rows = self.store.unassigned_observations(limit=max(1, min(int(limit), 5000)))
        targets = [
            r for r in rows if str(r.get("category") or "").strip() in wanted
        ]
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "matched": len(targets),
                "categories": sorted(wanted),
            }
        dismissed = 0
        for row in targets:
            try:
                self.dismiss_observation(str(row["observation_uid"]), actor=actor)
                dismissed += 1
            except (KeyError, ValueError):
                continue
        return {
            "ok": True,
            "dismissed": dismissed,
            "categories": sorted(wanted),
            "pending_left": len(self.store.unassigned_observations(limit=5000)),
        }

    def group_identical_pending(
        self, *, min_group: int = 2, limit: int = 2000, dry_run: bool = False
    ) -> dict:
        """把待确认里"同类多条"的观察自动收敛成一件物品（用户 2026-12-06 要求）。

        为什么需要：同一件物品在不同帧里被反复检测（像素风装饰品 22 条），
        用户不可能逐个认领。这里按类别分组，每组取第一条建物品、其余并入。
        `dry_run=True` 只返回将会处理的分组，不写库。
        """
        groups: dict[str, list[dict]] = {}
        for obs in self.store.unassigned_observations(limit=limit):
            category = str(obs.get("category") or "").strip()
            if category in self._JUNK_CATEGORIES:
                continue
            groups.setdefault(category, []).append(obs)

        plan = [
            {"category": cat, "count": len(items)}
            for cat, items in sorted(groups.items(), key=lambda kv: len(kv[1]), reverse=True)
            if len(items) >= max(1, int(min_group))
        ]
        if dry_run:
            return {"ok": True, "dry_run": True, "groups": plan, "objects_created": 0}

        created = 0
        merged_total = 0
        for category, items in groups.items():
            if len(items) < max(1, int(min_group)):
                continue
            items.sort(key=lambda o: str(o.get("observed_at_utc") or ""))
            first = items[0]
            try:
                claimed = self.create_object_from_observation(
                    str(first["observation_uid"]),
                    name=category,
                    category=category,
                    actor="system",
                )
            except Exception:  # noqa: BLE001 - 单组失败不影响其它组
                log.warning("自动归并 %s 失败", category, exc_info=True)
                continue
            created += 1
            # 这是显式的"归类"动作（用户点击/系统清理），允许按类别合并
            extra = self.merge_identical_pending(
                claimed["object_uid"], allow_category_only=True
            )
            merged_total += int(extra.get("merged") or 0)
        return {
            "ok": True,
            "groups": plan,
            "objects_created": created,
            "observations_merged": merged_total,
            "pending_left": len(self.store.unassigned_observations(limit=limit)),
        }

    def claim_existing(
        self,
        observation_uid: str,
        object_uid: str,
        *,
        user_name: str | None = None,
        actor: str = "user",
        backfill: bool = True,
    ) -> dict:
        observation = self.store.get_observation(observation_uid)
        target = self.store.get_object(object_uid)
        if observation is None:
            raise KeyError("Observation 不存在")
        if target is None or target.get("status") != "ACTIVE":
            raise ValueError("目标 Object 不存在或不可用")
        if user_name:
            self.store.update_object(object_uid, display_name=user_name.strip())
        with self.db.connect() as conn:
            self.store.assign_observation(observation_uid, object_uid, identity_status="confirmed", conn=conn)
            claim = self.store.create_claim(
                observation_uid=observation_uid,
                object_uid=object_uid,
                user_name=user_name or target.get("display_name"),
                conn=conn,
            )
            self.store.add_event(
                event_type="observation_claimed_existing",
                object_uid=object_uid,
                observation_uid=observation_uid,
                actor=actor,
                payload={"claim_uid": claim["claim_uid"]},
                conn=conn,
            )
            self.store.refresh_object_summary(object_uid, conn=conn)
        result = {
            "ok": True,
            "object_uid": object_uid,
            "claim_uid": claim["claim_uid"],
            "observation_uid": observation_uid,
            "created": False,
            "backfill": None,
        }
        if backfill:
            result["backfill"] = self.backfill(object_uid, actor=actor)
        return result

    def accept_candidate(self, candidate_uid: str, actor: str = "user") -> dict:
        candidate = self.store.get_candidate(candidate_uid)
        if candidate is None:
            raise KeyError("身份候选不存在")
        if candidate.get("status") != "pending":
            raise ValueError(f"候选已处理: {candidate.get('status')}")
        observation_uid = candidate["observation_uid"]
        target_uid = candidate.get("object_uid")
        if not target_uid:
            raise ValueError("候选没有目标 Object")
        target = self.store.get_object(target_uid)
        if target is None or target.get("status") != "ACTIVE":
            raise ValueError("目标 Object 不存在或不可用")
        current = self.store.get_observation(observation_uid)
        if current is None:
            raise KeyError("Observation 不存在")
        from_uid = current.get("object_uid")
        with self.db.connect() as conn:
            self.store.assign_observation(observation_uid, target_uid, identity_status="linked", conn=conn)
            self.store.resolve_candidate(candidate_uid, "accepted", resolved_by=actor, conn=conn)
            self.store.add_event(
                event_type="identity_candidate_accepted",
                object_uid=target_uid,
                observation_uid=observation_uid,
                from_object_uid=from_uid,
                to_object_uid=target_uid,
                actor=actor,
                payload={"candidate_uid": candidate_uid, "score": candidate.get("score")},
                conn=conn,
            )
            if from_uid:
                self.store.refresh_object_summary(from_uid, conn=conn)
            self.store.refresh_object_summary(target_uid, conn=conn)
        return {"ok": True, "candidate_uid": candidate_uid, "object_uid": target_uid}

    def reject_observation(self, observation_uid: str, actor: str = "user") -> dict:
        observation = self.store.get_observation(observation_uid)
        if observation is None:
            raise KeyError("Observation 不存在")
        if observation.get("object_uid"):
            raise ValueError("已归属 Object 的观察请使用 reassign/split")
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE observations SET identity_status='rejected' WHERE observation_uid=?",
                (observation_uid,),
            )
            conn.execute(
                "UPDATE identity_candidates SET status='rejected', resolved_at_utc=?, resolved_by=?"
                " WHERE observation_uid=? AND status='pending'",
                (utc_now_iso(), actor, observation_uid),
            )
            self.store.add_event(
                event_type="observation_rejected",
                observation_uid=observation_uid,
                actor=actor,
                payload={},
                conn=conn,
            )
        return {"ok": True, "observation_uid": observation_uid, "status": "rejected"}

    def reject_candidate(self, candidate_uid: str, actor: str = "user") -> dict:
        candidate = self.store.get_candidate(candidate_uid)
        if candidate is None:
            raise KeyError("身份候选不存在")
        if candidate.get("status") != "pending":
            raise ValueError(f"候选已处理: {candidate.get('status')}")
        with self.db.connect() as conn:
            self.store.resolve_candidate(candidate_uid, "rejected", resolved_by=actor, conn=conn)
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM identity_candidates WHERE observation_uid=? AND status='pending'",
                (candidate["observation_uid"],),
            ).fetchone()["n"]
            if not pending:
                conn.execute(
                    "UPDATE observations SET identity_status='unresolved' WHERE observation_uid=?"
                    " AND object_uid IS NULL",
                    (candidate["observation_uid"],),
                )
            self.store.add_event(
                event_type="identity_candidate_rejected",
                object_uid=candidate.get("object_uid"),
                observation_uid=candidate["observation_uid"],
                actor=actor,
                payload={"candidate_uid": candidate_uid},
                conn=conn,
            )
        return {"ok": True, "candidate_uid": candidate_uid, "status": "rejected"}

    # ---------------- history backfill ----------------
    def backfill(self, object_uid: str, *, actor: str = "system", limit: int = 2000, include_assigned: bool = True) -> dict:
        target = self.store.get_object(object_uid)
        if target is None or target.get("status") != "ACTIVE":
            raise KeyError("Object 不存在或不可用")
        target_observations = self._object_observations(object_uid)
        target_captures = {int(o["capture_id"]) for o in target_observations}
        candidates: list[dict] = []
        linked: list[dict] = []
        reassign: list[dict] = []
        all_obs = self.store.all_observations(limit=limit)
        max_candidates = 20
        candidate_count = 0
        for observation in all_obs:
            if candidate_count >= max_candidates:
                break
            if observation.get("object_uid") == object_uid:
                continue
            if int(observation["capture_id"]) in target_captures:
                continue
            if not include_assigned and observation.get("object_uid"):
                continue
            score, evidence = self._score(observation, target_observations)
            if score < float(self.cfg.vision.v2_candidate_threshold):
                continue
            # 只有文本或 bbox 有实质证据才进入候选；区域/同相机不能单独制造
            # 大量“看起来同区域”的历史候选。
            if observation.get("object_uid"):
                if evidence["text"] < 0.55 and evidence["bbox_iou"] < 0.65:
                    continue
            elif evidence["text"] < 0.45 and evidence["bbox_iou"] < 0.35:
                continue
            if observation.get("object_uid"):
                # 已归属其他 Object：只产生 reassign 候选，绝不静默改关系。
                candidate = self.store.add_candidate(
                    observation_uid=observation["observation_uid"],
                    object_uid=object_uid,
                    candidate_type="reassign",
                    score=score,
                    reason=f"历史已归属其他 Object，需用户确认；{evidence}",
                    evidence=evidence,
                )
                reassign.append(candidate)
                candidate_count += 1
                continue
            margin = None
            candidate = self.store.add_candidate(
                observation_uid=observation["observation_uid"],
                object_uid=object_uid,
                candidate_type="existing_object",
                score=score,
                reason=f"历史回溯候选；{evidence}",
                evidence=evidence,
            )
            auto = (
                bool(self.cfg.vision.v2_auto_link_existing)
                and score >= float(self.cfg.vision.v2_auto_link_threshold)
                and observation.get("recognition_status") == "recognized"
                and observation.get("camera_id") == (target_observations[0].get("camera_id") if target_observations else None)
            )
            if auto:
                with self.db.connect() as conn:
                    self.store.assign_observation(observation["observation_uid"], object_uid, identity_status="linked", conn=conn)
                    self.store.resolve_candidate(candidate["candidate_uid"], "accepted", resolved_by=actor, conn=conn)
                    self.store.add_event(
                        event_type="history_backfill_linked",
                        object_uid=object_uid,
                        observation_uid=observation["observation_uid"],
                        actor=actor,
                        payload={"score": round(score, 4), "evidence": evidence},
                        conn=conn,
                    )
                linked.append({"observation_uid": observation["observation_uid"], "score": round(score, 4)})
            else:
                candidates.append(candidate)
                candidate_count += 1
        if linked:
            self.store.refresh_object_summary(object_uid)
            with self.db.connect() as conn:
                self.store.add_event(
                    event_type="history_backfill_completed",
                    object_uid=object_uid,
                    actor=actor,
                    payload={"linked": linked, "candidate_count": len(candidates), "reassign_count": len(reassign)},
                    conn=conn,
                )
        return {
            "ok": True,
            "object_uid": object_uid,
            "linked": len(linked),
            "candidates": len(candidates),
            "reassign_candidates": len(reassign),
            "linked_observations": linked,
            "candidate_items": candidates[:20],
            "reassign_items": reassign[:20],
        }

    # ---------------- claim undo / reassign / merge / split ----------------
    def undo_claim(self, claim_uid: str, actor: str = "user") -> dict:
        claim = self.store.get_claim(claim_uid)
        if claim is None:
            raise KeyError("认领不存在")
        if claim.get("status") != "active":
            raise ValueError(f"认领已处理: {claim.get('status')}")
        object_uid = claim["object_uid"]
        observation_uid = claim["observation_uid"]
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE claims SET status='undone', undone_at_utc=?, updated_at_utc=? WHERE claim_uid=?",
                (utc_now_iso(), utc_now_iso(), claim_uid),
            )
            self.store.unassign_observation(observation_uid, identity_status="rejected", conn=conn)
            remaining = conn.execute(
                "SELECT COUNT(*) AS n FROM observations WHERE object_uid=?", (object_uid,)
            ).fetchone()["n"]
            if int(remaining) == 0:
                conn.execute("UPDATE objects SET status='ARCHIVED', updated_at_utc=? WHERE object_uid=?",
                             (utc_now_iso(), object_uid))
            self.store.add_event(
                event_type="claim_undone",
                object_uid=object_uid,
                observation_uid=observation_uid,
                actor=actor,
                payload={"claim_uid": claim_uid},
                conn=conn,
            )
        return {"ok": True, "claim_uid": claim_uid, "object_uid": object_uid, "observation_uid": observation_uid}

    def reassign_observation(
        self, observation_uid: str, target_object_uid: str, *, actor: str = "user", reason: str = ""
    ) -> dict:
        observation = self.store.get_observation(observation_uid)
        target = self.store.get_object(target_object_uid)
        if observation is None:
            raise KeyError("Observation 不存在")
        if target is None or target.get("status") != "ACTIVE":
            raise KeyError("目标 Object 不存在或不可用")
        from_uid = observation.get("object_uid")
        with self.db.connect() as conn:
            self.store.assign_observation(observation_uid, target_object_uid, identity_status="linked", conn=conn)
            if from_uid:
                self.store.refresh_object_summary(from_uid, conn=conn)
            self.store.refresh_object_summary(target_object_uid, conn=conn)
            self.store.add_event(
                event_type="observation_reassigned",
                object_uid=target_object_uid,
                observation_uid=observation_uid,
                from_object_uid=from_uid,
                to_object_uid=target_object_uid,
                actor=actor,
                payload={"reason": reason},
                conn=conn,
            )
            conn.execute(
                "UPDATE identity_candidates SET status='superseded', resolved_at_utc=?, resolved_by=?"
                " WHERE observation_uid=? AND status='pending'",
                (utc_now_iso(), actor, observation_uid),
            )
        return {"ok": True, "observation_uid": observation_uid, "object_uid": target_object_uid}

    # ---------------- 物品级去重（同一件东西被起了不同名字） ----------------
    @staticmethod
    def _name_tokens(name: str) -> set[str]:
        clean = "".join(ch for ch in str(name or "") if ch.isalnum())
        if len(clean) < 2:
            return {clean} if clean else set()
        return {clean[i:i + 2] for i in range(len(clean) - 1)}

    @staticmethod
    def _centroid(vectors: list[list[float]]) -> list[float]:
        if not vectors:
            return []
        dim = len(vectors[0])
        out = [0.0] * dim
        for vec in vectors:
            for i, value in enumerate(vec[:dim]):
                out[i] += value
        n = float(len(vectors))
        return [v / n for v in out]

    def find_duplicate_objects(self, *, min_score: float = 0.68, limit: int = 50) -> list[dict]:
        """找出"很可能是同一件东西"的物品对（用于人工确认或自动合并）。

        打分 = 0.65*外观最大相似度 + 0.35*名称汉字二元组重合度，同类别再 +0.05。
        先用质心粗筛（便宜），超过 0.40 才逐帧算最大值（贵）。
        """
        objects = self.store.list_objects(status="ACTIVE", limit=2000)
        info = []
        for obj in objects:
            embs = [e.get("vector") for e in self.store.embeddings_for_object(obj["object_uid"])][:30]
            embs = [v for v in embs if v]
            info.append(
                {
                    "obj": obj,
                    "embs": embs,
                    "centroid": self._centroid(embs),
                    "tokens": self._name_tokens(obj.get("display_name") or obj.get("category") or ""),
                }
            )
        pairs: list[dict] = []
        for i in range(len(info)):
            for j in range(i + 1, len(info)):
                a, b = info[i], info[j]
                cen_sim = cosine(a["centroid"], b["centroid"]) if a["centroid"] and b["centroid"] else 0.0
                if a["embs"] and b["embs"] and cen_sim < 0.40:
                    continue
                max_sim = 0.0
                for va in a["embs"][:15]:
                    for vb in b["embs"][:15]:
                        max_sim = max(max_sim, cosine(va, vb))
                        if max_sim >= 0.95:
                            break
                union = a["tokens"] | b["tokens"]
                name_sim = len(a["tokens"] & b["tokens"]) / len(union) if union else 0.0
                same_cat = 1.0 if str(a["obj"].get("category") or "") == str(b["obj"].get("category") or "") else 0.0
                score = min(1.0, 0.65 * max_sim + 0.35 * name_sim + 0.05 * same_cat)
                # 名字完全相同 = 用户眼中就是同一件东西（呈现层去重优先），直接判强重复
                if (
                    str(a["obj"].get("display_name") or "").strip()
                    and str(a["obj"].get("display_name") or "").strip()
                    == str(b["obj"].get("display_name") or "").strip()
                ):
                    score = max(score, 0.99)
                if score < float(min_score):
                    continue
                pairs.append(
                    {
                        "source": a["obj"],
                        "target": b["obj"],
                        "score": round(score, 4),
                        "embedding_max": round(max_sim, 4),
                        "name_overlap": round(name_sim, 4),
                        "same_category": bool(same_cat),
                    }
                )
        pairs.sort(key=lambda p: p["score"], reverse=True)
        return pairs[: max(1, int(limit))]

    def similar_objects(self, object_uid: str, *, limit: int = 10) -> list[dict]:
        """列出与指定物品最像的其它物品（供"合并到…"手动选择）。"""
        target = self.store.get_object(object_uid)
        if target is None:
            raise KeyError("Object 不存在")
        target_embs = [e.get("vector") for e in self.store.embeddings_for_object(object_uid)][:20]
        target_embs = [v for v in target_embs if v]
        target_cen = self._centroid(target_embs)
        target_tokens = self._name_tokens(target.get("display_name") or "")
        out = []
        for obj in self.store.list_objects(status="ACTIVE", limit=2000):
            if obj["object_uid"] == object_uid:
                continue
            embs = [e.get("vector") for e in self.store.embeddings_for_object(obj["object_uid"])][:20]
            embs = [v for v in embs if v]
            cen_sim = cosine(target_cen, self._centroid(embs)) if target_cen and embs else 0.0
            max_sim = 0.0
            for va in target_embs[:10]:
                for vb in embs[:10]:
                    max_sim = max(max_sim, cosine(va, vb))
            tokens = self._name_tokens(obj.get("display_name") or "")
            union = target_tokens | tokens
            name_sim = len(target_tokens & tokens) / len(union) if union else 0.0
            out.append(
                {
                    "object_uid": obj["object_uid"],
                    "display_name": obj.get("display_name"),
                    "category": obj.get("category"),
                    "observation_count": obj.get("observation_count"),
                    "score": round(min(1.0, 0.65 * max_sim + 0.35 * name_sim), 4),
                    "embedding_max": round(max_sim, 4),
                    "centroid": round(cen_sim, 4),
                }
            )
        out.sort(key=lambda r: r["score"], reverse=True)
        return out[: max(1, int(limit))]

    def dedupe_objects(
        self, *, min_score: float = 0.68, dry_run: bool = True, limit: int = 50, actor: str = "user"
    ) -> dict:
        """把高置信重复物品合并：观察更少的并入更多的。"""
        pairs = self.find_duplicate_objects(min_score=min_score, limit=limit)
        plan = []
        merged_uids: set[str] = set()
        merged = 0
        for pair in pairs:
            source, target = pair["source"], pair["target"]
            src_uid, dst_uid = source["object_uid"], target["object_uid"]
            if src_uid in merged_uids or dst_uid in merged_uids:
                continue
            src_count = int(source.get("observation_count") or 0)
            dst_count = int(target.get("observation_count") or 0)
            if src_count > dst_count:
                src_uid, dst_uid = dst_uid, src_uid
                src_count, dst_count = dst_count, src_count
            plan.append(
                {
                    "source": source.get("display_name"),
                    "source_uid": src_uid,
                    "target": target.get("display_name"),
                    "target_uid": dst_uid,
                    "score": pair["score"],
                }
            )
            if dry_run:
                merged_uids.update({src_uid, dst_uid})
                continue
            try:
                self.merge_objects(src_uid, dst_uid, actor=actor)
                merged += 1
                merged_uids.update({src_uid, dst_uid})
            except Exception:  # noqa: BLE001 - 单组失败不拖垮整批合并
                log.warning("合并 %s -> %s 失败", src_uid, dst_uid, exc_info=True)
                continue
        return {
            "ok": True,
            "dry_run": dry_run,
            "candidates": len(pairs),
            "merged": merged,
            "plan": plan[: max(1, int(limit))],
            "objects_left": len(self.store.list_objects(status="ACTIVE", limit=2000)),
        }

    def cleanup_same_frame_duplicates(self, *, dry_run: bool = True, limit: int = 2000) -> dict:
        """清理"同一物品在同一帧里被塞了多个框"的历史脏数据。

        每组只保留置信度最高的那个框，其余置为未归属（记录保留，可追溯）。
        """
        with self.db.connect() as conn:
            groups = conn.execute(
                "SELECT object_uid, capture_id, COUNT(*) c FROM observations"
                " WHERE object_uid IS NOT NULL GROUP BY object_uid, capture_id"
                " HAVING c > 1 ORDER BY c DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            plan: list[dict] = []
            cleaned = 0
            for group in groups:
                object_uid = group["object_uid"]
                capture_id = int(group["capture_id"])
                rows = conn.execute(
                    "SELECT observation_uid FROM observations"
                    " WHERE object_uid=? AND capture_id=?"
                    " ORDER BY COALESCE(confidence,0) DESC",
                    (object_uid, capture_id),
                ).fetchall()
                keep_uid = rows[0]["observation_uid"] if rows else None
                extra = [r["observation_uid"] for r in rows[1:]]
                plan.append(
                    {
                        "object_uid": object_uid,
                        "capture_id": capture_id,
                        "kept": keep_uid,
                        "unassigned": len(extra),
                    }
                )
                if dry_run or not extra:
                    continue
                for uid in extra:
                    conn.execute(
                        # 独立状态：不进"待确认"队列（同框重复框不是用户需要处理的东西）
                        "UPDATE observations SET object_uid=NULL,"
                        " identity_status='duplicate_same_frame' WHERE observation_uid=?",
                        (uid,),
                    )
                cleaned += len(extra)
        return {
            "ok": True,
            "dry_run": dry_run,
            "groups": len(plan),
            "unassigned": cleaned if not dry_run else sum(p["unassigned"] for p in plan),
            "plan": plan[:20],
        }

    def merge_objects(self, source_uid: str, target_uid: str, *, actor: str = "user") -> dict:
        if source_uid == target_uid:
            raise ValueError("不能合并同一个 Object")
        source = self.store.get_object(source_uid)
        target = self.store.get_object(target_uid)
        if source is None or target is None:
            raise KeyError("Object 不存在")
        if source.get("status") != "ACTIVE" or target.get("status") != "ACTIVE":
            raise ValueError("只能合并 ACTIVE Object")
        with self.db.connect() as conn:
            before = conn.execute(
                "SELECT COUNT(*) AS n FROM observations WHERE object_uid=?", (source_uid,)
            ).fetchone()["n"]
            # 同一帧冲突处理：目标已有该帧的框时，源在那一帧的框改为未归属（保留记录）
            conn.execute(
                "UPDATE observations SET object_uid=NULL, identity_status='rejected'"
                " WHERE object_uid=? AND capture_id IN ("
                "   SELECT capture_id FROM observations WHERE object_uid=?)",
                (source_uid, target_uid),
            )
            conn.execute("UPDATE observations SET object_uid=? WHERE object_uid=?", (target_uid, source_uid))
            conn.execute("UPDATE claims SET object_uid=? WHERE object_uid=?", (target_uid, source_uid))
            conn.execute("UPDATE object_moves SET object_uid=? WHERE object_uid=?", (target_uid, source_uid))
            conn.execute("UPDATE OR REPLACE identity_candidates SET object_uid=? WHERE object_uid=?",
                     (target_uid, source_uid))
            conn.execute("UPDATE object_tracks SET object_uid=? WHERE object_uid=?",
                         (target_uid, source_uid))
            conn.execute("UPDATE objects SET status='MERGED', updated_at_utc=? WHERE object_uid=?",
                         (utc_now_iso(), source_uid))
            self.store.refresh_object_summary(target_uid, conn=conn)
            self.store.add_event(
                event_type="objects_merged",
                object_uid=target_uid,
                from_object_uid=source_uid,
                to_object_uid=target_uid,
                actor=actor,
                payload={"moved_observations": int(before)},
                conn=conn,
            )
        return {"ok": True, "source_object_uid": source_uid, "target_object_uid": target_uid,
                "moved_observations": int(before)}

    def split_object(
        self, object_uid: str, observation_uids: list[str], *, name: str, actor: str = "user"
    ) -> dict:
        source = self.store.get_object(object_uid)
        if source is None:
            raise KeyError("Object 不存在")
        ids = sorted({str(x) for x in observation_uids if x})
        if not ids:
            raise ValueError("没有选择要拆分的 Observation")
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT observation_uid FROM observations WHERE object_uid=? AND observation_uid IN ("
                + ",".join("?" * len(ids)) + ")",
                (object_uid, *ids),
            ).fetchall()
            if len(rows) != len(ids):
                raise ValueError("部分 Observation 不属于该 Object")
            new_obj = self.store.create_object(
                display_name=(name or source.get("display_name") or "拆分物品").strip(),
                category=source.get("category"),
                description=source.get("description"),
                status="ACTIVE",
                user_confirmed=True,
                cover_path=source.get("cover_path"),
                conn=conn,
            )
            new_uid = new_obj["object_uid"]
            conn.execute(
                "UPDATE observations SET object_uid=?, identity_status='linked' WHERE observation_uid IN ("
                + ",".join("?" * len(ids)) + ")",
                (new_uid, *ids),
            )
            self.store.refresh_object_summary(object_uid, conn=conn)
            self.store.refresh_object_summary(new_uid, conn=conn)
            self.store.add_event(
                event_type="object_split",
                object_uid=new_uid,
                from_object_uid=object_uid,
                to_object_uid=new_uid,
                actor=actor,
                payload={"observation_uids": ids, "name": name},
                conn=conn,
            )
        return {"ok": True, "source_object_uid": object_uid, "new_object_uid": new_uid,
                "observation_uids": ids}

    # ---------------- read models ----------------
    def object_timeline(self, object_uid: str, limit: int = 500) -> dict:
        obj = self.store.get_object(object_uid)
        if obj is None:
            raise KeyError("Object 不存在")
        observations = self.store.list_observations(object_uid=object_uid, limit=limit)
        with self.db.connect() as conn:
            moves = conn.execute(
                "SELECT * FROM object_moves WHERE object_uid=? ORDER BY moved_at_utc ASC, id ASC LIMIT ?",
                (object_uid, max(1, min(limit, 1000))),
            ).fetchall()
            tracks = [dict(r) for r in conn.execute(
                "SELECT * FROM object_tracks WHERE object_uid=? ORDER BY started_at_utc ASC, id ASC",
                (object_uid,),
            ).fetchall()]
            for track in tracks:
                track["observations"] = [
                    dict(r) for r in conn.execute(
                        "SELECT observation_uid FROM observation_tracks WHERE track_uid=?"
                        " ORDER BY linked_at_utc ASC",
                        (track["track_uid"],),
                    ).fetchall()
                ]
        return {
            "object": obj,
            "observations": observations,
            "moves": [dict(m) for m in moves],
            "tracks": tracks,
            "first_observation": observations[-1] if observations else None,
            "last_observation": observations[0] if observations else None,
            "observation_count": len(observations),
        }

    def object_detail(self, object_uid: str) -> dict:
        data = self.object_timeline(object_uid)
        data["events"] = self.store.list_events(object_uid=object_uid, limit=100)
        with self.db.connect() as conn:
            claims = [dict(r) for r in conn.execute(
                "SELECT * FROM claims WHERE object_uid=? ORDER BY id DESC LIMIT 50", (object_uid,)
            ).fetchall()]
            candidates = [self.store._candidate_view(dict(r)) for r in conn.execute(
                "SELECT * FROM identity_candidates WHERE object_uid=? ORDER BY id DESC LIMIT 100",
                (object_uid,),
            ).fetchall()]
        data["claims"] = claims
        data["candidates"] = candidates
        return data
