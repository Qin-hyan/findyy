"""数据清单/划分/标注工具的 pytest（真实读写 tmp 目录，不 mock 核心逻辑）。

覆盖：manifest 生成、sha 校验失败、重复图、burst 划分不泄漏、temporal re-ID 划分、
--check 漂移检测、绝对路径拒绝、实例 ID 格式、标注工具 TestClient 往返与非法 bbox。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import dataset_manifest as dm  # noqa: E402
from tools import label_tool  # noqa: E402

CATALOG = REPO_ROOT / "config" / "objects.yaml"


# ---------------------------------------------------------------------------
# 合成数据 helpers（真实 JPEG + 真实 sha256）
# ---------------------------------------------------------------------------


def write_image(path: Path, color=(40, 80, 120), size=(100, 100)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", quality=90)
    return dm.sha256_file(path)


def make_instance(
    class_zh: str = "杯子",
    en: str = "cup",
    bbox=(10, 10, 40, 40),
    instance_id: str = "cup_white_01",
    identity_id: str = "identity_cup_01",
    **extra,
) -> dict:
    instance = {
        "class_zh": class_zh,
        "class_en": en,
        "instance_id": instance_id,
        "identity_id": identity_id,
        "bbox_px": list(bbox),
        "occlusion": "unknown",
        "truncated": False,
        "score": None,
        "source": "human",
    }
    instance.update(extra)
    return instance


def write_label(
    labels_dir: Path,
    image_path: Path,
    image_id: str,
    captured_at: str,
    instances: list[dict],
    *,
    sha256: str | None = None,
    label_version: int = 1,
    annotator: str = "human",
    verified: bool = False,
    notes: str = "",
    conditions: dict | None = None,
) -> dict:
    with Image.open(image_path) as image:
        width, height = image.size
    label = {
        "schema_version": dm.SCHEMA_VERSION,
        "image_id": image_id,
        "image_sha256": sha256 or dm.sha256_file(image_path),
        "width": width,
        "height": height,
        "captured_at": captured_at,
        "label_version": label_version,
        "annotator": annotator,
        "verified": verified,
        "conditions": conditions or {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
        "instances": instances,
        "notes": notes,
    }
    dm.write_json(labels_dir / f"{image_id}.json", label)
    return label


def make_source_meta(path: Path) -> Path:
    dm.write_json(
        path,
        {
            "schema_version": dm.SCHEMA_VERSION,
            "dataset_id": "test_ds",
            "defaults": {
                "source": "esp32",
                "session_id": "test_session",
                "license_status": "local_only",
                "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
            },
            "images": {},
        },
    )
    return path


# 6 个 burst：a+b 同 burst，其余各自 burst；a/c 同一 identity 用于 temporal re-ID
IMAGE_SPECS = [
    ("20260101T100000Z_a", "2026-01-01T10:00:00Z"),
    ("20260101T100030Z_b", "2026-01-01T10:00:30Z"),
    ("20260101T101000Z_c", "2026-01-01T10:10:00Z"),
    ("20260101T102000Z_d", "2026-01-01T10:20:00Z"),
    ("20260101T103000Z_e", "2026-01-01T10:30:00Z"),
    ("20260101T104000Z_f", "2026-01-01T10:40:00Z"),
    ("20260101T105000Z_g", "2026-01-01T10:50:00Z"),
]


@pytest.fixture()
def ds(tmp_path: Path) -> dict:
    raw = tmp_path / "raw"
    out = tmp_path / "test_ds"
    labels = out / "labels"
    meta = make_source_meta(out / "source_meta.json")
    paths: dict[str, Path] = {}
    for index, (image_id, _captured_at) in enumerate(IMAGE_SPECS):
        paths[image_id] = raw / "images" / f"{image_id}.jpg"
        write_image(paths[image_id], color=(30 + index * 8, 60, 90))
    write_label(
        labels,
        paths["20260101T100000Z_a"],
        "20260101T100000Z_a",
        "2026-01-01T10:00:00Z",
        [make_instance()],
    )
    write_label(
        labels,
        paths["20260101T101000Z_c"],
        "20260101T101000Z_c",
        "2026-01-01T10:10:00Z",
        [make_instance(bbox=(12, 12, 42, 42))],
    )
    write_label(
        labels,
        paths["20260101T102000Z_d"],
        "20260101T102000Z_d",
        "2026-01-01T10:20:00Z",
        [make_instance(class_zh="手机", en="cell phone", bbox=(50, 50, 80, 80),
                       instance_id="cell_phone_01", identity_id="identity_phone_01")],
    )
    return {"raw": raw, "out": out, "labels": labels, "meta": meta, "paths": paths}


def build(ds: dict) -> dm.BuildResult:
    return dm.build_dataset(
        ds["raw"],
        ds["labels"],
        ds["out"].name,
        catalog_path=CATALOG,
        source_meta_path=ds["meta"],
    )


# ---------------------------------------------------------------------------
# 清单 / 划分
# ---------------------------------------------------------------------------


def test_manifest_generation_and_cardinality(ds: dict) -> None:
    dm.write_outputs(build(ds), ds["out"])
    records = dm.load_manifest_jsonl(ds["out"] / "manifest.jsonl")
    assert len(records) == len(IMAGE_SPECS)
    by_id = {record["image_id"]: record for record in records}
    record = by_id["20260101T100000Z_a"]
    assert record["labeled"] is True
    assert record["instance_count"] == 1
    assert record["label_file"] == "labels/20260101T100000Z_a.json"
    assert record["sha256"] == dm.sha256_file(ds["paths"]["20260101T100000Z_a"])
    assert record["width"] == 100 and record["height"] == 100
    assert record["source"] == "esp32" and record["session_id"] == "test_session"
    assert record["conditions"]["lighting"] == "unknown"
    assert record["label_sha256"] is not None
    unlabeled = by_id["20260101T100030Z_b"]
    assert unlabeled["labeled"] is False and unlabeled["label_file"] is None

    cardinality = json.loads((ds["out"] / "cardinality.json").read_text(encoding="utf-8"))
    assert cardinality["images"] == {**cardinality["images"], "total": 7, "labeled": 3, "unlabeled": 4}
    assert cardinality["instances"]["total"] == 3
    assert cardinality["labels"]["verified_images"] == 0
    assert cardinality["splits"]["train"]["images"] + cardinality["splits"]["val"]["images"] + cardinality["splits"]["test"]["images"] == 7


def test_no_absolute_paths_or_image_content_in_output(ds: dict) -> None:
    dm.write_outputs(build(ds), ds["out"])
    text = (ds["out"] / "manifest.jsonl").read_text(encoding="utf-8")
    assert str(ds["raw"]) not in text
    assert str(ds["out"]) not in text
    assert "C:\\" not in text
    for line in text.splitlines():
        record = json.loads(line)
        assert not Path(record["rel_path"]).is_absolute()
        assert "image_data" not in record


def test_burst_split_never_leaks_across_splits(ds: dict) -> None:
    result = build(ds)
    split_of = {record["image_id"]: record["split"] for record in result.manifest}
    for burst in result.splits["bursts"]:
        splits = {split_of[image_id] for image_id in burst["image_ids"]}
        assert len(splits) == 1, f"burst {burst['burst_id']} 跨 split: {splits}"
    assert set(split_of.values()) == set(dm.SPLIT_LABELS)
    assert sorted(split_of) == sorted(
        image_id for split in dm.SPLIT_LABELS for image_id in result.splits["standard"][split]
    )
    # 同一 burst 内相邻帧 a/b 必须同 split
    assert split_of["20260101T100000Z_a"] == split_of["20260101T100030Z_b"]


def test_temporal_reid_split(ds: dict) -> None:
    result = build(ds)
    temporal = result.splits["temporal_reid"]
    assert temporal["status"] == "OK"
    info = temporal["identities"]["identity_cup_01"]
    assert info["status"] == "OK"
    assert info["gallery"] == ["20260101T100000Z_a"]
    assert info["query"] == ["20260101T101000Z_c"]
    assert set(info["gallery"]) & set(info["query"]) == set()


def test_sha_mismatch_rejected(ds: dict) -> None:
    write_label(
        ds["labels"],
        ds["paths"]["20260101T100000Z_a"],
        "20260101T100000Z_a",
        "2026-01-01T10:00:00Z",
        [make_instance()],
        sha256="0" * 64,
    )
    with pytest.raises(dm.DatasetError, match="sha256"):
        build(ds)


def test_duplicate_image_rejected(ds: dict) -> None:
    duplicate = ds["raw"] / "images" / "20260101T110000Z_dup.jpg"
    duplicate.write_bytes(ds["paths"]["20260101T100000Z_a"].read_bytes())
    with pytest.raises(dm.DatasetError, match="重复图像"):
        build(ds)


def test_absolute_path_in_label_rejected(ds: dict) -> None:
    write_label(
        ds["labels"],
        ds["paths"]["20260101T100000Z_a"],
        "20260101T100000Z_a",
        "2026-01-01T10:00:00Z",
        [make_instance()],
        notes="原始文件在 C:\\Users\\secret\\desk.jpg",
    )
    with pytest.raises(dm.DatasetError, match="绝对路径"):
        build(ds)


def test_invalid_instance_id_and_bbox_rejected(ds: dict) -> None:
    write_label(
        ds["labels"],
        ds["paths"]["20260101T100000Z_a"],
        "20260101T100000Z_a",
        "2026-01-01T10:00:00Z",
        [make_instance(instance_id="Keyboard White")],
    )
    with pytest.raises(dm.DatasetError, match="instance_id"):
        build(ds)

    write_label(
        ds["labels"],
        ds["paths"]["20260101T100000Z_a"],
        "20260101T100000Z_a",
        "2026-01-01T10:00:00Z",
        [make_instance(bbox=(90, 90, 10, 10))],
    )
    with pytest.raises(dm.DatasetError, match="bbox"):
        build(ds)


def test_label_for_missing_image_rejected(ds: dict) -> None:
    (ds["labels"] / "ghost_image.json").write_text("{}", encoding="utf-8")
    with pytest.raises(dm.DatasetError, match="不存在"):
        build(ds)


def test_check_detects_drift(ds: dict) -> None:
    base_args = [
        "--raw", str(ds["raw"]),
        "--labels", str(ds["labels"]),
        "--out", str(ds["out"]),
        "--meta", str(ds["meta"]),
        "--catalog", str(CATALOG),
        "--dataset-id", ds["out"].name,
    ]
    assert dm.main(base_args) == 0
    assert dm.main([*base_args, "--check"]) == 0

    # 增加一张未标注的新图 -> 已提交 manifest 漂移
    write_image(ds["raw"] / "images" / "20260101T111500Z_new.jpg", color=(200, 10, 10))
    assert dm.main([*base_args, "--check"]) == 1

    # 重新生成后再次一致
    assert dm.main(base_args) == 0
    assert dm.main([*base_args, "--check"]) == 0


# ---------------------------------------------------------------------------
# 标注工具（FastAPI TestClient）
# ---------------------------------------------------------------------------


@pytest.fixture()
def label_app(ds: dict):
    dm.write_outputs(build(ds), ds["out"])
    app = label_tool.create_app(ds["out"] / "manifest.jsonl", ds["raw"], ds["labels"], CATALOG)
    return app, ds


def test_label_tool_list_and_read_roundtrip(label_app) -> None:
    app, ds = label_app
    with TestClient(app) as client:
        response = client.get("/api/images")
        assert response.status_code == 200
        payload = response.json()
        assert payload["counts"]["total"] == 7
        assert payload["counts"]["labeled"] == 3
        assert payload["counts"]["pending"] == 4

        label = client.get("/api/label/20260101T100000Z_a").json()
        assert label["image_id"] == "20260101T100000Z_a"
        assert len(label["instances"]) == 1
        assert label["instances"][0]["class_zh"] == "杯子"

        raw = client.get("/api/raw/20260101T100000Z_a")
        assert raw.status_code == 200
        assert raw.headers["content-type"].startswith("image/")


def test_label_tool_save_roundtrip_and_version_bump(label_app) -> None:
    app, ds = label_app
    body = {
        "instances": [
            {
                "class_zh": "手机",
                "bbox_px": [5, 5, 25, 25],
                "instance_id": "cell_phone_01",
                "identity_id": "identity_phone_01",
                "occlusion": "none",
                "truncated": False,
                "source": "human",
            }
        ],
        "conditions": {"lighting": "dim", "occlusion": "none", "distance": "near"},
        "notes": "manual first pass",
        "verified": False,
        "annotator": "tester",
    }
    with TestClient(app) as client:
        response = client.post("/api/label/20260101T100030Z_b", json=body)
        assert response.status_code == 200, response.text
        saved = response.json()
        assert saved["label_version"] == 1
        assert saved["image_id"] == "20260101T100030Z_b"
        assert saved["instances"][0]["class_en"] == "cell phone"
        assert saved["conditions"]["lighting"] == "dim"

        on_disk = json.loads((ds["labels"] / "20260101T100030Z_b.json").read_text(encoding="utf-8"))
        assert on_disk["annotator"] == "tester"
        assert on_disk["instances"][0]["bbox_px"] == [5, 5, 25, 25]
        assert "image_data" not in on_disk

        response = client.post("/api/label/20260101T100030Z_b", json=body)
        assert response.status_code == 200
        assert response.json()["label_version"] == 2

        fetched = client.get("/api/label/20260101T100030Z_b").json()
        assert fetched["label_version"] == 2


@pytest.mark.parametrize(
    "bbox",
    [
        [30, 30, 10, 10],   # x2 < x1
        [-5, 5, 20, 20],    # 越界
        [5, 5, 120, 20],    # 超出图像宽度
        [5, 5, 5, 20],      # 零宽度
    ],
)
def test_label_tool_rejects_invalid_bbox(label_app, bbox) -> None:
    app, _ds = label_app
    body = {
        "instances": [
            {
                "class_zh": "杯子",
                "bbox_px": bbox,
                "instance_id": "cup_bad_01",
                "identity_id": "identity_cup_bad_01",
            }
        ],
        "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
        "annotator": "tester",
    }
    with TestClient(app) as client:
        response = client.post("/api/label/20260101T100030Z_b", json=body)
        assert response.status_code == 400
        assert "bbox" in response.json()["detail"]


def test_label_custom_class_and_instance_reuse(label_app) -> None:
    app, _ds = label_app
    body = {
        "instances": [
            {
                "class_zh": "显示器",
                "custom_class": True,
                "bbox_px": [5, 5, 40, 40],
                "instance_id": "monitor_desk_01",
                "identity_id": "identity_monitor_desk_01",
            }
        ],
        "conditions": {"lighting": "normal", "occlusion": "none", "distance": "mid"},
        "verified": False,
        "annotator": "tester",
    }
    with TestClient(app) as client:
        saved = client.post("/api/label/20260101T100030Z_b", json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["instances"][0]["custom_class"] is True
        listed = client.get("/api/instances").json()["instances"]
        assert any(x["instance_id"] == "monitor_desk_01" and x["class_zh"] == "显示器" for x in listed)


def test_label_tool_rejects_unknown_class(label_app) -> None:
    app, _ds = label_app
    body = {
        "instances": [
            {
                "class_zh": "不存在的东西",
                "bbox_px": [5, 5, 20, 20],
                "instance_id": "thing_01",
                "identity_id": "identity_thing_01",
            }
        ],
        "annotator": "tester",
    }
    with TestClient(app) as client:
        response = client.post("/api/label/20260101T100030Z_b", json=body)
        assert response.status_code == 400
