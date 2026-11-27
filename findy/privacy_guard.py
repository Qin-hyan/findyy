"""受保护媒体守卫（R0/R1 隐私方案 A）.

背景
----
``data/originals/`` 保存了 5,944 张**历史未打码原始帧**（详见
``docs/privacy/historical_unredacted_media_inventory.md``）。R0 已确认：

- 当前没有任何上传路径读取 ``captures.original_path``；
- 但代码里存在未来可能踩坑的入口（``retain_original`` 参数、旧链路
  ``privacy.store_original``）。

本模块提供**最小可验证的运行时守卫**：

1. ``PROTECTED_ORIGINALS_DIR`` 与标记文件路径；
2. ``is_protected_original(path)``：判断某个路径是否落在受保护目录内；
3. ``assert_not_uploadable(path)``：上传/外发前调用，命中即抛
   ``ProtectedMediaError``，让"误上传原图"变成显式失败而不是静默事故；
4. ``protected_originals_status()``：读取标记文件，返回保护状态（供状态接口/测试）。

注意边界：本模块**不做加密**。只读 ACL 封存 + 备份 + 运行期守卫三者叠加，
才是当前的实际保护水平；"已加密"不能由本模块声称。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PROTECTED_ORIGINALS_DIR = REPO_ROOT / "data" / "originals"
PROTECTED_MARKER_PATH = REPO_ROOT / "data" / "protected_media" / "originals_unredacted.marker.json"
MARKER_SCHEMA = "findy.protected_media_marker/v1"


class ProtectedMediaError(RuntimeError):
    """试图把受保护的历史未打码原图用于上传/外发/重写。"""


def _norm(path: str | os.PathLike[str]) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate
    # resolve(strict=False) 不要求文件存在，同时消掉 .. 与符号链接
    try:
        return candidate.resolve(strict=False)
    except OSError:  # pragma: no cover - Windows 极长路径等
        return candidate.absolute()


def is_protected_original(path: str | os.PathLike[str] | None) -> bool:
    """路径是否位于受保护的历史未打码原图目录内。"""
    if not path:
        return False
    target = _norm(path)
    root = _norm(PROTECTED_ORIGINALS_DIR)
    try:
        target.relative_to(root)
    except ValueError:
        return False
    return True


def assert_not_uploadable(path: str | os.PathLike[str] | None, *, context: str = "") -> None:
    """上传/外发前的守卫。命中受保护目录即抛异常。"""
    if is_protected_original(path):
        suffix = f"（{context}）" if context else ""
        raise ProtectedMediaError(
            f"拒绝把受保护的历史未打码原图用于上传/外发{suffix}：{path}。"
            "请改用已打码的 data/images 或 crops 路径；"
            "如需处理该目录请先走 docs/privacy/historical_unredacted_media_inventory.md 的隔离方案。"
        )


def protected_originals_status() -> dict[str, Any]:
    """读取标记文件与目录概况（只读，不遍历全部文件）。"""
    marker: dict[str, Any] | None = None
    if PROTECTED_MARKER_PATH.exists():
        try:
            marker = json.loads(PROTECTED_MARKER_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            marker = {"error": "marker unreadable"}
    exists = PROTECTED_ORIGINALS_DIR.exists()
    file_count = 0
    total_bytes = 0
    if exists:
        for dirpath, _dirnames, filenames in os.walk(PROTECTED_ORIGINALS_DIR):
            for name in filenames:
                try:
                    st = os.stat(os.path.join(dirpath, name))
                except OSError:
                    continue
                file_count += 1
                total_bytes += st.st_size
    return {
        "protected_dir": str(PROTECTED_ORIGINALS_DIR),
        "exists": exists,
        "file_count": file_count,
        "total_bytes": total_bytes,
        "marker_path": str(PROTECTED_MARKER_PATH),
        "marker": marker,
        "registered": bool(marker and marker.get("schema") == MARKER_SCHEMA),
        "encrypted": False,
        "readonly_sealed": _dir_has_deny_write_ace(),
    }


def _dir_has_deny_write_ace() -> bool:
    """Windows 上粗略检测目录是否存在 DENY 写 ACE（其他平台返回 False）。"""
    if os.name != "nt":  # pragma: no cover - Pi/Linux 上由 chmod/ACL 另行验证
        return False
    try:
        import subprocess

        result = subprocess.run(
            ["icacls", str(PROTECTED_ORIGINALS_DIR)],
            capture_output=True, text=True, timeout=15, check=False,
        )
        text = (result.stdout or "") + (result.stderr or "")
        return "(DENY)" in text.upper()
    except Exception:  # pragma: no cover - 无 icacls 时不影响主流程
        return False