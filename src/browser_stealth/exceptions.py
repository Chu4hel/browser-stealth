"""Исключения библиотеки browser-stealth."""

from __future__ import annotations

from browser_stealth._base_exceptions import (
    BrowserCancelledError,
    BrowserStealthError,
    ChangeObservationError,
    InspectionError,
    OptionalDependencyError,
    ProxyError,
    QueueError,
    StorageError,
    UnsupportedBrowserFlagError,
)
from browser_stealth._locator_exceptions import (
    AmbiguousElementError,
    ClickInterceptedError,
    ElementNotFoundError,
    ElementObscuredError,
    ElementTimeoutError,
    LocatorError,
    StaleTargetError,
)
from browser_stealth._session_exceptions import (
    BrowserSessionAntidetectError,
    BrowserSessionClosedError,
    BrowserSessionConfigurationError,
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    BrowserSessionProfileError,
    BrowserSessionTimeoutError,
    ProfileLeaseLostError,
    UnsupportedCapabilityError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.errors import ErrorKind


class NavigationDeniedError(BrowserSessionError):
    """Навигация запрещена route guard."""

    CODE: str = "navigation_denied"
    KIND: ErrorKind = "navigation"


class NavigationTimeoutError(BrowserSessionTimeoutError):
    """Таймаут навигации."""

    CODE: str = "navigation_timeout"
    KIND: ErrorKind = "timeout"
    RETRYABLE: bool = True


def is_retryable_error(exc: BaseException) -> bool:
    """Определяет политику повтора по классу ошибки без анализа текста.

    Args:
        exc: Возникшее исключение.

    Returns:
        ``True``, если операцию можно безопасно повторить, иначе ``False``.
    """
    import asyncio

    if isinstance(exc, asyncio.CancelledError):
        return False
    if isinstance(exc, BrowserStealthError):
        return exc.retryable
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    return False


__all__ = [
    "AmbiguousElementError",
    "BrowserCancelledError",
    "BrowserSessionAntidetectError",
    "BrowserSessionClosedError",
    "BrowserSessionConfigurationError",
    "BrowserSessionDisconnectedError",
    "BrowserSessionError",
    "BrowserSessionProfileError",
    "BrowserSessionTimeoutError",
    "BrowserStealthError",
    "ChangeObservationError",
    "ClickInterceptedError",
    "ElementNotFoundError",
    "ElementObscuredError",
    "ElementTimeoutError",
    "InspectionError",
    "LocatorError",
    "NavigationDeniedError",
    "NavigationTimeoutError",
    "OptionalDependencyError",
    "ProfileLeaseLostError",
    "ProxyError",
    "QueueError",
    "StaleTargetError",
    "StorageError",
    "UnsupportedBrowserFlagError",
    "UnsupportedCapabilityError",
    "UnsupportedProviderCapabilityError",
    "is_retryable_error",
]
