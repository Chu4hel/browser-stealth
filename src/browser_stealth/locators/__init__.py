"""Единый слой типизированных локаторов, разрешителя и vision-контракта."""

from browser_stealth.locators.models import (
    CandidateDescription,
    CandidateKind,
    DocumentRef,
    ElementRef,
    FrameRef,
    FrameSpec,
    LocatorSpec,
    LocatorState,
    PixelSpace,
    RequestedDescriptor,
    ResolutionMetadata,
    ResolvedElement,
    StrategyKind,
    VisionMatch,
    VisionMatchSource,
    VisualQuery,
)
from browser_stealth.locators.resolver import ElementResolver, ResolvedTarget
from browser_stealth.locators.vision import (
    DEFAULT_VISION_CONFIDENCE_THRESHOLD,
    VisionProvider,
)

__all__ = [
    "DEFAULT_VISION_CONFIDENCE_THRESHOLD",
    "CandidateDescription",
    "CandidateKind",
    "DocumentRef",
    "ElementRef",
    "ElementResolver",
    "FrameRef",
    "FrameSpec",
    "LocatorSpec",
    "LocatorState",
    "PixelSpace",
    "RequestedDescriptor",
    "ResolutionMetadata",
    "ResolvedElement",
    "ResolvedTarget",
    "StrategyKind",
    "VisionMatch",
    "VisionMatchSource",
    "VisionProvider",
    "VisualQuery",
]
