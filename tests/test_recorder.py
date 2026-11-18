"""连续拍图记录：只存帧、可停止、最新帧可读；不依赖真实摄像头。"""

from __future__ import annotations

import io
import time
from pathlib import Path

from PIL import Image

from findy.config import AppConfig, CaptureConfig, Config, RecordingConfig, ReplayConfig
from findy.recorder import FrameRecorder


def _jpeg(path: Path) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (120, 80, 40)).save(buf, format="JPEG")
    path.write_bytes(buf.getvalue())


def test_recorder_saves_latest_and_prunes(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    for i in range(3):
        _jpeg(frames / f"f{i}.jpg")
    cfg = Config(
        app=AppConfig(data_dir=str(tmp_path / "data")),
        capture=CaptureConfig(source="replay", replay=ReplayConfig(dir=str(frames))),
        recording=RecordingConfig(interval_seconds=1.0, max_frames=10),
    )
    rec = FrameRecorder(cfg)
    assert rec.start(interval_seconds=1.0, max_frames=2) is True
    deadline = time.time() + 6
    while time.time() < deadline and rec.state.frames < 2:
        time.sleep(0.1)
    assert rec.stop() is True
    latest = rec.latest()
    assert latest is not None
    path = Path(latest["file"])
    assert path.exists()
    assert path.read_bytes().startswith(b"\xff\xd8\xff")
    # max_frames=2 时，保留文件数不超过 2
    assert len(list((tmp_path / "data" / "recordings").rglob("*.jpg"))) <= 2
