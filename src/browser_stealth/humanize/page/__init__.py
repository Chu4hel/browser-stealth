"""Безопасные взаимодействия с элементами и содержимым страницы."""

from .captcha import CaptchaInfo, CaptchaState, CaptchaVendor, detect_captcha
from .dialogs import enable_auto_dialog_handler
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
    "CaptchaInfo",
    "CaptchaState",
    "CaptchaVendor",
    "OverlayDismissResult",
    "OverlayPolicy",
    "PageReadyResult",
    "async_dismiss_overlays",
    "detect_captcha",
    "dismiss_overlays",
    "enable_auto_dialog_handler",
    "wait_for_page_ready",
]
