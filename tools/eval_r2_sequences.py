"""R2 序列回放评测（离线）：把工作台采到的帧序列喂给变化检测引擎，按场景算指标。

用法
----
    python tools/eval_r2_sequences.py                       # 默认读 tests/fixtures/ground_truth
    python tools/eval_r2_sequences.py --out reports/r2_eval.json --md reports/r2_eval.md
    python tools/eval_r2_sequences.py --fps 5 --only s1,s9   # 只跑部分场景

评估口径（诚实版）
------------------
工作台采集时**只有 s1 打了一个事件时间点**，其余场景没有逐事件时间戳。
因此本工具输出两类指标，并明确区分强度：

1. **场景级（segment-level，强证据）**
   - 正例场景 = S1–S8：片段内是否至少检出 1 个事件 → ``scene_recall``
   - 反例场景 = S9（无关运动）/ S10（光照变化）：片段内是否**误**检出事件 → ``false_positive_scenes``
   这是本批素材能给出的最可靠结论。

2. **事件级（event-level，弱证据，仅当 GT 有时间戳）**
   - 对每个有 GT 时间的场景，用 ``t_match`` 窗口匹配最近的检出事件 → 时延
   - 本批只有 S1 有时间戳（208.25s），因此时延只对 S1 有意义。

不做的事：不把"场景级命中"包装成"事件级准确率"；不省略失败样本。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from findy.edge.change_detection import ChangeDetectionConfig, ChangePipeline  # noqa: E402

POSITIVE_SCENES = {"s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8"}
NEGATIVE_SCENES = {"s9", "s10"}
SCENE_NAMES = {
    "s1": "物品移动", "s2": "物品拿起", "s3": "物品进入", "s4": "物品离开",
    "s5": "物品遮挡", "s6": "物品重新出现", "s7": "密集抽离", "s8": "相似互换",
    "s9": "无关运动（反例）", "s10": "光照变化（反例）",
}


def load_gt_sessions(gt_root: Path) -> list[dict]:
    out = []
    for path in sorted((gt_root / "annotations").glob("*.json")):
        if path.name.endswith(".events.json"):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8").lstrip("\ufeff"))
        except Exception:
            continue
        if "shot_id" in payload or "session_id" not in payload:
            continue
        out.append(payload)
    return out


def gt_events_by_scene(sessions: list[dict]) -> dict[str, list[dict]]:
    """按 <session_id>_<shot_id> 建索引，避免两个 session 的同名场景串味。"""
    out: dict[str, list[dict]] = {}
    for session in sessions:
        sid = str(session.get("session_id") or "").strip()
        for event in session.get("events") or []:
            scene = str(event.get("shot_id") or "").strip()
            if not scene:
                continue
            if scene.startswith(sid + "_"):
                key = scene
            else:
                key = f"{sid}_{scene}" if sid else scene
            out.setdefault(key, []).append(event)
    return out


def clip_frames(clip_dir: Path) -> list[Path]:
    files = sorted(clip_dir.glob("frame_*.jpg"))
    return files


def evaluate_clip(clip_dir: Path, *, fps: float, cfg: ChangeDetectionConfig,
                  max_frames: int | None = None) -> dict:
    frames = clip_frames(clip_dir)
    if max_frames:
        frames = frames[:max_frames]
    if not frames:
        return {"clip": clip_dir.name, "frames": 0, "error": "没有帧"}

    pipeline = ChangePipeline(cfg)
    events: list[dict] = []
    change_frames = 0
    decode_fail = 0
    analyze_ms: list[float] = []
    started = time.perf_counter()

    for index, path in enumerate(frames):
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            decode_fail += 1
            continue
        ts = index / float(fps)
        t0 = time.perf_counter()
        assessment, event = pipeline.process(image, ts=ts)
        analyze_ms.append((time.perf_counter() - t0) * 1000)
        if assessment.has_change:
            change_frames += 1
        if event is not None:
            events.append(
                {
                    "t": round(event.confirmed_at, 2),
                    "started_t": round(event.started_at, 2),
                    "type": event.event_type,
                    "confidence": round(event.confidence, 3),
                    "trigger": event.trigger_reason,
                    "regions": [r.to_dict() for r in event.regions][:3],
                }
            )

    elapsed = time.perf_counter() - started
    return {
        "clip": clip_dir.name,
        "frames": len(frames),
        "decode_fail": decode_fail,
        "duration_s": round(len(frames) / float(fps), 2),
        "events": events,
        "n_events": len(events),
        "change_frames": change_frames,
        "change_ratio": round(change_frames / max(1, len(frames)), 4),
        "analyze_ms_median": round(statistics.median(analyze_ms), 2) if analyze_ms else None,
        "wall_s": round(elapsed, 1),
        "fps_processed": round(len(frames) / elapsed, 1) if elapsed else None,
    }


def scene_id_from_dir(name: str, sessions: list[dict] | None = None) -> str:
    """目录名 → 场景 id。优先剥掉 session 前缀，支持 s1_trim190_240 这类派生片段。"""
    for session in sessions or []:
        prefix = f"{session.get('session_id', '')}_"
        if prefix and name.startswith(prefix):
            return name[len(prefix):]
    return name.rsplit("_", 1)[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="R2 序列回放评测")
    parser.add_argument("--gt-root", default=str(REPO_ROOT / "tests" / "fixtures" / "ground_truth"))
    parser.add_argument("--fps", type=float, default=5.0, help="采集帧率（工作台默认 5）")
    parser.add_argument("--out", default=str(REPO_ROOT / "reports" / "r2_eval.json"))
    parser.add_argument("--md", default=str(REPO_ROOT / "reports" / "r2_eval.md"))
    parser.add_argument("--only", default="", help="逗号分隔的场景 id，如 s1,s9")
    parser.add_argument("--session", default="", help="只评某个 session（目录名前缀）")
    parser.add_argument("--exclude", default="", help="逗号分隔的完整目录名，排除（如被两次录像拼接的片段）")
    parser.add_argument("--max-frames", type=int, default=0, help="每段最多跑多少帧（0=全部）")
    parser.add_argument("--t-match", type=float, default=5.0, help="事件级匹配时间窗（秒）")
    parser.add_argument("--prune-first", type=int, default=0, help="跳过每段开头 N 帧（等曝光/人离开画面）")
    parser.add_argument("--no-rois", action="store_true", help="忽略 annotations/*.rois.json 里的排除区")
    parser.add_argument("--settle", type=float, default=0.0, help="覆盖 settle_s（秒）")
    parser.add_argument("--quiet-mean", type=float, default=0.0, help="覆盖静帧平均差阈值")
    parser.add_argument("--quiet-ratio", type=float, default=-1.0, help="覆盖静帧变化像素比阈值")
    args = parser.parse_args(argv)

    gt_root = Path(args.gt_root)
    sessions = load_gt_sessions(gt_root)
    gt_by_scene = gt_events_by_scene(sessions)

    cfg = ChangeDetectionConfig()
    # 交互设备排除区（鼠标/键盘）：工作台画框后写入 annotations/<session>.rois.json
    # 交互设备排除区（鼠标/键盘）：工作台画框后写入 annotations/<session>.rois.json
    # 必须按 session 分开：把 A 机位的排除区套到 B 机位的片段上会误杀真实变化
    rois_by_session: dict[str, tuple] = {}
    if not args.no_rois:
        for session in sessions:
            sid = str(session.get("session_id") or "")
            if not sid:
                continue
            for path in (gt_root / "annotations").glob(f"{sid}.rois.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8").lstrip("\ufeff"))
                    rois = data.get("rois") or []
                    if rois:
                        rois_by_session[sid] = tuple(tuple(r) for r in rois)
                except Exception:
                    pass
    if rois_by_session:
        print("[rois] " + ", ".join(f"{k}:{len(v)}" for k, v in rois_by_session.items()))
    if args.settle:
        cfg.settle_s = float(args.settle)
    if args.quiet_mean:
        cfg.quiet_mean_abs_diff = float(args.quiet_mean)
    if args.quiet_ratio >= 0:
        cfg.quiet_changed_ratio = float(args.quiet_ratio)

    clips = sorted(p for p in (gt_root / "videos").iterdir() if p.is_dir())
    if args.session:
        prefix = args.session.strip()
        clips = [c for c in clips if c.name.startswith(prefix + "_")]
    if args.exclude:
        bad = {x.strip() for x in args.exclude.split(",") if x.strip()}
        clips = [c for c in clips if c.name not in bad]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        clips = [c for c in clips if scene_id_from_dir(c.name, sessions) in wanted]

    results = []
    for clip in clips:
        scene = scene_id_from_dir(clip.name, sessions)
        print(f"[run] {clip.name} ...", flush=True)
        clip_cfg = ChangeDetectionConfig()
        for key, val in cfg.__dict__.items():
            if val != getattr(ChangeDetectionConfig(), key, None):
                setattr(clip_cfg, key, val)
        for sid, rois in rois_by_session.items():
            if clip.name.startswith(sid + "_"):
                clip_cfg.exclude_regions = rois
                break
        res = evaluate_clip(clip, fps=args.fps, cfg=clip_cfg,
                            max_frames=args.max_frames or None)
        base_scene = scene.split("_take")[0]        # s5_take2 -> s5
        res["scene"] = scene
        res["scene_name"] = SCENE_NAMES.get(base_scene, scene)
        res["expected"] = "positive" if base_scene in POSITIVE_SCENES else (
            "negative" if base_scene in NEGATIVE_SCENES else "unknown")
        res["gt_events"] = gt_by_scene.get(clip.name, []) or gt_by_scene.get(scene, [])
        results.append(res)
        print(f"      frames={res['frames']} events={res['n_events']} "
              f"change_ratio={res['change_ratio']} wall={res['wall_s']}s", flush=True)

    # ---------------- 指标 ----------------
    positives = [r for r in results if r["expected"] == "positive"]
    negatives = [r for r in results if r["expected"] == "negative"]
    hit = [r for r in positives if r["n_events"] > 0]
    miss = [r for r in positives if r["n_events"] == 0]
    fp = [r for r in negatives if r["n_events"] > 0]

    scene_recall = (len(hit) / len(positives)) if positives else None
    false_positive_scenes = len(fp)

    # 事件级（只有带 GT 时间的场景）
    latencies = []
    matched_detail = []
    for r in results:
        gts = r.get("gt_events") or []
        if not gts or not r["events"]:
            continue
        for g in gts:
            gt_t = float(g.get("t", 0.0))
            best = min(r["events"], key=lambda e: abs(e["t"] - gt_t))
            dt = best["t"] - gt_t
            if abs(dt) <= args.t_match:
                latencies.append(dt)
                matched_detail.append({
                    "scene": r["scene"], "gt_t": gt_t, "det_t": best["t"],
                    "latency_s": round(dt, 2), "type": best["type"],
                })

    total_frames = sum(r["frames"] for r in results)
    total_events = sum(r["n_events"] for r in results)
    summary = {
        "gt_root": str(gt_root),
        "fps": args.fps,
        "evaluated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "clips": len(results),
        "frames": total_frames,
        "events_detected": total_events,
        # 被用户标记为"误打/作废"的 GT 事件数（不计入任何指标，仅作记录）
        "invalid_events_ignored": sum(
            1 for s in sessions for e in (s.get("events") or []) if e.get("valid") is False
        ),
        "scene_level": {
            "positives": len(positives),
            "hit": len(hit),
            "miss": len(miss),
            "scene_recall": None if scene_recall is None else round(scene_recall, 4),
            "negatives": len(negatives),
            "false_positive_scenes": false_positive_scenes,
        },
        "event_level": {
            "gt_events_with_time": sum(len(r.get("gt_events") or []) for r in results),
            "matched": len(latencies),
            "latency_median_s": round(statistics.median(latencies), 2) if latencies else None,
            "latency_max_s": round(max(latencies), 2) if latencies else None,
            "detail": matched_detail,
        },
        "missed_scenes": [{"scene": r["scene"], "name": r["scene_name"]} for r in miss],
        "false_positive_detail": [
            {"scene": r["scene"], "name": r["scene_name"], "events": r["events"]} for r in fp
        ],
        "per_clip": [{k: v for k, v in r.items() if k != "gt_events"} for r in results],
        "caveats": [
            "仅 S1 有 GT 事件时间戳；其余场景只有场景级标签，故时延指标仅对 S1 有意义",
            "帧序列时间戳由帧序号/帧率推算，未做相机时钟对齐",
            "本报告是离线回放结果，不等于树莓派实时性能",
        ],
    }

    out_path = Path(args.out); out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    md = render_markdown(summary)
    md_path = Path(args.md); md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(md, encoding="utf-8")

    print(json.dumps({k: summary[k] for k in ("clips", "frames", "events_detected",
                                              "scene_level", "event_level")},
                     ensure_ascii=False, indent=2))
    print(f"\n报告：{out_path}\n     {md_path}")
    return 0


def render_markdown(s: dict) -> str:
    sl = s["scene_level"]; el = s["event_level"]
    lines = [
        "# R2 离线回放评测报告",
        "",
        f"- 数据集：`{s['gt_root']}`",
        f"- 帧率假设：{s['fps']} fps · 片段数：{s['clips']} · 总帧数：{s['frames']}",
        f"- 生成时间：{s['evaluated_at']}",
        "",
        "## 场景级（强证据）",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 正例场景数（S1–S8） | {sl['positives']} |",
        f"| 命中 | {sl['hit']} |",
        f"| 漏检 | {sl['miss']} |",
        f"| **场景召回** | **{sl['scene_recall']}** |",
        f"| 反例场景数（S9/S10） | {sl['negatives']} |",
        f"| **误报场景数** | **{sl['false_positive_scenes']}** |",
        "",
        "## 事件级（弱证据：仅 S1 有 GT 时间）",
        "",
        f"- 带时间戳的 GT 事件：{el['gt_events_with_time']}，匹配：{el['matched']}",
        f"- 时延中位：{el['latency_median_s']} s，最大：{el['latency_max_s']} s",
        "",
        "## 逐片段",
        "",
        "| 场景 | 名称 | 期望 | 帧数 | 检出事件 | 变化帧占比 | 处理耗时(s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in s["per_clip"]:
        lines.append(
            f"| {r['scene']} | {r['scene_name']} | {r['expected']} | {r['frames']} | "
            f"{r['n_events']} | {r['change_ratio']} | {r['wall_s']} |"
        )
    if s["missed_scenes"]:
        lines += ["", "## 漏检场景", ""]
        lines += [f"- {m['scene']}（{m['name']}）" for m in s["missed_scenes"]]
    if s["false_positive_detail"]:
        lines += ["", "## 反例误报明细", ""]
        for fp in s["false_positive_detail"]:
            lines.append(f"- {fp['scene']}（{fp['name']}）：{len(fp['events'])} 个事件")
            for e in fp["events"][:3]:
                lines.append(f"  - t={e['t']}s type={e['type']} trigger={e['trigger']} conf={e['confidence']}")
    lines += ["", "## 口径与局限", ""]
    lines += [f"- {c}" for c in s["caveats"]]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
