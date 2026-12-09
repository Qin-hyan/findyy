"""工作台本地服务单测（临时目录，不写真实 GT）。"""
from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path

import pytest

SERVER_PATH = Path(__file__).resolve().parents[1] / "tools" / "workbench" / "server.py"

# 1x1 灰度 JPEG（技术测试用，不是素材）
TINY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)
DATA_URL = "data:image/jpeg;base64," + TINY_JPEG_B64


@pytest.fixture(scope="module")
def server_mod():
    spec = importlib.util.spec_from_file_location("wb_server", SERVER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def root(tmp_path):
    for sub in ("images", "videos", "annotations"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    return tmp_path


def test_save_photo_numbers_sequentially(server_mod, root):
    r1 = server_mod.save_frame(root, session="s1_desk", shot_id="ph_dense", kind="photo", data_url=DATA_URL)
    r2 = server_mod.save_frame(root, session="s1_desk", shot_id="ph_dense", kind="photo", data_url=DATA_URL)
    assert r1["rel"].endswith("s1_desk_ph_dense_01.jpg")
    assert r2["rel"].endswith("s1_desk_ph_dense_02.jpg")
    assert (root / r1["rel"]).exists()


def test_save_frame_writes_into_per_shot_folder(server_mod, root):
    r = server_mod.save_frame(root, session="s1", shot_id="s1", kind="frame", data_url=DATA_URL, note="起点")
    assert r["rel"].startswith("videos/s1_s1/frame_")
    assert (root / "videos" / "s1_s1" / "notes.jsonl").exists()


def test_rejects_path_traversal(server_mod, root):
    with pytest.raises(ValueError):
        server_mod.save_frame(root, session="../../evil", shot_id="x", kind="photo", data_url=DATA_URL)
    with pytest.raises(ValueError):
        server_mod.save_frame(root, session="ok", shot_id="../x", kind="photo", data_url=DATA_URL)


def test_rejects_non_image_and_oversize(server_mod, root):
    with pytest.raises(ValueError):
        server_mod.save_frame(root, session="s", shot_id="x", kind="photo", data_url="data:text/plain;base64,QQ==")
    with pytest.raises(ValueError):
        server_mod.save_frame(root, session="s", shot_id="x", kind="photo", data_url="data:image/jpeg;base64,")


def test_event_appends_jsonl(server_mod, root):
    server_mod.append_event(root, session="s1", shot_id="s1", event={"t": 1.5, "type": "object_moved"})
    server_mod.append_event(root, session="s1", shot_id="s1", event={"t": 3.0, "type": "object_removed"})
    path = root / "annotations" / "s1.events.jsonl"
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    assert [l['type'] for l in lines] == ['object_moved', 'object_removed']
    assert all(l['shot_id'] == 's1' for l in lines)


def test_state_counts_by_shot(server_mod, root):
    server_mod.save_frame(root, session="s2", shot_id="ph_dense", kind="photo", data_url=DATA_URL)
    server_mod.save_frame(root, session="s2", shot_id="ph_dense", kind="photo", data_url=DATA_URL)
    server_mod.save_frame(root, session="s2", shot_id="ph_zone", kind="photo", data_url=DATA_URL)
    server_mod.save_frame(root, session="s2", shot_id="s1", kind="frame", data_url=DATA_URL)
    state = server_mod.collect_state(root, "s2")
    assert state["images"] == {"ph_dense": 2, "ph_zone": 1}
    assert state["videos"] == {"s1": 1}
