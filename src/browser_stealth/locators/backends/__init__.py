"""Адаптеры бэкендов для слоя локаторов."""

from browser_stealth.locators.backends.nodriver import NodriverLocatorBackend
from browser_stealth.locators.backends.playwright import PlaywrightLocatorBackend
from browser_stealth.locators.backends.protocol import (
    DocumentIdentity,
    DocumentPoint,
    FrameLocalPoint,
    HitTestOutcome,
    LocatorBackend,
    ProbeMatch,
    ProbeResult,
    ScreenshotInfo,
    TopLevelPoint,
    ViewportRect,
)
from browser_stealth.locators.backends.session import resolve_backend

__all__ = [
    "DocumentIdentity",
    "DocumentPoint",
    "FrameLocalPoint",
    "HitTestOutcome",
    "LocatorBackend",
    "NodriverLocatorBackend",
    "PlaywrightLocatorBackend",
    "ProbeMatch",
    "ProbeResult",
    "ScreenshotInfo",
    "TopLevelPoint",
    "ViewportRect",
    "resolve_backend",
]
