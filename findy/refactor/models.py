"""Structured Vision Result schema for the v8 chain.

The model is intentionally permissive about *what* is in the image, but strict
about the contract: background first, then observations with bbox,
confidence, identification_status and uncertainty_reason.  It never contains
an Object ID or a Track ID.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VISION_PROMPT_VERSION = "findy_desk_vision_v2.1"

IdentificationStatus = Literal["identified", "unknown", "uncertain"]


class BackgroundObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = ""
    color: str = "unknown"
    material: str = "unknown"
    texture: str = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class VisionDetection(BaseModel):
    """One candidate object observed in a frame.

    ``observation_candidate_id`` is local to the model response.  It is not an
    Object ID and must not be used as one.
    """

    model_config = ConfigDict(extra="forbid")

    observation_candidate_id: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=120)
    description: str = ""
    appearance_features: dict[str, Any] = Field(default_factory=dict)
    bbox: list[float] = Field(min_length=4, max_length=4)
    confidence: float = Field(..., ge=0.0, le=1.0)
    identification_status: IdentificationStatus = "identified"
    uncertainty_reason: str = ""

    @field_validator("bbox")
    @classmethod
    def _bbox_is_valid(cls, value: list[float]) -> list[float]:
        if len(value) != 4:
            raise ValueError("bbox 必须为 4 个数字")
        x1, y1, x2, y2 = [float(v) for v in value]
        if not all(0.0 <= v <= 1.0 for v in (x1, y1, x2, y2)):
            raise ValueError("bbox 必须在 0–1 归一化坐标内")
        if x2 <= x1 or y2 <= y1:
            raise ValueError("bbox 必须满足 x2>x1 且 y2>y1")
        return [x1, y1, x2, y2]


class VisionResultV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    background: BackgroundObservation = Field(default_factory=BackgroundObservation)
    detections: list[VisionDetection] = Field(default_factory=list)
    uncertainty: Literal["low", "medium", "high"] = "high"
    evidence_level: Literal["direct_visual", "weak_inference", "unknown"] = "unknown"

    @model_validator(mode="after")
    def _dedupe_candidate_ids(self) -> "VisionResultV2":
        seen: set[str] = set()
        for detection in self.detections:
            key = detection.observation_candidate_id
            if key in seen:
                raise ValueError(f"observation_candidate_id 重复: {key}")
            seen.add(key)
        return self


def validate_vision_payload(payload: Any) -> tuple[VisionResultV2 | None, list[str]]:
    """Validate a raw model payload without inventing defaults."""

    if not isinstance(payload, dict):
        return None, ["响应根节点必须是 JSON object"]
    try:
        return VisionResultV2.model_validate(payload), []
    except Exception as exc:  # pydantic ValidationError, keep a stable shape
        errors = getattr(exc, "errors", lambda: [])()
        messages = []
        for item in errors:
            loc = ".".join(str(v) for v in item.get("loc", ()))
            messages.append(f"{loc}: {item.get('msg', 'invalid')}")
        return None, messages or [f"{type(exc).__name__}: {exc}"]
