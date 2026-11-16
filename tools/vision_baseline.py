#!/usr/bin/env python
"""Findy 视觉 / 物品身份关联基线测量（可复现、可参数化、不依赖网络）。

默认输入：真实 ESP32-S3-EYE 抓拍目录（同一桌面、同一机位、2026-10-29 当天 12 帧）。
默认输出：`.tmp/vision_baseline/`（独立 DB / 图片 / 裁剪 / JSON / 缓存），不写 `data/`。

测量内容
  B1 逐图检测基线：每帧类别/置信度/检出数、detect_ms / embed_ms / process_ms 的 min·median·max。
  B2 "重复出现被当成新物品"：
     - 协议 A：同一批 12 帧按时间顺序跑两轮（round1 建库、round2 再次出现）——任务字面协议；
     - 协议 B：真实时间序前半（frame 0-5）建库，后半（frame 6-11，含 3 帧全遮挡空白帧与
       12 小时后的桌面全景）作为"再次出现"——更接近真实漏检/遮挡/跨时段重现。
  B3 阈值敏感性：固定 round1 gallery，对 round2 观测重打分，扫 accept 0.70-0.90 × uncertain 0.55-0.75。
  B4 遮挡/离场：按类别构造"消失 k 帧后重现"序列，统计重现时延续已有 track 还是新建。

实现要点
  - 检测/embedding 只推理一遍并缓存；其后所有协议都跑**未修改的** FindyPipeline 关联逻辑
    （CachedDetector / CachedEmbedder 只回放其输出）。这样多协议对比不会重复付出 OWLv2 的 CPU 时间，
    而身份关联、三态判定、track 更新、DB 写入走的仍是生产代码。
  - 两轮时间戳采用"相对当前墙钟"的协议（见输出 protocol 字段）：round1 保持真实帧间间隔但平移到
    现在之前，round2 在 round1 之后约 8 分钟。原因是 matcher.recency_score 用的是 utc_now() 而不是
    当前观测时间；若直接使用 2026-10-29 的历史时间戳，所有 track 都会被当成 18 天前而低估 recency。

模式
  all      推理缓存 -> 协议 A/B -> 阈值网格 -> 实例级标注统计（无 labels 则输出 skeleton）
  infer    只做检测/embedding 推理并写缓存与 B1
  rounds   用已有缓存跑协议 A/B（无缓存则先推理）
  rescore  用已有缓存 + round1 快照做阈值网格
  analyze  用人工标注 labels.json 做实例级统计
  cache    仅从已有 rounds DB 重建缓存（排障用）

用法
  .venv314\\Scripts\\python.exe tools\\vision_baseline.py --mode all
  .venv314\\Scripts\\python.exe tools\\vision_baseline.py --mode rescore   # 不加载模型
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

DEFAULT_IMAGES_DIR = (
    REPO_ROOT
    / "data"
    / "acceptance_workbench"
    / "real_20261029_122456"
    / "images"
    / "2026"
    / "10"
    / "29"
)
DEFAULT_OUT_DIR = REPO_ROOT / ".tmp" / "vision_baseline"

_FRAME_RE = re.compile(r"(\d{8})T(\d{6})Z")
_ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"

STATUS_KEYS = ("matched", "ambiguous", "new")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(_ISO_FMT)


def parse_frame_time(path: Path) -> datetime:
    m = _FRAME_RE.search(path.name)
    if not m:
        raise ValueError(f"文件名缺少 UTC 时间戳: {path.name}")
    return datetime.strptime(m.group(1) + "T" + m.group(2) + "Z", "%Y%m%dT%H%M%SZ").replace(
        tzinfo=timezone.utc
    )


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"写出 {path} ({path.stat().st_size} bytes)")


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def image_key(image) -> str:
    return hashlib.sha256(image.tobytes()).hexdigest()


def min_median_max(values: list[float]) -> dict:
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return {"min": None, "median": None, "max": None, "n": 0}
    return {
        "min": round(vals[0], 1),
        "median": round(statistics.median(vals), 1),
        "max": round(vals[-1], 1),
        "n": len(vals),
    }


# ---------------------------------------------------------------------------
# 缓存检测器 / embedder：只回放已测得的模型输出，关联逻辑仍走生产代码
# ---------------------------------------------------------------------------
class CacheCursor:
    def __init__(self):
        self.key: str | None = None


class CachedDetector:
    name = "cached-owlv2"

    def __init__(self, frames: dict, cursor: CacheCursor):
        self.frames = frames
        self.cursor = cursor
        self._load_error = None
        self.hits = 0

    def status(self) -> dict:
        return {"backend": self.name, "loaded": True, "error": None, "frames_cached": len(self.frames)}

    def detect(self, image):
        from findy.detector import Detection

        key = image_key(image)
        item = self.frames.get(key)
        if item is None:
            raise RuntimeError(f"缓存中没有该帧的检测结果: {key[:12]}")
        self.cursor.key = key
        self.hits += 1
        return [
            Detection(
                class_zh=d["class_zh"],
                class_en=d["class_en"],
                confidence=d["confidence"],
                bbox_px=tuple(d["bbox_px"]),
                raw_label=d.get("raw_label", ""),
            )
            for d in item["detections"]
        ]


class CachedEmbedder:
    name = "cached-dinov2"

    def __init__(self, frames: dict, cursor: CacheCursor, dim: int = 384):
        self.frames = frames
        self.cursor = cursor
        self.dim = dim
        self._load_error = None

    def status(self) -> dict:
        return {"backend": self.name, "loaded": True, "dim": self.dim, "error": None}

    def embed(self, crops):
        import numpy as np

        if not crops:
            return np.zeros((0, self.dim), dtype=np.float32)
        item = self.frames.get(self.cursor.key or "")
        if item is None:
            raise RuntimeError("缓存中没有当前帧的 embedding")
        embs = item["embeddings"]
        if len(embs) != len(crops):
            raise RuntimeError(f"缓存 embedding 数不匹配: {len(embs)} != {len(crops)}")
        return np.asarray(embs, dtype=np.float32)


# ---------------------------------------------------------------------------
# 环境
# ---------------------------------------------------------------------------
def load_config_for_run(out_dir: Path, db_name: str = "rounds.sqlite"):
    from findy.config import load_config

    cfg = load_config()
    cfg.app.data_dir = str(out_dir)
    cfg.app.db_path = str(out_dir / db_name)
    cfg.app.images_dir = str(out_dir / "images")
    cfg.app.crops_dir = str(out_dir / "crops")
    return cfg


def reset_workdir(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in ("images", "crops"):
        d = out_dir / name
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)


def fresh_db(cfg) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(cfg.db_path) + suffix)
        if p.exists():
            p.unlink()


def build_pipeline(cfg, real_models: bool):
    from findy.classes import load_catalog
    from findy.db import Database
    from findy.pipeline import FindyPipeline
    from findy.zones import load_regions

    catalog = load_catalog(cfg.objects_file)
    regions = load_regions(cfg.zones_file)
    if real_models:
        from findy.detector import Owlv2Detector
        from findy.embedder import Dinov2Embedder

        detector = Owlv2Detector(cfg.detector, catalog, REPO_ROOT)
        embedder = Dinov2Embedder(cfg.embedder, REPO_ROOT)
    else:
        detector = None
        embedder = None
    db = Database(cfg.db_path)
    pipe = FindyPipeline(cfg, db, catalog, detector, embedder, regions)
    pipe.initialize()
    if real_models:
        t0 = time.perf_counter()
        pipe.warmup()
        log(f"模型预热完成 {time.perf_counter() - t0:.1f}s; model_errors={pipe.model_errors}")
        if pipe.model_errors:
            raise RuntimeError("模型加载失败: " + " | ".join(pipe.model_errors))
    return pipe, db, catalog, regions


def inject_cached(pipe, cache: dict) -> None:
    """cache 为 model_cache.json 的内容；只替换模型输出，关联逻辑仍是生产代码。"""
    frames = cache.get("frames", cache)
    cursor = CacheCursor()
    pipe.detector = CachedDetector(frames, cursor)
    pipe.embedder = CachedEmbedder(frames, cursor)


# ---------------------------------------------------------------------------
# 推理一遍并写缓存
# ---------------------------------------------------------------------------
def do_infer(args, cfg, frames: list[Path]) -> dict:
    reset_workdir(args.out_dir)
    fresh_db(cfg)
    pipe, db, catalog, regions = build_pipeline(cfg, real_models=True)

    real_times = [parse_frame_time(p) for p in frames]
    now = utc_now()
    span = real_times[-1] - real_times[0]
    base = now - span - timedelta(minutes=5)
    metas = []
    from findy.sources import CaptureMeta

    tz = ZoneInfo(cfg.app.tz)
    for i, p in enumerate(frames):
        captured = base + (real_times[i] - real_times[0])
        metas.append(
            CaptureMeta(
                source="esp32",
                source_ref="baseline:" + p.name,
                camera_name="ESP32-S3-EYE",
                time_synced=True,
                time_source="sntp",
                captured_at_utc=to_iso(captured),
                captured_at_local=captured.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S"),
                epoch_s=captured.timestamp(),
                device_seq=None,
            )
        )

    rows = []
    cache_frames: dict[str, dict] = {}
    for idx, (path, meta) in enumerate(zip(frames, metas)):
        jpeg = path.read_bytes()
        t0 = time.perf_counter()
        res = pipe.observe(jpeg, meta)
        wall = time.perf_counter() - t0
        log(
            f"infer frame{idx:02d} {path.name} ok={res.ok} dets={len(res.detections)} wall={wall:.1f}s"
        )
        row = {
            "frame_index": idx,
            "file": path.name,
            "capture_id": res.capture_id,
            "ok": res.ok,
            "error": res.error,
            "detections": res.detections,
            "wall_s": round(wall, 3),
        }
        rows.append(row)
        # 从 DB 取回该帧检测的 embedding / 颜色直方图 / 区域，构建缓存
        with db.connect() as conn:
            det_rows = conn.execute(
                "SELECT d.*, oc.name_zh AS nz, oc.name_en AS ne FROM detections d"
                " JOIN object_classes oc ON oc.id=d.class_id"
                " WHERE d.capture_id=? ORDER BY d.id",
                (int(res.capture_id),),
            ).fetchall()
        from findy.imaging import color_features, load_image

        image = load_image(jpeg)
        key = image_key(image)
        cached_dets = []
        embeddings = []
        for d in det_rows:
            cached_dets.append(
                {
                    "class_id": int(d["class_id"]),
                    "class_zh": d["nz"],
                    "class_en": d["ne"],
                    "confidence": float(d["conf"]),
                    "bbox_px": [float(v) for v in str(d["bbox_px"]).split(",")],
                    "bbox_norm": [float(v) for v in str(d["bbox_norm"]).split(",")],
                    "region_id": d["region_id"],
                    "region_name": d["region_name"],
                    "crop_path": d["crop_path"],
                    "color_hist": [float(v) for v in color_features(load_image(Path(d["crop_path"]).read_bytes()) if Path(d["crop_path"]).exists() else image)[2]],
                }
            )
            emb = d["embedding"]
            embeddings.append([float(v) for v in _decode(emb)])
        cache_frames[key] = {
            "detections": cached_dets,
            "embeddings": embeddings,
            "capture_id": int(res.capture_id),
            "file": path.name,
        }

    # B1 计时从 captures 表读真实测量值
    metrics = []
    for row in db.list_captures(limit=1000):
        cid = int(row["id"])
        if cid not in {int(r["capture_id"]) for r in rows}:
            continue
        metrics.append(
            {
                "capture_id": cid,
                "detections_count": int(row.get("detections_count") or 0),
                "detect_ms": row.get("detect_ms"),
                "embed_ms": row.get("embed_ms"),
                "process_ms": row.get("process_ms"),
                "status": row.get("status"),
                "detect_error": row.get("detect_error"),
            }
        )
    metrics.sort(key=lambda m: m["capture_id"])
    baseline = detection_baseline(rows, metrics)
    payload = {
        "generated_at_utc": to_iso(utc_now()),
        "mode": "infer",
        "images_dir": str(args.images_dir),
        "frames": [p.name for p in frames],
        "B1_detection_baseline": baseline,
        "wall_s": [r["wall_s"] for r in rows],
    }
    write_json(args.out_dir / "results_infer.json", payload)
    write_json(
        args.out_dir / "model_cache.json",
        {
            "generated_at_utc": to_iso(utc_now()),
            "detector": cfg.detector.model,
            "embedder": cfg.embedder.model,
            "frames": cache_frames,
            "timings": {str(m["capture_id"]): m for m in metrics},
        },
    )
    write_json(args.out_dir / "detections_infer.json", rows)
    return payload


def _decode(blob):
    import numpy as np

    return np.frombuffer(blob, dtype=np.float32).copy()


def detection_baseline(rows: list[dict], metrics: list[dict]) -> dict:
    per_frame = []
    class_total: dict[str, int] = {}
    class_conf: dict[str, list[float]] = {}
    total = 0
    for row, met in zip(rows, metrics):
        counts: dict[str, int] = {}
        confs: list[float] = []
        for det in row["detections"]:
            cls = det["class"]
            counts[cls] = counts.get(cls, 0) + 1
            class_total[cls] = class_total.get(cls, 0) + 1
            class_conf.setdefault(cls, []).append(float(det["confidence"]))
            confs.append(float(det["confidence"]))
            total += 1
        per_frame.append(
            {
                "frame_index": row["frame_index"],
                "file": row["file"],
                "capture_id": row["capture_id"],
                "detections": len(row["detections"]),
                "class_counts": counts,
                "conf_min": round(min(confs), 4) if confs else None,
                "conf_max": round(max(confs), 4) if confs else None,
                "detect_ms": met.get("detect_ms"),
                "embed_ms": met.get("embed_ms"),
                "process_ms": met.get("process_ms"),
                "status": met.get("status"),
            }
        )
    all_conf = [c for v in class_conf.values() for c in v]
    return {
        "frames": len(rows),
        "total_detections": total,
        "class_totals": dict(sorted(class_total.items(), key=lambda kv: -kv[1])),
        "confidence": {
            "overall": {
                "min": round(min(all_conf), 4) if all_conf else None,
                "median": round(statistics.median(all_conf), 4) if all_conf else None,
                "max": round(max(all_conf), 4) if all_conf else None,
                "n": len(all_conf),
                "lt_040": sum(1 for c in all_conf if c < 0.40),
                "ge_060": sum(1 for c in all_conf if c >= 0.60),
            },
            "per_class": {
                k: {
                    "n": len(v),
                    "min": round(min(v), 4),
                    "median": round(statistics.median(v), 4),
                    "max": round(max(v), 4),
                }
                for k, v in sorted(class_conf.items())
            },
        },
        "timing_ms": {
            "detect_ms": min_median_max([m.get("detect_ms") for m in metrics]),
            "embed_ms": min_median_max([m.get("embed_ms") for m in metrics]),
            "process_ms": min_median_max([m.get("process_ms") for m in metrics]),
        },
        "per_frame": per_frame,
    }


# ---------------------------------------------------------------------------
# 协议运行（缓存回放，关联逻辑为生产代码）
# ---------------------------------------------------------------------------
def make_metas(cfg, frames: list[Path], round_idx: int, now: datetime) -> list:
    from findy.sources import CaptureMeta

    tz = ZoneInfo(cfg.app.tz)
    real_times = [parse_frame_time(p) for p in frames]
    span = real_times[-1] - real_times[0]
    if round_idx == 1:
        base = now - span - timedelta(minutes=8)
    else:
        base = now - timedelta(minutes=4)
    out = []
    for i, p in enumerate(frames):
        if round_idx == 1:
            captured = base + (real_times[i] - real_times[0])
        else:
            captured = base + timedelta(seconds=20 * i)
        out.append(
            CaptureMeta(
                source="esp32",
                source_ref="baseline:" + p.name,
                camera_name="ESP32-S3-EYE",
                time_synced=True,
                time_source="sntp",
                captured_at_utc=to_iso(captured),
                captured_at_local=captured.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S"),
                epoch_s=captured.timestamp(),
                device_seq=None,
            )
        )
    return out


def run_observations(pipe, frames: list[Path], metas, role: str, frame_offset: int = 0) -> list[dict]:
    rows = []
    for idx, (path, meta) in enumerate(zip(frames, metas)):
        res = pipe.observe(path.read_bytes(), meta)
        global_idx = frame_offset + idx
        log(f"  {role} frame{global_idx:02d} {path.name} ok={res.ok} dets={len(res.detections)}")
        rows.append(
            {
                "role": role,
                "frame_index": global_idx,
                "file": path.name,
                "capture_id": res.capture_id,
                "ok": res.ok,
                "error": res.error,
                "warnings": res.warnings,
                "detections": res.detections,
            }
        )
    return rows


def track_snapshot(db) -> list[dict]:
    out = []
    for t in db.list_tracks(status="active", limit=1000):
        out.append(
            {
                "id": int(t["id"]),
                "class_id": int(t["class_id"]),
                "class_zh": t.get("name_zh"),
                "label": t.get("label"),
                "prototype_b64": base64.b64encode(t["prototype"]).decode("ascii") if t.get("prototype") else None,
                "color_hist_b64": base64.b64encode(t["color_hist"]).decode("ascii") if t.get("color_hist") else None,
                "last_seen_utc": t.get("last_seen_utc"),
                "last_bbox_norm": t.get("last_bbox_norm"),
                "last_region_id": t.get("last_region_id"),
                "prototype_n": int(t.get("prototype_n") or 0),
                "first_seen_utc": t.get("first_seen_utc"),
            }
        )
    return out


def protocol_summary(round1_rows: list[dict], round2_rows: list[dict], gallery_tracks: list[dict]) -> dict:
    max_gid = max((t["id"] for t in gallery_tracks), default=0)
    counts = {k: 0 for k in STATUS_KEYS}
    for row in round2_rows:
        for d in row["detections"]:
            st = d.get("link_status") or "new"
            counts[st] = counts.get(st, 0) + 1
    new_track_frames: dict[int, set[int]] = {}
    for row in round2_rows:
        for d in row["detections"]:
            if d.get("track_id") is not None and int(d["track_id"]) > max_gid:
                new_track_frames.setdefault(int(d["track_id"]), set()).add(int(row["frame_index"]))
    pending_count = sum(
        1
        for row in round2_rows
        for d in row["detections"]
        if d.get("link_status") == "ambiguous" and d.get("track_id") is None
    )
    return {
        "round1_frames": [r["file"] for r in round1_rows],
        "round2_frames": [r["file"] for r in round2_rows],
        "gallery_track_count": len(gallery_tracks),
        "round2_counts": counts,
        "round2_total_detections": sum(counts.values()),
        "round2_new_track_count": len(new_track_frames),
        "round2_new_track_ids": sorted(new_track_frames),
        "round2_pending_count": pending_count,
        "round2_new_track_frames": {str(k): sorted(v) for k, v in sorted(new_track_frames.items())},
        "round2_details": [
            {
                "frame_index": r["frame_index"],
                "file": r["file"],
                "det_index": di,
                "track_id": d["track_id"],
                "class": d["class"],
                "conf": d["confidence"],
                "link_status": d["link_status"],
                "link_method": d["link_method"],
                "link_score": d["link_score"],
                "bbox_norm": d["bbox_norm"],
                "region": d["region"],
                "candidates": d.get("candidates"),
            }
            for r in round2_rows
            for di, d in enumerate(r["detections"])
        ],
    }


def run_protocol(args, name: str, all_frames: list[Path], split: int, cache: dict, gallery_cache: dict | None):
    """split=len(all_frames) 表示两轮都用全部帧（协议 A）；否则前半建库、后半重现（协议 B）。"""
    cfg = load_config_for_run(args.out_dir, db_name=f"protocol_{name}.sqlite")
    fresh_db(cfg)
    pipe, db, catalog, regions = build_pipeline(cfg, real_models=False)
    inject_cached(pipe, cache)
    now = utc_now()

    if split >= len(all_frames):
        r1_frames = all_frames
        r2_frames = all_frames
    else:
        r1_frames = all_frames[:split]
        r2_frames = all_frames[split:]
    r1_metas = make_metas(cfg, r1_frames, 1, now)
    r2_metas = make_metas(cfg, r2_frames, 2, now)

    log(f"=== protocol {name}: round1 {len(r1_frames)} 帧 -> round2 {len(r2_frames)} 帧 ===")
    r1_rows = run_observations(pipe, r1_frames, r1_metas, "gallery", 0)
    gallery = track_snapshot(db)
    r2_rows = run_observations(pipe, r2_frames, r2_metas, "query", 0 if split >= len(all_frames) else split)
    summary = protocol_summary(r1_rows, r2_rows, gallery)
    summary.update(
        {
            "name": name,
            "protocol_notes": (
                "round1=全部 12 帧，round2=同一批 12 帧（任务字面协议）"
                if split >= len(all_frames)
                else f"round1=frame 0-{split - 1}，round2=frame {split}-{len(all_frames) - 1}（真实重现协议）"
            ),
            "round1_meta_utc": [m.captured_at_utc for m in r1_metas],
            "round2_meta_utc": [m.captured_at_utc for m in r2_metas],
            "db_path": str(cfg.db_path),
        }
    )
    payload = {
        "generated_at_utc": to_iso(utc_now()),
        "mode": "rounds",
        "protocol": summary,
        "gallery_tracks": gallery,
        "occlusion": occlusion_analysis(
            r1_rows
            if split >= len(all_frames)
            else r1_rows + r2_rows,
            all_frames,
        ),
    }
    write_json(args.out_dir / f"results_protocol{name}.json", payload)
    write_json(
        args.out_dir / f"detections_protocol{name}.json",
        {
            "protocol": name,
            "round_split": split,
            "gallery": [
                {
                    "role": r["role"],
                    "frame_index": r["frame_index"],
                    "file": r["file"],
                    "capture_id": r["capture_id"],
                    "detections": r["detections"],
                }
                for r in r1_rows
            ],
            "query": [
                {
                    "role": r["role"],
                    "frame_index": r["frame_index"],
                    "file": r["file"],
                    "capture_id": r["capture_id"],
                    "detections": r["detections"],
                }
                for r in r2_rows
            ],
        },
    )
    return payload


def occlusion_analysis(round1_rows: list[dict], frames: list[Path]) -> dict:
    real_times = [parse_frame_time(p) for p in frames]
    presence: dict[str, dict[int, list[dict]]] = {}
    for row in round1_rows:
        for det in row["detections"]:
            presence.setdefault(det["class"], {}).setdefault(row["frame_index"], []).append(det)

    events: list[dict] = []
    for cls, by_frame in sorted(presence.items()):
        idxs = sorted(by_frame)
        for pos in range(1, len(idxs)):
            prev, fi = idxs[pos - 1], idxs[pos]
            gap = fi - prev - 1
            if gap <= 0:
                continue
            before = {
                int(d["track_id"])
                for f in idxs[:pos]
                for d in by_frame[f]
                if d.get("track_id") is not None
            }
            for det in by_frame[fi]:
                track_id = det.get("track_id")
                events.append(
                    {
                        "class": cls,
                        "from_frame": prev,
                        "to_frame": fi,
                        "absent_frames": gap,
                        "real_time_gap_minutes": round(
                            (real_times[fi] - real_times[prev]).total_seconds() / 60.0, 1
                        ),
                        "track_id": track_id,
                        "pending": track_id is None,
                        "track_existed_before_gap": (
                            int(track_id) in before if track_id is not None else False
                        ),
                        "link_status": det["link_status"],
                        "link_method": det["link_method"],
                        "link_score": det["link_score"],
                        "conf": det["confidence"],
                    }
                )
    created_new = [e for e in events if not e["track_existed_before_gap"]]
    return {
        "reappearance_events": len(events),
        "reappearance_new_track": len(created_new),
        "reappearance_matched_existing": len(events) - len(created_new),
        "events": events,
        "class_sequences": {
            cls: {
                "frames_present": sorted(by_frame),
                "gaps": [
                    {
                        "from_frame": sorted(by_frame)[i - 1],
                        "to_frame": sorted(by_frame)[i],
                        "absent_frames": sorted(by_frame)[i] - sorted(by_frame)[i - 1] - 1,
                        "gap_minutes": round(
                            (
                                real_times[sorted(by_frame)[i]]
                                - real_times[sorted(by_frame)[i - 1]]
                            ).total_seconds()
                            / 60.0,
                            1,
                        ),
                    }
                    for i in range(1, len(by_frame))
                    if sorted(by_frame)[i] - sorted(by_frame)[i - 1] > 1
                ],
            }
            for cls, by_frame in sorted(presence.items())
        },
    }


# ---------------------------------------------------------------------------
# B3 阈值敏感性（对每个协议：round1 gallery 快照 vs round2 观测）
# ---------------------------------------------------------------------------
def score_observation(proto, emb, gallery_hist, track, cur_hist, cur_region, cur_bbox, cfg):
    import numpy as np

    from findy.imaging import color_similarity
    from findy.matcher import bbox_iou, combined_score, recency_score, zone_prior
    from findy.util import parse_bbox

    emb_sim = float(np.clip(float(np.dot(proto, emb)), -1.0, 1.0))
    c_sim = color_similarity(gallery_hist, cur_hist)
    z = zone_prior(track.get("last_region_id"), cur_region)
    r = recency_score(track.get("last_seen_utc"), cfg.matching.recency_tau_hours)
    spatial = bbox_iou(
        parse_bbox(track["last_bbox_norm"]) if track.get("last_bbox_norm") else None,
        cur_bbox,
    )
    score = combined_score(
        emb_sim,
        c_sim,
        z,
        r,
        cfg.matching.weights.__dict__,
        spatial_iou=spatial,
        spatial_bonus=cfg.matching.spatial_bonus,
    )
    return score, {
        "embedding_sim": round(emb_sim, 4),
        "color_sim": round(c_sim, 4),
        "zone": z,
        "recency": round(r, 4),
        "spatial_iou": round(spatial, 4),
    }


def do_rescore(args, cache: dict) -> dict:
    import numpy as np

    from findy.util import parse_bbox

    cfg = load_config_for_run(args.out_dir)
    all_frames = [Path(args.images_dir) / name for name in args._frame_names]
    labels = read_json(args.labels or (args.out_dir / "labels.json"), {}) or {}
    label_map = _labels_map(labels)
    result = {"generated_at_utc": to_iso(utc_now()), "mode": "rescore", "protocols": {}}
    for name, split in (("A", len(all_frames)), ("B", args.split)):
        proto_payload = read_json(args.out_dir / f"results_protocol{name}.json")
        det_payload = read_json(args.out_dir / f"detections_protocol{name}.json")
        if not proto_payload or not det_payload:
            log(f"跳过协议 {name} 的阈值扫描（缺少协议结果）")
            continue
        # gallery track -> 真实实例集合（有标注时），用于区分"正确匹配"与"跨物品误匹配"
        owners: dict[int, set[str]] = {}
        for row in det_payload["gallery"]:
            for di, d in enumerate(row["detections"]):
                inst = label_map.get(f"f{row['frame_index']:02d}d{di:02d}")
                if inst and d.get("track_id") is not None:
                    owners.setdefault(int(d["track_id"]), set()).add(inst)
        gallery = []
        for t in proto_payload["gallery_tracks"]:
            row = dict(t)
            row["_proto"] = np.frombuffer(base64.b64decode(t["prototype_b64"]), dtype=np.float32)
            row["_hist"] = (
                np.frombuffer(base64.b64decode(t["color_hist_b64"]), dtype=np.float32)
                if t.get("color_hist_b64")
                else None
            )
            gallery.append(row)
        by_class: dict[int, list[dict]] = {}
        for t in gallery:
            by_class.setdefault(int(t["class_id"]), []).append(t)

        scored = []
        for row in det_payload["query"]:
            for di, d in enumerate(row["detections"]):
                frame_file = row["file"]
                # 依据缓存（或 DB）里该帧的观测打分：需要 cache 中的 embedding/颜色
                cache_item = _cache_lookup_by_file(cache, frame_file)
                if cache_item is None or di >= len(cache_item["detections"]):
                    continue
                obs = cache_item["detections"][di]
                emb = np.asarray(cache_item["embeddings"][di], dtype=np.float32)
                cur_bbox = parse_bbox(",".join(str(v) for v in obs["bbox_norm"]))
                cur_hist = (
                    np.asarray(obs["color_hist"], dtype=np.float32) if obs.get("color_hist") else None
                )
                best = {"score": 0.0, "track_id": None, "detail": None}
                for t in by_class.get(int(obs["class_id"]), []):
                    if t["_proto"].size != emb.size:
                        continue
                    score, detail = score_observation(
                        t["_proto"], emb, t["_hist"], t, cur_hist, obs.get("region_id"), cur_bbox, cfg
                    )
                    if score > best["score"]:
                        best = {"score": score, "track_id": t["id"], "detail": detail}
                scored.append(
                    {
                        "frame_index": row["frame_index"],
                        "det_index": di,
                        "class": d["class"],
                        "conf": d["confidence"],
                        "instance": label_map.get(f"f{row['frame_index']:02d}d{di:02d}"),
                        "pipeline_track_id": d["track_id"],
                        "pipeline_link_status": d["link_status"],
                        "pipeline_link_score": d["link_score"],
                        "best_gallery_track": best["track_id"],
                        "best_score": round(best["score"], 4),
                        "score_detail": best["detail"],
                        "bbox_norm": d["bbox_norm"],
                    }
                )

        grid = []
        best_scores = sorted(s["best_score"] for s in scored)
        labeled = [s for s in scored if s["instance"]]
        for acc in args.accept_values:
            for unc in args.uncertain_values:
                if unc >= acc:
                    continue
                matched = ambiguous = new = 0
                matched_sum = 0.0
                matched_correct = matched_wrong_instance = 0
                for s in scored:
                    if s["best_score"] >= acc:
                        matched += 1
                        matched_sum += s["best_score"]
                        if s["instance"]:
                            owner = owners.get(int(s["best_gallery_track"])) if s["best_gallery_track"] else None
                            if owner and s["instance"] in owner:
                                matched_correct += 1
                            else:
                                matched_wrong_instance += 1
                    elif s["best_score"] >= unc:
                        ambiguous += 1
                    else:
                        new += 1
                grid.append(
                    {
                        "accept": acc,
                        "uncertain": unc,
                        "matched": matched,
                        "ambiguous": ambiguous,
                        "new": new,
                        "duplicate_new_tracks": ambiguous + new,
                        "matched_rate": round(matched / max(1, len(scored)), 4),
                        "avg_matched_score": round(matched_sum / matched, 4) if matched else None,
                        "labeled_query_detections": len(labeled),
                        "matched_correct_instance": matched_correct,
                        "matched_wrong_instance": matched_wrong_instance,
                        "far_labeled": round(matched_wrong_instance / max(1, matched), 4) if matched else None,
                    }
                )
        result["protocols"][name] = {
            "protocol_notes": proto_payload["protocol"]["protocol_notes"],
            "n_query_detections": len(scored),
            "score_stats": {
                "min": round(best_scores[0], 4) if best_scores else None,
                "median": round(statistics.median(best_scores), 4) if best_scores else None,
                "max": round(best_scores[-1], 4) if best_scores else None,
            },
            "grid": grid,
            "details": scored,
        }
    write_json(args.out_dir / "threshold_grid.json", result)
    return result


def _cache_lookup_by_file(cache: dict, filename: str):
    for item in cache["frames"].values():
        if item.get("file") == filename:
            return item
    return None


# ---------------------------------------------------------------------------
# 实例级分析（人工标注）
# ---------------------------------------------------------------------------
def write_labels_skeleton(out_dir: Path, args) -> str:
    skeleton = {"instances": {}, "detections": {}}
    seen = set()
    for name in ("A", "B"):
        det_payload = read_json(out_dir / f"detections_protocol{name}.json")
        if not det_payload:
            continue
        for group in ("gallery", "query"):
            for row in det_payload[group]:
                for di, d in enumerate(row["detections"]):
                    key = f"f{row['frame_index']:02d}d{di:02d}"
                    if key in seen:
                        continue
                    seen.add(key)
                    skeleton["detections"][key] = {
                        "file": row["file"],
                        "class": d["class"],
                        "conf": d["confidence"],
                        "bbox_norm": d["bbox_norm"],
                        "instance": "",
                    }
    path = out_dir / "labels_skeleton.json"
    write_json(path, skeleton)
    return str(path)


def _labels_map(labels) -> dict[str, str]:
    out = {}
    for k, v in (labels.get("detections") or {}).items():
        inst = v.get("instance") if isinstance(v, dict) else v
        if inst:
            out[k] = inst
    return out


def analyze_protocol(payload: dict, det_payload: dict, label_map: dict[str, str]) -> dict:
    gallery = det_payload["gallery"]
    query = det_payload["query"]
    gallery_track_owner: dict[int, str] = {}
    gallery_instances: dict[str, dict] = {}
    gallery_tracks: set[int] = set()
    for row in gallery:
        for di, d in enumerate(row["detections"]):
            key = f"f{row['frame_index']:02d}d{di:02d}"
            inst = label_map.get(key)
            if d.get("track_id") is None:
                continue
            tid = int(d["track_id"])
            gallery_tracks.add(tid)
            if inst:
                gallery_track_owner.setdefault(tid, inst)
                rec = gallery_instances.setdefault(
                    inst,
                    {"instance": inst, "classes": set(), "tracks": set(), "detections": 0},
                )
                rec["classes"].add(d["class"])
                rec["tracks"].add(tid)
                rec["detections"] += 1

    max_gallery_tid = max(gallery_tracks, default=0)
    query_rows = []
    known = {"detections": 0, "matched": 0, "matched_correct": 0, "matched_wrong_instance": 0,
             "ambiguous": 0, "new": 0, "new_tracks_on_known": 0}
    unknown = {"detections": 0, "matched": 0, "ambiguous": 0, "new": 0, "tracks": set()}
    instance_query: dict[str, dict] = {}
    wrong_matches: list[dict] = []
    for row in query:
        for di, d in enumerate(row["detections"]):
            key = f"f{row['frame_index']:02d}d{di:02d}"
            inst = label_map.get(key)
            tid = d.get("track_id")
            tid = int(tid) if tid is not None else None
            st = d.get("link_status") or "new"
            rec = {
                "key": key,
                "frame_index": row["frame_index"],
                "det_index": di,
                "class": d["class"],
                "conf": d["confidence"],
                "track_id": tid,
                "pending": tid is None,
                "status": st,
                "score": d["link_score"],
                "instance": inst,
            }
            query_rows.append(rec)
            if inst and inst in gallery_instances:
                known["detections"] += 1
                known[st] = known.get(st, 0) + 1
                owner = gallery_track_owner.get(tid) if tid is not None else None
                if st == "matched":
                    if owner == inst:
                        known["matched_correct"] += 1
                    elif owner is not None:
                        known["matched_wrong_instance"] += 1
                        wrong_matches.append({**rec, "matched_to_instance": owner})
                if tid is not None and tid > max_gallery_tid:
                    known["new_tracks_on_known"] += 1
                rec2 = instance_query.setdefault(
                    inst,
                    {
                        "instance": inst,
                        "detections": 0,
                        "tracks": set(),
                        "pending": 0,
                        "status": {},
                    },
                )
                rec2["detections"] += 1
                if tid is not None:
                    rec2["tracks"].add(tid)
                else:
                    rec2["pending"] += 1
                rec2["status"][st] = rec2["status"].get(st, 0) + 1
            elif inst:
                unknown["detections"] += 1
                unknown[st] = unknown.get(st, 0) + 1
                if tid is not None:
                    unknown["tracks"].add(tid)
                else:
                    unknown["pending"] = unknown.get("pending", 0) + 1

    all_instance_query = {}
    for inst, rec in sorted(instance_query.items()):
        gallery_t = gallery_instances.get(inst, {}).get("tracks", set())
        all_tracks = set(gallery_t) | set(rec["tracks"])
        all_instance_query[inst] = {
            "instance": inst,
            "gallery_tracks": sorted(gallery_t),
            "query_tracks": sorted(rec["tracks"]),
            "query_new_tracks": sorted(t for t in rec["tracks"] if t not in gallery_t),
            "query_pending": rec.get("pending", 0),
            "all_tracks": sorted(all_tracks),
            "track_fragmentation": len(all_tracks),
            "query_detections": rec["detections"],
            "query_status": rec["status"],
        }
    return {
        "protocol": payload["protocol"]["name"] if "protocol" in payload else None,
        "protocol_notes": payload.get("protocol", {}).get("protocol_notes"),
        "labeled_detections": sum(1 for r in query_rows if r["instance"]),
        "gallery_instances": {
            inst: {
                "instance": inst,
                "classes": sorted(rec["classes"]),
                "class_flip": len(rec["classes"]) > 1,
                "gallery_tracks": sorted(rec["tracks"]),
                "gallery_detections": rec["detections"],
                "track_fragmentation": len(rec["tracks"]),
            }
            for inst, rec in sorted(gallery_instances.items())
        },
        "known_instance_query": known,
        "unknown_instance_query": {**unknown, "tracks": sorted(unknown["tracks"])},
        "known_instance_query_detail": all_instance_query,
        "false_matches": wrong_matches,
        "query_rows": query_rows,
    }


def do_analyze(args, cache: dict) -> dict:
    label_path = args.labels or (args.out_dir / "labels.json")
    labels = read_json(label_path)
    if not labels:
        path = write_labels_skeleton(args.out_dir, args)
        log(f"没有人工标注（{label_path}），已输出 skeleton: {path}")
        return {"status": "NOT_VERIFIED", "reason": "缺少人工标注 labels.json", "skeleton": path}
    label_map = _labels_map(labels)
    out = {"generated_at_utc": to_iso(utc_now()), "mode": "analyze", "labels_path": str(label_path), "protocols": {}}
    for name in ("A", "B"):
        payload = read_json(args.out_dir / f"results_protocol{name}.json")
        det_payload = read_json(args.out_dir / f"detections_protocol{name}.json")
        if not payload or not det_payload:
            continue
        out["protocols"][name] = analyze_protocol(payload, det_payload, label_map)
    write_json(args.out_dir / "instance_analysis.json", out)
    return out


# ---------------------------------------------------------------------------
def load_cache(args) -> dict:
    cache = read_json(args.out_dir / "model_cache.json")
    if not cache:
        raise SystemExit("缺少 model_cache.json，请先运行 --mode infer（或 all）")
    return cache


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Findy 视觉/物品身份关联基线测量（真实抓拍两轮 + 阈值敏感性 + 实例级重复 track）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--images-dir", type=Path, default=DEFAULT_IMAGES_DIR, help="真实抓拍目录（递归找 jpg）")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="结果目录（默认 .tmp/vision_baseline）")
    parser.add_argument(
        "--mode",
        choices=["infer", "rounds", "rescore", "analyze", "all"],
        default="all",
        help="infer=只跑模型写缓存; rounds=用缓存跑协议; rescore=阈值网格; analyze=标注统计; all=全部",
    )
    parser.add_argument("--limit", type=int, default=0, help="只取前 N 帧（0=全部），用于快速验证")
    parser.add_argument("--split", type=int, default=0, help="协议 B 的切分点（0=自动取一半）")
    parser.add_argument("--labels", type=Path, default=None, help="人工标注 labels.json 路径")
    parser.add_argument(
        "--accept-values",
        type=float,
        nargs="+",
        default=[0.70, 0.75, 0.80, 0.82, 0.85, 0.90],
        help="阈值网格 accept 档位",
    )
    parser.add_argument(
        "--uncertain-values",
        type=float,
        nargs="+",
        default=[0.55, 0.60, 0.65, 0.70, 0.75],
        help="阈值网格 uncertain 档位",
    )
    args = parser.parse_args(argv)
    args.out_dir = args.out_dir.resolve()
    args.images_dir = args.images_dir.resolve()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    frames = sorted(p for p in args.images_dir.rglob("*.jpg"))
    if args.limit:
        frames = frames[: args.limit]
    if not frames:
        raise SystemExit(f"没有找到 jpg: {args.images_dir}")
    args._frame_names = [p.name for p in frames]
    args.split = args.split or max(1, len(frames) // 2)
    log(f"输入 {len(frames)} 帧：{args.images_dir}（协议 B 切分点={args.split}）")

    summary: dict = {"generated_at_utc": to_iso(utc_now()), "mode": args.mode, "frames": args._frame_names}

    need_cache = args.mode in {"rounds", "rescore", "all"}
    cache = read_json(args.out_dir / "model_cache.json") if (args.out_dir / "model_cache.json").exists() else None

    if args.mode in {"infer", "all"}:
        cfg = load_config_for_run(args.out_dir)
        infer = do_infer(args, cfg, frames)
        cache = load_cache(args)
        summary["infer"] = {
            "total_detections": infer["B1_detection_baseline"]["total_detections"],
            "timing_ms": infer["B1_detection_baseline"]["timing_ms"],
        }
    if args.mode in {"rounds", "all"}:
        if cache is None:
            raise SystemExit("缺少 model_cache.json，请先运行 --mode infer")
        rounds = {}
        for name, split in (("A", len(frames)), ("B", args.split)):
            rounds[name] = run_protocol(args, name, frames, split, cache, None)
        summary["rounds"] = {
            name: {
                "protocol_notes": payload["protocol"]["protocol_notes"],
                "round1_frames": len(payload["protocol"]["round1_frames"]),
                "round2_frames": len(payload["protocol"]["round2_frames"]),
                "gallery_track_count": payload["protocol"]["gallery_track_count"],
                "round2_counts": payload["protocol"]["round2_counts"],
                "round2_new_track_count": payload["protocol"]["round2_new_track_count"],
                "round2_new_track_ids": payload["protocol"]["round2_new_track_ids"],
                "occlusion": {
                    k: payload["occlusion"][k]
                    for k in ("reappearance_events", "reappearance_new_track", "reappearance_matched_existing")
                },
            }
            for name, payload in rounds.items()
        }
    if args.mode in {"rescore", "all"}:
        if cache is None:
            raise SystemExit("缺少 model_cache.json，请先运行 --mode infer")
        grid = do_rescore(args, cache)
        summary["rescore"] = {
            name: {
                "n_query_detections": p["n_query_detections"],
                "score_stats": p["score_stats"],
                "default_threshold_row": next(
                    (g for g in p["grid"] if g["accept"] == 0.82 and g["uncertain"] == 0.70), None
                ),
            }
            for name, p in grid["protocols"].items()
        }
    if args.mode in {"analyze", "all"}:
        if cache is None:
            raise SystemExit("缺少 model_cache.json，请先运行 --mode infer")
        analysis = do_analyze(args, cache)
        if isinstance(analysis, dict) and analysis.get("status") == "NOT_VERIFIED":
            summary["analyze"] = analysis
        else:
            summary["analyze"] = {
                name: {
                    "known_instance_query": p["known_instance_query"],
                    "unknown_instance_query": {
                        k: v for k, v in p["unknown_instance_query"].items() if k != "tracks"
                    },
                    "gallery_instances": len(p["gallery_instances"]),
                    "doc": "见 instance_analysis.json",
                }
                for name, p in analysis.get("protocols", {}).items()
            }

    write_json(args.out_dir / "baseline_summary.json", summary)
    log("基线完成: " + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
