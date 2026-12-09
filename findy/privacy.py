"""本地隐私门：人物/人脸/手机屏幕检测与纯黑遮挡。

原则：
- 原图只在本地保存；进入 VLM 的只能是 ``PrivacyResult.image``。
- 检测/处理失败时 ``passed=False``，调用方必须拒绝上云（fail-closed）。
- 遮挡是纯黑矩形，不是模糊/透明/马赛克。
- OpenCV Haar / 屏幕矩形检测是真实本地检测；没有模型时不会伪造“已检测”。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from PIL import Image, ImageDraw

from .config import Config

log = logging.getLogger(__name__)


@dataclass
class PrivacyRegion:
    kind: str
    bbox_norm: tuple[float, float, float, float]
    confidence: float | None = None
    method: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "bbox_norm": [round(v, 5) for v in self.bbox_norm],
            "confidence": self.confidence,
            "method": self.method,
        }


@dataclass
class PrivacyResult:
    passed: bool
    image: Image.Image
    regions: list[PrivacyRegion] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    elapsed_ms: int = 0
    error: str | None = None
    status: str = "passed"

    def metadata(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "passed": self.passed,
            "regions": [r.to_dict() for r in self.regions],
            "methods": self.methods,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
        }


class PrivacyProcessor:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._face = None
        self._upper = None
        self._cascade_error: str | None = None
        self._yolo = None
        self._yolo_error: str | None = None

    def _get_yolo(self):
        if self._yolo is not None or self._yolo_error is not None:
            return self._yolo
        try:
            import onnxruntime as ort
            from pathlib import Path

            path = Path(self.cfg.privacy.yolo_model)
            if not path.is_absolute():
                path = Path(self.cfg.resolve(str(path)))
            if not path.exists():
                self._yolo_error = f"YOLO 模型不存在: {path}"
                return None
            self._yolo = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
            return self._yolo
        except Exception as exc:
            self._yolo_error = f"{type(exc).__name__}: {exc}"
            return None

    def _detect_yolo(self, rgb, width: int, height: int) -> list[PrivacyRegion]:
        import cv2
        import numpy as np

        session = self._get_yolo()
        if session is None:
            return []
        image = np.asarray(rgb)
        size = 640
        h, w = image.shape[:2]
        scale = min(size / w, size / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((size, size, 3), 114, dtype=np.uint8)
        dx, dy = (size - nw) // 2, (size - nh) // 2
        canvas[dy : dy + nh, dx : dx + nw] = resized
        blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        input_name = session.get_inputs()[0].name
        pred = session.run(None, {input_name: blob})[0]
        pred = np.asarray(pred)
        if pred.ndim == 3:
            pred = pred[0]
        if pred.shape[0] < pred.shape[1]:
            pred = pred.T  # (8400, 84)
        wanted = {0: ("person", "yolo_person"), 67: ("screen", "yolo_cell_phone")}
        if getattr(self.cfg.privacy, "detect_laptop_screens", False):
            wanted[63] = ("screen", "yolo_laptop_screen")
        if getattr(self.cfg.privacy, "detect_tv_screens", False):
            wanted[62] = ("screen", "yolo_tv_screen")
        conf_thr = float(self.cfg.privacy.yolo_confidence)
        hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 60, 160)
        boxes = []
        scores = []
        kinds = []

        def _screen_like(x1: int, y1: int, x2: int, y2: int) -> bool:
            """Reject TV/laptop/phone boxes painted over cluttered, colourful desk
            surfaces: a real screen is either neutral/dark or visually flat, while
            a desk lamp scene is saturated and full of edges."""
            patch = image[y1:y2, x1:x2]
            if patch.size == 0:
                return False
            sat = float(hsv[y1:y2, x1:x2, 1].mean()) / 255.0
            edge = float(edges[y1:y2, x1:x2].mean()) / 255.0
            return sat <= 0.55 or edge <= 0.05

        for row in pred:
            if row.size < 5:
                continue
            class_scores = row[4:]
            cls = int(np.argmax(class_scores))
            conf = float(class_scores[cls])
            # Screen classes are the main false-positive source on a bright desk;
            # require a much higher confidence than the generic person threshold.
            class_thr = {62: max(conf_thr, 0.55), 63: max(conf_thr, 0.55), 67: max(conf_thr, 0.55)}.get(cls, conf_thr)
            if cls not in wanted or conf < class_thr:
                continue
            cx, cy, bw, bh = [float(v) for v in row[:4]]
            x1 = (cx - bw / 2 - dx) / scale
            y1 = (cy - bh / 2 - dy) / scale
            x2 = (cx + bw / 2 - dx) / scale
            y2 = (cy + bh / 2 - dy) / scale
            bx1, by1 = max(0, int(x1)), max(0, int(y1))
            bx2, by2 = min(w, int(x2)), min(h, int(y2))
            if bx2 - bx1 < 12 or by2 - by1 < 12:
                continue
            kind, method = wanted[cls]
            if kind == "screen":
                # plausibility: real screens are landscape (TV/laptop) or portrait
                # (phone); and must look like a screen rather than a desk.
                aspect = (bx2 - bx1) / float(by2 - by1)
                if cls in (62, 63) and not 1.05 <= aspect <= 3.4:
                    continue
                if cls == 67 and not 0.30 <= aspect <= 2.6:
                    continue
                if not _screen_like(bx1, by1, bx2, by2):
                    continue
            boxes.append([bx1, by1, bx2, by2])
            scores.append(conf)
            kinds.append((kind, method))
        if not boxes:
            return []
        idx = cv2.dnn.NMSBoxes(boxes, scores, conf_thr, 0.45)
        out: list[PrivacyRegion] = []
        kept_boxes: list[list[float]] = []
        kept_conf: list[float] = []
        ordered = sorted(np.array(idx).flatten().tolist(), key=lambda k: -scores[k])
        for i in ordered:
            x1, y1, x2, y2 = boxes[i]
            if x2 - x1 < 8 or y2 - y1 < 8:
                continue
            kind, method = kinds[i]
            # cross-class duplicates (a laptop is often also reported as a TV)
            duplicate = False
            for j, (bx1, by1, bx2, by2) in enumerate(kept_boxes):
                inter_w = max(0.0, min(x2, bx2) - max(x1, bx1))
                inter_h = max(0.0, min(y2, by2) - max(y1, by1))
                inter = inter_w * inter_h
                union = (x2 - x1) * (y2 - y1) + (bx2 - bx1) * (by2 - by1) - inter
                if union > 0 and inter / union > 0.7:
                    duplicate = True
                    break
            if duplicate:
                continue
            kept_boxes.append([x1, y1, x2, y2])
            kept_conf.append(scores[i])
            out.append(
                PrivacyRegion(
                    kind,
                    (x1 / width, y1 / height, x2 / width, y2 / height),
                    confidence=round(scores[i], 4),
                    method=method,
                )
            )
        return out

    def _cascades(self):
        if self._face is not None or self._cascade_error:
            return self._face, self._upper
        try:
            import cv2

            face_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            upper_path = cv2.data.haarcascades + "haarcascade_upperbody.xml"
            self._face = cv2.CascadeClassifier(face_path)
            self._upper = cv2.CascadeClassifier(upper_path)
            if self._face.empty() and self._upper.empty():
                self._cascade_error = "OpenCV Haar 级联为空"
        except Exception as exc:
            self._cascade_error = f"{type(exc).__name__}: {exc}"
        return self._face, self._upper

    def _detect_faces(self, rgb, width: int, height: int) -> list[PrivacyRegion]:
        face, _ = self._cascades()
        if face is None or face.empty():
            return []
        import cv2
        import numpy as np

        rgb = np.asarray(rgb)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        # Haar false positives on desk clutter are common: require a face to be
        # at least 8% of the frame edge (>= ~58 px at 720p), use stricter
        # neighbour voting, and reject boxes that are not roughly face-shaped.
        min_size = max(24, int(self.cfg.privacy.min_face_size), int(min(width, height) * 0.08))
        boxes = face.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=6, minSize=(min_size, min_size)
        )
        regions: list[PrivacyRegion] = []
        for (x, y, w, h) in boxes:
            if h == 0 or w == 0:
                continue
            aspect = w / float(h)
            if not 0.70 <= aspect <= 1.40:
                continue
            regions.append(
                PrivacyRegion(
                    "face",
                    (x / width, y / height, (x + w) / width, (y + h) / height),
                    confidence=None,
                    method="haar_frontalface",
                )
            )
        return regions

    def _detect_people(self, rgb, width: int, height: int) -> list[PrivacyRegion]:
        """HOG 全身行人检测；OpenCV 默认行人 SVM 是真实本地模型。"""
        import cv2

        hog = cv2.HOGDescriptor()
        import numpy as np

        hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        boxes, weights = hog.detectMultiScale(
            cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR),
            winStride=(8, 8),
            padding=(8, 8),
            scale=1.05,
        )
        out: list[PrivacyRegion] = []
        for idx, (x, y, w, h) in enumerate(boxes):
            confidence = None
            try:
                confidence = float(weights[idx]) if len(weights) > idx else None
            except (TypeError, ValueError):
                confidence = None
            out.append(
                PrivacyRegion(
                    "person",
                    (x / width, y / height, (x + w) / width, (y + h) / height),
                    confidence=round(confidence, 4) if confidence is not None else None,
                    method="hog_people",
                )
            )
        return out

    def _detect_screens(self, rgb, width: int, height: int) -> list[PrivacyRegion]:
        """明亮、低饱和、近矩形的电子屏幕候选；保守遮黑。"""
        import cv2
        import numpy as np

        rgb = np.asarray(rgb)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        mask = (
            (v >= int(self.cfg.privacy.screen_brightness * 255))
            & (s <= 0.22 * 255)
        ).astype(np.uint8) * 255
        kernel = np.ones((5, 5), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        out: list[PrivacyRegion] = []
        frame_area = float(width * height)
        for contour in contours:
            area = float(cv2.contourArea(contour))
            ratio = area / frame_area
            if ratio < self.cfg.privacy.screen_min_area_ratio or ratio > self.cfg.privacy.screen_max_area_ratio:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            if w < 18 or h < 18:
                continue
            aspect = w / max(h, 1)
            if not (0.4 <= aspect <= 2.5):
                continue
            fill = area / max(1.0, float(w * h))
            if fill < 0.72:
                continue
            out.append(
                PrivacyRegion(
                    "screen",
                    (x / width, y / height, (x + w) / width, (y + h) / height),
                    confidence=round(min(1.0, fill), 3),
                    method="bright_rectangle_heuristic",
                )
            )
        return out

    def _apply_masks(
        self,
        image: Image.Image,
        regions: list[PrivacyRegion],
        static_masks: list[list[float]],
    ) -> Image.Image:
        redacted = image.copy()
        draw = ImageDraw.Draw(redacted)
        w, h = redacted.size
        pad = max(0.0, float(self.cfg.privacy.mask_padding))
        for rect in static_masks:
            if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                continue
            x1, y1, x2, y2 = [float(v) for v in rect]
            draw.rectangle(
                (max(0, int(x1 * w)), max(0, int(y1 * h)), min(w, int(x2 * w)), min(h, int(y2 * h))),
                fill=(0, 0, 0),
            )
        for region in regions:
            x1, y1, x2, y2 = region.bbox_norm
            draw.rectangle(
                (
                    max(0, int((x1 - pad) * w)),
                    max(0, int((y1 - pad) * h)),
                    min(w, int((x2 + pad) * w)),
                    min(h, int((y2 + pad) * h)),
                ),
                fill=(0, 0, 0),
            )
        return redacted

    def process(self, image: Image.Image, *, source_kind: str = "esp32") -> PrivacyResult:
        started = time.perf_counter()
        cfg = self.cfg.privacy
        rgb = image.convert("RGB")
        width, height = rgb.size
        regions: list[PrivacyRegion] = []
        methods: list[str] = []
        errors: list[str] = []
        if not cfg.enabled:
            return PrivacyResult(
                passed=False, image=rgb, methods=["disabled"], status="disabled",
                error="隐私处理被禁用", elapsed_ms=0,
            )
        # v8：隐私门对所有合法来源生效。`sources` 仅保留为配置/展示提示，
        # 不能再让 upload/android/replay 静默绕过检测。
        in_scope = bool(cfg.enabled)
        static_masks = list(getattr(self.cfg.capture, "privacy_masks", []) or []) if source_kind == "esp32" else []
        if in_scope:
            yolo_used = False
            if cfg.use_yolo:
                try:
                    yolo_regions = self._detect_yolo(rgb, width, height)
                    if self._yolo is not None:
                        regions.extend(yolo_regions)
                        methods.append("yolo_privacy")
                        yolo_used = True
                except Exception as exc:
                    errors.append(f"yolo:{type(exc).__name__}: {exc}")
            # YOLO 已覆盖 person；不再叠 Haar 人脸，避免把桌面物体误判成脸。
            if not yolo_used and cfg.detect_faces:
                try:
                    regions.extend(self._detect_faces(rgb, width, height))
                    methods.append("haar_frontalface")
                except Exception as exc:
                    errors.append(f"face:{type(exc).__name__}: {exc}")
            if not yolo_used:
                if cfg.detect_people:
                    try:
                        regions.extend(self._detect_people(rgb, width, height))
                        methods.append("hog_people")
                    except Exception as exc:
                        errors.append(f"person:{type(exc).__name__}: {exc}")
                if cfg.detect_screens:
                    try:
                        regions.extend(self._detect_screens(rgb, width, height))
                        methods.append("screen_heuristic")
                    except Exception as exc:
                        errors.append(f"screen:{type(exc).__name__}: {exc}")
        redacted = self._apply_masks(rgb, regions, static_masks)
        elapsed = int((time.perf_counter() - started) * 1000)
        failed = bool(errors) and cfg.fail_closed
        return PrivacyResult(
            passed=not failed,
            image=redacted,
            regions=regions,
            methods=methods + (["static_masks"] if static_masks else []),
            elapsed_ms=elapsed,
            error="；".join(errors) if errors else None,
            status="failed" if failed else "passed",
        )

    def verify_enhanced(self, image: Image.Image, *, source_kind: str = "esp32") -> PrivacyResult:
        """超分/增强后再次执行隐私门；增强图也必须通过。"""
        return self.process(image, source_kind=source_kind)
