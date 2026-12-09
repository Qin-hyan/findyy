"""受保护原图守卫测试（不读取真实原图内容）。"""
from __future__ import annotations

import json

import pytest

import findy.privacy_guard as guard


def test_is_protected_original_matches_repo_originals():
    assert guard.is_protected_original("data/originals/2026/11/22/x.jpg") is True
    assert guard.is_protected_original(str(guard.REPO_ROOT / "data" / "originals" / "a.jpg")) is True
    assert guard.is_protected_original("data/images/2026/11/22/x.jpg") is False
    assert guard.is_protected_original("data/crops/v8_1/d00.jpg") is False
    assert guard.is_protected_original(None) is False
    assert guard.is_protected_original("") is False


def test_assert_not_uploadable_raises_for_protected_path():
    with pytest.raises(guard.ProtectedMediaError, match="受保护"):
        guard.assert_not_uploadable("data/originals/2026/11/22/x.jpg", context="unit-test")
    # 普通媒体路径不抛
    guard.assert_not_uploadable("data/images/2026/11/22/x.jpg")


def test_status_reports_counts_and_marker(tmp_path, monkeypatch):
    protected = tmp_path / "originals"
    (protected / "2026" / "11" / "22").mkdir(parents=True)
    (protected / "2026" / "11" / "22" / "a.jpg").write_bytes(b"x" * 10)
    (protected / "2026" / "11" / "22" / "b.jpg").write_bytes(b"y" * 5)
    marker = tmp_path / "marker.json"
    marker.write_text(
        json.dumps({"schema": guard.MARKER_SCHEMA, "count": 2, "scheme": "A_readonly"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(guard, "PROTECTED_ORIGINALS_DIR", protected)
    monkeypatch.setattr(guard, "PROTECTED_MARKER_PATH", marker)

    status = guard.protected_originals_status()
    assert status["exists"] is True
    assert status["file_count"] == 2
    assert status["total_bytes"] == 15
    assert status["registered"] is True
    assert status["encrypted"] is False  # 只读封存≠加密，必须如实报告


def test_status_without_marker_is_not_registered(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "PROTECTED_ORIGINALS_DIR", tmp_path / "none")
    monkeypatch.setattr(guard, "PROTECTED_MARKER_PATH", tmp_path / "missing.json")
    status = guard.protected_originals_status()
    assert status["exists"] is False
    assert status["registered"] is False


def test_v8_prepare_for_vision_rejects_protected_path(tmp_path, monkeypatch):
    """v8 上传准备路径必须显式拒绝受保护原图（纵深防御）。"""
    from findy.refactor.capture import V8CaptureEngine

    protected = tmp_path / "originals"
    protected.mkdir()
    target = protected / "frame.jpg"
    target.write_bytes(b"\xff\xd8\xff\xd9")
    monkeypatch.setattr(guard, "PROTECTED_ORIGINALS_DIR", protected)

    engine = object.__new__(V8CaptureEngine)  # 不跑 __init__：守卫在读取 cfg 之前
    result = engine.prepare_for_vision(
        {
            "pipeline_version": "v8",
            "privacy_status": "passed",
            "file_path": str(target),
        }
    )
    assert result["ok"] is False
    assert result["stage"] == "privacy_guard"
    assert "受保护" in result["error"]