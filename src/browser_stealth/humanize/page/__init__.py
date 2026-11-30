"""Безопасные взаимодействия с элементами и содержимым страницы."""

from .overlays import (
    DEFAULT_BACKDROP_SELECTORS,
    DEFAULT_OVERLAY_CLOSE_SELECTORS,
    DEFAULT_OVERLAY_CLOSE_TEXTS,
    OverlayDismissResult,
    OverlayPolicy,
    async_dismiss_overlays,
    dismiss_overlays,
)
from .ready import PageReadyResult, wait_for_page_ready

__all__ = [
    "DEFAULT_BACKDROP_SELECTORS",
    "DEFAULT_OVERLAY_CLOSE_SELECTORS",
    "DEFAULT_OVERLAY_CLOSE_TEXTS",
    "OverlayDismissResult",
    "OverlayPolicy",
    "PageReadyResult",
    "async_dismiss_overlays",
    "dismiss_overlays",
    "wait_for_page_ready",
]
