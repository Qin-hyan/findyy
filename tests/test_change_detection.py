"""变化检测引擎单元测试。

**全部使用合成帧**（纯 numpy 绘制），只验证算法结构与门控逻辑是否正确，
不代表任何真实桌面准确率。真实标定需要 GT 数据集（当前 BLOCKED）。
"""
from __future__ import annotations

import numpy as np
import pytest

from findy.edge.change_detection import (
    ChangeDetectionConfig,
    ChangeDetector,
    EventStateMachine,
)

cv2 = pytest.importorskip("cv2")


def make_frame(h=270, w=480, base=120, seed=0):
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), base, dtype=np.int16)
    img += rng.integers(-2, 3, size=img.shape, dtype=np.int16)
    return np.clip(img, 0, 255).astype(np.uint8)


def with_rect(frame, x, y, w, h, value=250):
    out = frame.copy()
    out[y:y + h, x:x + w] = value
    return out


def cfg_for_test(**over):
    cfg = ChangeDetectionConfig()
    cfg.analysis_width = 320
    cfg.analysis_height = 180
    cfg.tile_cols = 16
    cfg.tile_rows = 9
    cfg.persist_hits = 2
    cfg.persist_span_s = 0.0      # 测试里不等待
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


def test_first_frame_initializes_reference():
    det = ChangeDetector(cfg_for_test())
    a = det.analyze(make_frame(), ts=100.0)
    assert a.has_change is False
    assert a.trigger_reason == "reference_init"
    assert det.ref.reference is not None


def test_identical_frames_are_silent():
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    f = make_frame()
    det.analyze(f, ts=0.0)
    for i in range(1, 4):
        a = det.analyze(f, ts=float(i))
        assert a.has_change is False, a.to_dict()


def test_small_bright_rect_is_detected():
    """小区域保护：整图 SSIM 很高时，局部变化仍要进入候选。"""
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    base = make_frame()
    for i in range(5):           # 建立稳定统计
        det.analyze(base, ts=float(i))
    changed = with_rect(base, 40, 60, 14, 14)   # 约 0.34% 面积
    a = det.analyze(changed, ts=10.0)
    assert a.has_change is True, a.to_dict()
    assert a.regions, "应至少产出一个区域"
    assert a.trigger_reason in {"tile_z", "ssim_local"}


def test_small_dark_rect_is_detected():
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    base = make_frame()
    for i in range(5):
        det.analyze(base, ts=float(i))
    changed = with_rect(base, 200, 90, 12, 12, value=10)
    a = det.analyze(changed, ts=10.0)
    assert a.has_change is True


def test_global_brightness_is_illumination_not_change():
    """开灯：整体变亮，应判为光照，不产生事件。"""
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    base = make_frame(base=90)
    for i in range(5):
        det.analyze(base, ts=float(i))
    brighter = np.clip(base.astype(np.int16) + 45, 0, 255).astype(np.uint8)
    a = det.analyze(brighter, ts=10.0)
    assert a.illumination_explained is True, a.to_dict()
    assert a.has_change is False


def test_camera_shift_marks_camera_moved_or_compensates():
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    base = make_frame()
    for i in range(5):
        det.analyze(base, ts=float(i))
    shifted = np.roll(base, 20, axis=1)     # 大幅平移
    a = det.analyze(shifted, ts=10.0)
    # 大幅位移应被识别为相机移动，而不是物品变化
    assert a.camera_moved is True or a.has_change is False, a.to_dict()


def test_tiny_noise_does_not_trigger():
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    base = make_frame()
    for i in range(8):
        det.analyze(base, ts=float(i))
    noisy = np.clip(base.astype(np.int16) + np.random.default_rng(7).integers(-1, 2, base.shape), 0, 255).astype(np.uint8)
    a = det.analyze(noisy, ts=10.0)
    assert a.has_change is False


def test_dark_frame_is_skipped_as_too_dark():
    """Pi 实测：夜间全黑画面会在平坦区域产生极大 z 分数 → 必须早退。"""
    cfg = cfg_for_test()
    det = ChangeDetector(cfg)
    normal = make_frame(base=120)
    det.analyze(normal, ts=0.0)
    dark = make_frame(base=2, seed=3)     # 几乎全黑
    a = det.analyze(dark, ts=1.0)
    assert a.has_change is False
    assert a.trigger_reason == "too_dark"


def test_tile_abs_floor_suppresses_flat_region_noise():
    """平坦区域 1–2 个灰度抖动不应被放大成 z 分数。"""
    from findy.edge.change_detection import TileStats, tile_means

    cfg = cfg_for_test(tile_abs_floor=3.0)
    stats = TileStats(cfg.tile_rows, cfg.tile_cols, history=10)
    base = make_frame(base=100)
    means = tile_means(cv2.cvtColor(base, cv2.COLOR_BGR2GRAY), cfg.tile_rows, cfg.tile_cols)
    for _ in range(10):
        stats.update(means)
    jitter = means + 1.0        # 只差 1 个灰度，低于 abs_floor
    z = stats.zscores(jitter, abs_floor=cfg.tile_abs_floor)
    assert float(z.max()) == 0.0

    bigger = means + 6.0        # 超过 abs_floor
    z2 = stats.zscores(bigger, abs_floor=cfg.tile_abs_floor)
    assert float(z2.max()) > 0.0


