"""Исключения управляемой браузерной сессии и профилей."""

from __future__ import annotations

from browser_stealth._base_exceptions import BrowserStealthError
from browser_stealth.errors import (
    CapabilityOperation,
    CapabilityReport,
    ErrorKind,
    SafeCause,
)


class BrowserSessionError(BrowserStealthError):
    """Базовое исключение управляемой браузерной сессии."""

    CODE: str = "browser_session_error"
    KIND: ErrorKind = "unknown"
    RETRYABLE: bool = False


class BrowserSessionConfigurationError(BrowserSessionError):
    """Некорректная конфигурация BrowserSession."""

    CODE: str = "configuration"
    KIND: ErrorKind = "configuration"


class BrowserSessionClosedError(BrowserSessionError):
    """Операция недоступна после завершения жизненного цикла сессии."""

    CODE: str = "closed"
    KIND: ErrorKind = "closed"


class BrowserSessionTimeoutError(BrowserSessionError):
    """Операция провайдера превысила допустимое время ожидания."""

    CODE: str = "timeout"
    KIND: ErrorKind = "timeout"
    RETRYABLE: bool = True


class BrowserSessionDisconnectedError(BrowserSessionError):
    """Соединение с браузером закрыто или разорвано."""

    CODE: str = "disconnected"
    KIND: ErrorKind = "disconnected"
    RETRYABLE: bool = False


class BrowserSessionProfileError(BrowserSessionError):
    """Не удалось подготовить или безопасно использовать профиль браузера."""

    CODE: str = "profile"
    KIND: ErrorKind = "profile"


class BrowserSessionAntidetectError(BrowserSessionError):
    """Ошибка применения единого плана антидетекта к браузерной сессии."""

    CODE: str = "antidetect"
    KIND: ErrorKind = "antidetect"


class UnsupportedCapabilityError(BrowserSessionError):
    """Запрошенная операция или возможность не поддерживается."""

    CODE: str = "unsupported_capability"
    KIND: ErrorKind = "unsupported_capability"


class UnsupportedProviderCapabilityError(UnsupportedCapabilityError):
    """Провайдер не поддерживает запрошенный режим или возможность."""

    CODE: str = "unsupported_capability"
    KIND: ErrorKind = "unsupported_capability"

    def __init__(
        self,
        message: str | None = None,
        *,
        capabilities: CapabilityReport | None = None,
        operation: CapabilityOperation | None = None,
        code: str | None = None,
        kind: ErrorKind | None = None,
        retryable: bool | None = None,
        safe_message: str | None = None,
        cause: SafeCause | None = None,
    ) -> None:
        """Создаёт ошибку с необязательным отчётом о возможности провайдера.

        Args:
            message: Сообщение об ошибке в прежнем позиционном формате.
            capabilities: Отчёт о запрошенной возможности.
            operation: Операция, которую не поддерживает провайдер.
            code: Пользовательский код ошибки.
            kind: Пользовательская категория ошибки.
            retryable: Пользовательский признак повторяемости.
            safe_message: Явное безопасное сообщение вместо ``message``.
            cause: Безопасное описание первопричины.
        """
        args = () if message is None else (message,)
        super().__init__(
            *args,
            code=code,
            kind=kind,
            retryable=retryable,
            safe_message=safe_message,
            cause=cause,
            operation=operation,
            capabilities=capabilities,
        )


class ProfileLeaseLostError(BrowserSessionProfileError):
    """Утерян lease/блокировка профиля."""

    CODE: str = "profile_lease_lost"
    KIND: ErrorKind = "profile"
    RETRYABLE: bool = False


__all__ = [
    "BrowserSessionAntidetectError",
    "BrowserSessionClosedError",
    "BrowserSessionConfigurationError",
    "BrowserSessionDisconnectedError",
    "BrowserSessionError",
    "BrowserSessionProfileError",
    "BrowserSessionTimeoutError",
    "ProfileLeaseLostError",
    "UnsupportedCapabilityError",
    "UnsupportedProviderCapabilityError",
]
