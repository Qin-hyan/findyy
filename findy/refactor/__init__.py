"""Findy v8 architecture.

This package is deliberately independent from the legacy OWLv2/DINOv2
pipeline.  The legacy modules remain only as a compatibility projection for
old API consumers; no module in this package imports them.
"""

from .models import VISION_PROMPT_VERSION, VisionResultV2, validate_vision_payload

__all__ = [
    "VISION_PROMPT_VERSION",
    "VisionResultV2",
    "validate_vision_payload",
]