def test_config_roundtrip_and_defaults():
    cfg = ChangeDetectionConfig()
    d = cfg.to_dict()
    assert d["persist_hits"] >= 2
    assert 0 < d["ssim_silence"] <= 1
    assert d["min_area_ratio"] > 0


# ---------------------------------------------------------------------------
# 事件状态机
# ---------------------------------------------------------------------------
from findy.edge.change_detection import ChangeAssessment, ChangeRegion  # noqa: E402


def mk_assessment(ts, regions=None, score=0.8, change=True):
    regions = regions or [ChangeRegion(0.1, 0.1, 0.1, 0.1, 0.004, z=10.0)]
    return ChangeAssessment(
        has_change=change, score=score, regions=regions if change else [],
        ssim_global=0.9 if change else 0.99, trigger_reason="tile_z" if change else "",
        ts=ts,
    )


def test_state_machine_requires_persistence():
    sm = EventStateMachine(cfg_for_test(persist_hits=3, persist_span_s=0.0))
    assert sm.update(mk_assessment(1.0)) is None      # 1 次
    assert sm.update(mk_assessment(1.5)) is None      # 2 次
    ev = sm.update(mk_assessment(2.0))                # 3 次 → 确认
    assert ev is not None
    assert ev.event_type
    assert ev.dedupe_key


def test_state_machine_dedupes_within_cooldown():
    cfg = cfg_for_test(persist_hits=2, persist_span_s=0.0, cooldown_s=30.0)
    sm = EventStateMachine(cfg)
    sm.update(mk_assessment(1.0)); ev1 = sm.update(mk_assessment(1.2))
    assert ev1 is not None
    # 冷却期内同一位置再来一次（弱变化）→ 不重复出事件
    sm.update(mk_assessment(2.0, score=0.4)); ev2 = sm.update(mk_assessment(2.2, score=0.4))
    assert ev2 is None


def test_state_machine_resets_on_silence():
    sm = EventStateMachine(cfg_for_test())
    sm.update(mk_assessment(1.0))
    assert sm.state == "SUSPECT"
    sm.update(mk_assessment(1.5, change=False))
    assert sm.state == "STABLE"


def test_regions_cluster_merge_close_boxes():
    sm = EventStateMachine(cfg_for_test())
    a = ChangeRegion(0.10, 0.10, 0.05, 0.05, 0.002, z=8)
    b = ChangeRegion(0.58, 0.10, 0.05, 0.05, 0.002, z=8)
    merged = sm._cluster([a, b])
    assert len(merged) == 2   # 距离远，不合并
    c = ChangeRegion(0.115, 0.105, 0.05, 0.05, 0.002, z=8)
    merged2 = sm._cluster([a, c])
    assert len(merged2) == 1  # 重叠，合并
# ---------------------------------------------------------------------------
# 集成：ChangePipeline（settle-compare：稳定后再比对）
# ---------------------------------------------------------------------------
from findy.edge.change_detection import ChangePipeline  # noqa: E402


def run_sequence(pipe, frames, fps=5.0, start_ts=0.0):
    """按 fps 喂帧，返回 (最后一帧 assessment, 事件列表)。"""
    events = []
    a = None
    for i, f in enumerate(frames):
        a, ev = pipe.process(f, ts=start_ts + i / fps)
        if ev is not None:
            events.append(ev)
    return a, events


def test_pipeline_transient_motion_is_discarded():
    """手经过：出现变化后画面恢复原样 → 不应产生事件。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    pipe = ChangePipeline(cfg)
    base = make_frame()
    # 真实的手是"移动"的：每帧位置不同，不能用一个静止矩形代替
    hand = [with_rect(base, 40 + i * 18, 70, 60, 40) for i in range(5)]
    frames = [base] * 5 + hand + [base] * 12
    _, events = run_sequence(pipe, frames)
    assert events == [], f"瞬态不应出事件，实际 {len(events)}"
    assert pipe.stats["transient_discarded"] >= 1


def test_pipeline_persistent_change_emits_one_event():
    """物品被挪走：稳定后仍然不同 → 出且仅出一个事件。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    pipe = ChangePipeline(cfg)
    base = make_frame()
    changed = with_rect(base, 60, 70, 60, 40)
    frames = ([base] * 5 + [changed] * 4 + [changed] * 12)
    _, events = run_sequence(pipe, frames)
    assert len(events) == 1, f"应只出 1 个事件，实际 {len(events)}"
    ev = events[0]
    assert ev.regions and ev.dedupe_key
    assert pipe.detector.ref.updated_reason == "event"


