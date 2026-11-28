"""数据集评估的 pytest：统计、泄漏检查、确定数值的检测指标、--check 漂移。

检测指标用构造好的固定检测结果断言确定数值，不做“约等于”式模糊验证。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import dataset_manifest as dm  # noqa: E402
from tools import eval_dataset as ed  # noqa: E402

CATALOG = REPO_ROOT / "config" / "objects.yaml"


def write_image(path: Path, color=(30, 70, 110), size=(100, 100)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", quality=90)
    return dm.sha256_file(path)


def instance(class_zh: str, en: str, bbox, instance_id: str, identity_id: str) -> dict:
    return {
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


def write_label(labels_dir: Path, image_path: Path, image_id: str, captured_at: str, instances: list[dict]) -> None:
    with Image.open(image_path) as image:
        width, height = image.size
    dm.write_json(
        labels_dir / f"{image_id}.json",
        {
            "schema_version": dm.SCHEMA_VERSION,
            "image_id": image_id,
            "image_sha256": dm.sha256_file(image_path),
            "width": width,
            "height": height,
            "captured_at": captured_at,
            "label_version": 1,
            "annotator": "human",
            "verified": False,
            "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
            "instances": instances,
            "notes": "",
        },
    )


@pytest.fixture()
def ds(tmp_path: Path) -> dict:
    raw = tmp_path / "raw"
    out = tmp_path / "eval_ds"
    labels = out / "labels"
    dm.write_json(
        out / "source_meta.json",
        {
            "schema_version": dm.SCHEMA_VERSION,
            "defaults": {
                "source": "esp32",
                "session_id": "eval_session",
                "license_status": "local_only",
                "conditions": {"lighting": "unknown", "occlusion": "unknown", "distance": "unknown"},
            },
            "images": {},
        },
    )
    specs = [
        ("20260101T100000Z_a", "2026-01-01T10:00:00Z"),
        ("20260101T100100Z_b", "2026-01-01T10:01:00Z"),
        ("20260101T100200Z_c", "2026-01-01T10:02:00Z"),
    ]
    paths = {image_id: raw / "images" / f"{image_id}.jpg" for image_id, _ in specs}
    for index, (image_id, _captured_at) in enumerate(specs):
        write_image(paths[image_id], color=(20 + index * 15, 60, 90))
    write_label(
        labels,
        paths["20260101T100000Z_a"],
        "20260101T100000Z_a",
        "2026-01-01T10:00:00Z",
        [
            instance("杯子", "cup", (10, 10, 50, 50), "cup_white_01", "identity_cup_01"),
            instance("手机", "cell phone", (60, 60, 80, 80), "cell_phone_01", "identity_phone_01"),
        ],
    )
    write_label(
        labels,
        paths["20260101T100100Z_b"],
        "20260101T100100Z_b",
        "2026-01-01T10:01:00Z",
        [
            instance("杯子", "cup", (2, 2, 10, 10), "cup_white_02", "identity_cup_02"),
            instance("手机", "cell phone", (60, 60, 80, 80), "cell_phone_02", "identity_phone_02"),
        ],
    )
    # c 保持未标注：其上的检测必须被排除，不能偷偷算进指标
    result = dm.build_dataset(
        raw, labels, out.name, catalog_path=CATALOG, source_meta_path=out / "source_meta.json"
    )
    dm.write_outputs(result, out)
    return {
        "raw": raw,
        "out": out,
        "labels": labels,
        "meta": out / "source_meta.json",
        "paths": paths,
    }


def make_detections() -> dict:
    return {
        "20260101T100000Z_a": [
            {"class_zh": "杯子", "score": 0.9, "bbox_px": [10, 10, 50, 50]},   # TP
            {"class_zh": "杯子", "score": 0.4, "bbox_px": [0, 0, 5, 5]},        # FP（低分）
            {"class_zh": "手机", "score": 0.8, "bbox_px": [60, 60, 80, 80]},    # TP
            {"class_zh": "键盘", "score": 0.7, "bbox_px": [0, 0, 10, 10]},      # 标注里无此类 -> 忽略
        ],
        "20260101T100100Z_b": [
            {"class_zh": "杯子", "score": 0.6, "bbox_px": [2, 2, 10, 10]},      # TP（小目标）
        ],
        "20260101T100200Z_c": [
            {"class_zh": "杯子", "score": 0.95, "bbox_px": [0, 0, 100, 100]},   # 未标注图 -> 排除
        ],
    }


def run_eval(ds: dict, **kwargs):
    return ed.evaluate(
        manifest_path=ds["out"] / "manifest.jsonl",
        labels_dir=ds["labels"],
        splits_path=ds["out"] / "splits.json",
        catalog_path=CATALOG,
        raw_root=ds["raw"],
        meta_path=ds["meta"],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


def test_iou_px() -> None:
    assert ed.iou_px([0, 0, 10, 10], [0, 0, 10, 10]) == 1.0
    assert ed.iou_px([0, 0, 10, 10], [20, 20, 30, 30]) == 0.0
    assert ed.iou_px([0, 0, 2, 2], [1, 0, 3, 2]) == pytest.approx(1 / 3)


def test_average_precision_known_values() -> None:
    assert ed.average_precision([], 0) is None
    assert ed.average_precision([0], 1) == 0.0
    assert ed.average_precision([1], 1) == 1.0
    # 2 个 GT 只命中 1 个、且命中在最高分：AP=0.5（不与漏检“和稀泥”）
    assert ed.average_precision([1, 0], 2) == pytest.approx(0.5)
    assert ed.average_precision([1, 1], 2) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 端到端指标（确定数值）
# ---------------------------------------------------------------------------


def test_detection_metrics_exact_values(ds: dict) -> None:
    report = run_eval(ds, detections=make_detections())
    detection = report["detection"]
    assert detection["status"] == "VERIFIED"
    assert detection["mAP@0.5"] == pytest.approx(0.75)
    assert detection["ground_truth"]["instances"] == 4
    assert detection["ground_truth"]["small_instances"] == 1
    assert detection["images"]["images_excluded_unlabeled"] == ["20260101T100200Z_c"]
    assert detection["images"]["detections_excluded_unlabeled"] == 1
    assert detection["images"]["detections_ignored_out_of_scope"] == 1

    micro = detection["micro_at_threshold"]
    assert micro == {"tp": 3, "fp": 0, "fn": 1, "precision": 1.0, "recall": 0.75}
    assert detection["small_object_recall"] == {"gt": 1, "matched_at_threshold": 1, "recall": 1.0}

    cup = detection["per_class"]["杯子"]
    assert cup["gt"] == 2
    assert cup["detections"] == 3
    assert cup["tp_at_threshold"] == 2
    assert cup["fp_at_threshold"] == 0
    assert cup["fn_at_threshold"] == 0
    assert cup["ap50"] == pytest.approx(1.0)
    phone = detection["per_class"]["手机"]
    assert phone["gt"] == 2
    assert phone["tp_at_threshold"] == 1
    assert phone["fn_at_threshold"] == 1
    assert phone["ap50"] == pytest.approx(0.5)


def test_detection_metrics_without_detections_is_not_verified(ds: dict) -> None:
    report = run_eval(ds)
    assert report["detection"]["status"] == "NOT_VERIFIED"
    assert "mAP@0.5" not in report["detection"]
    markdown = ed.render_markdown(report)
    assert "NOT VERIFIED" in markdown
    assert "不编造" in markdown


def test_dataset_statistics_and_leakage(ds: dict) -> None:
    report = run_eval(ds)
    stats = report["dataset_statistics"]
    assert stats["images"] == {"total": 3, "labeled": 2, "unlabeled": 1, "labeled_ratio": 0.6667}
    assert stats["instances"]["total"] == 4
    assert stats["instances"]["by_class"] == {"手机": 2, "杯子": 2}
    leakage = report["leakage"]
    assert leakage["standard"]["status"] == "OK"
    assert leakage["standard"]["bursts_across_splits"] == []
    # 三张图同一 burst，temporal 没有足够多观测 -> 明确不足而不是伪造 OK
    assert report["evaluability"]["temporal_reid"]["status"] == "INSUFFICIENT_IDENTITY_OBSERVATIONS"


def test_unknown_image_id_in_detections_rejected(ds: dict) -> None:
    detections = {"ghost_image": [{"class_zh": "杯子", "score": 0.9, "bbox_px": [1, 1, 5, 5]}]}
    with pytest.raises(dm.DatasetError, match="不存在"):
        run_eval(ds, detections=detections)


def test_detections_file_formats(tmp_path: Path) -> None:
    jsonl = tmp_path / "detections.jsonl"
    jsonl.write_text(
        json.dumps({"image_id": "a", "detections": [{"class": "杯子", "score": 0.5, "bbox": [1, 2, 3, 4]}]},
                   ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    loaded = ed.load_detections_file(jsonl)
    assert loaded == {"a": [{"class_zh": "杯子", "score": 0.5, "bbox_px": [1, 2, 3, 4]}]}

    array_json = tmp_path / "detections.json"
    array_json.write_text(
        json.dumps(
            [{"image_id": "b", "detections": [{"class_zh": "手机", "score": 0.7, "bbox_px": [4, 4, 8, 8]}]}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert ed.load_detections_file(array_json)["b"][0]["class_zh"] == "手机"


# ---------------------------------------------------------------------------
# 完整性 / 漂移
# ---------------------------------------------------------------------------


def test_check_verifies_and_detects_drift(ds: dict) -> None:
    verified = run_eval(ds, detections=make_detections(), check=True)
    assert verified["integrity"]["status"] == "VERIFIED"
    assert verified["detection"]["status"] == "VERIFIED"

    # 新增未标注图 -> 已提交 manifest 漂移；此时拒绝在漂移数据上算指标
    write_image(ds["raw"] / "images" / "20260101T101000Z_extra.jpg", color=(200, 20, 20))
    drift = run_eval(ds, detections=make_detections(), check=True)
    assert drift["integrity"]["status"] == "DRIFT"
    assert drift["integrity"]["issues"]
    assert drift["detection"]["status"] == "NOT_VERIFIED"
    assert "漂移" in drift["detection"]["reason"]


def test_missing_raw_images_is_not_verified_not_faked(ds: dict) -> None:
    report = ed.evaluate(
        manifest_path=ds["out"] / "manifest.jsonl",
        labels_dir=ds["labels"],
        splits_path=ds["out"] / "splits.json",
        catalog_path=CATALOG,
        raw_root=ds["raw"] / "does_not_exist",
        meta_path=ds["meta"],
        detections=make_detections(),
        check=True,
    )
    assert report["integrity"]["status"] == "NOT_VERIFIED"
    # 指标仍可从 manifest+labels 计算，但必须带 caveat，不能冒充完整性已验证
    assert report["detection"]["status"] == "VERIFIED"
    assert "完整性状态" in report["detection"]["integrity_caveat"]


def test_write_report_files(ds: dict, tmp_path: Path) -> None:
    report = run_eval(ds, detections=make_detections(), check=True)
    json_path, md_path = ed.write_report(report, tmp_path / "eval_out")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["detection"]["mAP@0.5"] == pytest.approx(0.75)
    markdown = md_path.read_text(encoding="utf-8")
    assert "Findy 数据集评估报告" in markdown
    assert "mAP@0.5" in markdown