def test_pipeline_no_event_when_scene_never_settles():
    """持续运动（一直有人在动）：不应每帧出事件。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    pipe = ChangePipeline(cfg)
    base = make_frame()
    frames = [base] * 3
    for i in range(30):
        frames.append(with_rect(base, 40 + (i * 4) % 200, 60, 40, 40))
    _, events = run_sequence(pipe, frames)
    assert len(events) <= 1, f"持续运动最多 1 个事件，实际 {len(events)}"


def test_pipeline_snapshot_fields():
    pipe = ChangePipeline(cfg_for_test())
    pipe.process(make_frame(), ts=0.0)
    snap = pipe.snapshot()
    for key in ("frames", "change_frames", "events", "rebaselines",
                "pending_started", "transient_discarded", "change_ratio", "state"):
        assert key in snap
    assert 0.0 <= snap["change_ratio"] <= 1.0
# ---------------------------------------------------------------------------
# 交互设备排除区（鼠标/键盘）
# ---------------------------------------------------------------------------
def test_exclude_region_suppresses_change_inside_it():
    """把变化区域排除后，不应再被判为变化。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    # 变化发生在 (40,60) 14x14，归一化约 (0.125,0.33,0.044,0.078)
    # 变化框在分析图(320x180)里约 x 0.083–0.113, y 0.222–0.272，需完整覆盖
    cfg.exclude_regions = ((0.07, 0.19, 0.08, 0.12),)
    pipe = ChangePipeline(cfg)
    base = make_frame()
    changed = with_rect(base, 40, 60, 14, 14)
    frames = [base] * 5 + [changed] * 4 + [changed] * 12
    _, events = run_sequence(pipe, frames)
    assert events == [], "排除区内变化不应出事件"


def test_exclude_region_does_not_hide_change_outside():
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    cfg.exclude_regions = ((0.75, 0.75, 0.20, 0.20),)   # 右下角
    pipe = ChangePipeline(cfg)
    base = make_frame()
    changed = with_rect(base, 40, 60, 14, 14)           # 左上，未被排除
    frames = [base] * 5 + [changed] * 4 + [changed] * 12
    _, events = run_sequence(pipe, frames)
    assert len(events) == 1, "排除区外的真实变化仍应检出"


def test_mask_exclusions_zeroes_only_rect():
    det = ChangeDetector(cfg_for_test())
    det.cfg.exclude_regions = ((0.5, 0.5, 0.25, 0.25),)
    diff = np.full((100, 100), 50, dtype=np.uint8)
    out = det._mask_exclusions(diff)
    assert out[55:70, 55:70].max() == 0      # 区域内清零
    assert out[0:10, 0:10].max() == 50       # 区域外保留

# ---------------------------------------------------------------------------
# 细长结构（线缆）降权
# ---------------------------------------------------------------------------
def test_thin_strip_only_is_ignored():
    """只有一条细长区域（线缆抖动）时不应出事件。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    det = ChangeDetector(cfg)
    base = make_frame()
    # 与实测线缆同量级：4x14 像素 → 下采样后归一化 0.0083 x 0.0517
    # （长宽比 6.2、面积 0.043%，与 s9 实测的 7.1 / 0.049% 一致）
    thin = with_rect(base, 200, 80, 4, 14)
    v = det.compare_frames(base, thin, ts=10.0)
    assert v.has_change is False, v.to_dict()
    assert v.trigger_reason == "thin_structure_ignored"


def test_thick_region_still_detected_alongside_thin():
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    det = ChangeDetector(cfg)
    base = make_frame()
    img = with_rect(base, 200, 80, 4, 14)       # 细长条（同上量级）
    img = with_rect(img, 60, 60, 60, 50)        # 正常块
    v = det.compare_frames(base, img, ts=10.0)
    assert v.has_change is True
    assert v.regions, "应保留非细长区域"

# ---------------------------------------------------------------------------
# 瞬态主导抑制（手经过）
# ---------------------------------------------------------------------------
def test_hand_pass_with_small_residue_is_suppressed():
    """手大幅移动、稳定后只留小残留 → 判为手经过，不出事件。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    pipe = ChangePipeline(cfg)
    base = make_frame()
    # 手：大面积快速移动（占画面约 25%）
    hand = [with_rect(base, 20 + i * 20, 40, 120, 90) for i in range(6)]
    # 稳定后只留一小块残留（占比远小于运动面积）
    # 残留要大于 min_area_px 才会形成区域，但仍远小于运动面积（约 0.15%）
    residue = with_rect(base, 30, 50, 20, 20)
    frames = [base] * 4 + hand + [residue] * 14
    _, events = run_sequence(pipe, frames)
    assert events == [], f"手经过不应出事件，实际 {len(events)}"
    assert pipe.stats.get("transient_dominant_discarded", 0) >= 1


def test_real_change_kept_when_motion_and_residue_similar():
    """真实变化：运动面积与残留面积同量级 → 保留事件。"""
    cfg = cfg_for_test(settle_s=0.6, cooldown_s=0.1, auto_rebaseline_s=60.0)
    pipe = ChangePipeline(cfg)
    base = make_frame()
    hand = [with_rect(base, 20 + i * 16, 40, 60, 50) for i in range(5)]
    moved = with_rect(base, 60, 70, 55, 45)     # 残留与运动同量级
    frames = [base] * 4 + hand + [moved] * 14
    _, events = run_sequence(pipe, frames)
    assert len(events) == 1, f"真实变化应出 1 个事件，实际 {len(events)}"
