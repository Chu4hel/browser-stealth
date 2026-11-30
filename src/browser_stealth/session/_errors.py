"""Безопасный перевод ошибок браузерных backend в контракт сессии."""

from __future__ import annotations

import asyncio
import re
from typing import NoReturn

from browser_stealth.errors import CapabilityOperation, ErrorKind, SafeCause
from browser_stealth.exceptions import (
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    BrowserSessionTimeoutError,
    BrowserStealthError,
)

_SAFE_BACKEND_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
_SAFE_BIDI_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_. -]{0,63}\Z")
_BIDI_COMMAND_POLICY: dict[str, tuple[ErrorKind, bool]] = {
    "invalid argument": ("configuration", False),
    "session not created": ("configuration", False),
    "unsupported operation": ("unsupported_capability", False),
    "unknown command": ("unsupported_capability", False),
    "invalid session id": ("disconnected", False),
    "no such session": ("disconnected", False),
    "no such browsing context": ("disconnected", False),
    "no such frame": ("protocol", False),
    "no such node": ("protocol", False),
    "no such element": ("protocol", False),
    "no such handle": ("protocol", False),
    "no such script": ("protocol", False),
    "no such preload script": ("protocol", False),
    "no such network request": ("protocol", False),
    "timeout": ("timeout", True),
    "operation timed out": ("timeout", True),
}

_CLOSED_TYPE_NAMES = frozenset(
    {
        "TargetClosed",
        "TargetClosedError",
        "ConnectionClosed",
        "ConnectionClosedError",
    }
)
_CLOSED_MARKERS = frozenset(
    {
        "targetclosed",
        "target_closed",
        "targetclosederror",
        "target_closed_error",
        "connectionclosed",
        "connection_closed",
        "connectionclosederror",
        "connection_closed_error",
    }
)


def translate_backend_error(
    exc: BaseException,
    *,
    provider: str,
    operation: CapabilityOperation,
) -> BrowserStealthError:
    """Переводит backend-исключение в безопасную ошибку управляемой сессии.

    Классификация использует только классы, их имена и явные атрибуты ``code``,
    ``error_code``, ``name`` и ``closed``. Текст сообщения не участвует в
    классификации: неподдерживаемые или незнакомые ошибки остаются ``unknown``.

    Args:
        exc: Исходное исключение backend.
        provider: Имя провайдера для различения ошибок Playwright.
        operation: Операция, во время которой возникла ошибка.

    Returns:
        Исходная ошибка browser-stealth без изменений либо безопасная обёртка.

    Raises:
        asyncio.CancelledError: Если операция отменена; исключение возвращается без изменений.
    """
    if isinstance(exc, BrowserStealthError):
        return exc
    if isinstance(exc, asyncio.CancelledError):
        raise exc

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or _has_type_name(
        exc, "TimeoutError", "TimeoutException", "BiDiTimeoutError"
    ):
        return _wrap(BrowserSessionTimeoutError, exc, operation)

    if isinstance(exc, ConnectionError) or _has_type_name(
        exc, "ConnectionClosed", "InvalidSessionIdException", "BiDiConnectionError"
    ):
        return _wrap(BrowserSessionDisconnectedError, exc, operation)

    if _has_closed_type_name(exc) or (
        _is_playwright_error(exc, provider) and _has_closed_marker(exc)
    ):
        return _wrap(BrowserSessionDisconnectedError, exc, operation)

    if _has_type_name(exc, "BiDiSessionError", "BiDiProtocolError"):
        code = "bidi_session" if _has_type_name(exc, "BiDiSessionError") else "bidi_protocol"
        return _wrap(BrowserSessionError, exc, operation, code=code, kind="protocol")

    if _has_type_name(exc, "BiDiCommandError"):
        kind, retryable = _bidi_command_policy(exc)
        return _wrap(
            BrowserSessionError,
            exc,
            operation,
            code=_bidi_command_code(exc),
            kind=kind,
            retryable=retryable,
        )

    return _wrap(
        BrowserSessionError,
        exc,
        operation,
        code=BrowserSessionError.CODE,
        kind="unknown",
        retryable=False,
    )


def raise_backend_error(
    exc: BaseException,
    *,
    provider: str,
    operation: CapabilityOperation,
) -> NoReturn:
    """Переводит и поднимает ошибку, сохраняя оригинал только в ``__cause__``.

    Args:
        exc: Исходное исключение backend.
        provider: Имя провайдера.
        operation: Операция, завершившаяся ошибкой.

    Returns:
        Не возвращается: всегда выбрасывает исключение.

    Raises:
        BrowserStealthError: Безопасная обёртка backend-ошибки.
        asyncio.CancelledError: Исходное исключение отмены без оборачивания.
    """
    translated = translate_backend_error(exc, provider=provider, operation=operation)
    if translated is exc:
        raise exc
    raise translated from exc


def _wrap(
    error_type: type[BrowserSessionError],
    exc: BaseException,
    operation: CapabilityOperation,
    *,
    code: str | None = None,
    kind: ErrorKind | None = None,
    retryable: bool | None = None,
) -> BrowserSessionError:
    """Создаёт обёртку и отдельное безопасное представление первопричины."""
    message = f"{type(exc).__name__}: ошибка backend при операции {operation}"
    translated = error_type(
        message,
        code=code,
        kind=kind,
        retryable=retryable,
        operation=operation,
    )
    translated.cause = SafeCause(
        code=_backend_code(exc),
        kind=translated.kind,
        retryable=translated.retryable,
        message=message,
        operation=operation,
        error_type=type(exc).__name__,
    )
    return translated


def _has_type_name(exc: BaseException, *names: str) -> bool:
    """Проверяет имя исключения и его базовых классов без импорта backend."""
    return any(base.__name__ in names for base in type(exc).__mro__)


def _has_closed_type_name(exc: BaseException) -> bool:
    """Распознаёт закрытие по имени класса без анализа сообщения."""
    return any(
        base.__name__ in _CLOSED_TYPE_NAMES
        or base.__name__.endswith(("TargetClosedError", "ConnectionClosedError"))
        for base in type(exc).__mro__
    )


def _is_playwright_error(exc: BaseException, provider: str) -> bool:
    """Определяет ошибку Playwright по модулю или имени класса."""
    if any(base.__module__.startswith("playwright.") for base in type(exc).__mro__):
        return True
    return provider == "playwright" and _has_type_name(exc, "Error")


def _has_closed_marker(exc: BaseException) -> bool:
    """Проверяет только явные признаки закрытия ошибки Playwright."""
    for attribute in ("code", "name"):
        value = _string_attribute(exc, attribute)
        if value is not None:
            normalized = value.casefold().replace("-", "_").replace(" ", "_")
            if normalized in _CLOSED_MARKERS:
                return True
    return _attribute(exc, "closed") is True or _attribute(exc, "is_closed") is True


def _bidi_command_policy(exc: BaseException) -> tuple[ErrorKind, bool]:
    """Определяет категорию и retry-политику по явному коду команды BiDi."""
    error_code = _string_attribute(exc, "error_code")
    if error_code is None:
        return "unknown", False
    return _BIDI_COMMAND_POLICY.get(error_code.casefold(), ("unknown", False))


def _bidi_command_code(exc: BaseException) -> str:
    """Строит стабильный код команды BiDi из безопасного ``error_code``."""
    error_code = _string_attribute(exc, "error_code")
    if error_code is None or _SAFE_BIDI_CODE.fullmatch(error_code) is None:
        return "bidi_command_failed"
    normalized = error_code.casefold().replace("-", "_").replace(".", "_")
    normalized = "_".join(normalized.split())
    return f"bidi_command_{normalized}" if normalized else "bidi_command_failed"


def _backend_code(exc: BaseException) -> str:
    """Возвращает безопасный backend-код или имя класса исключения."""
    for attribute in ("code", "error_code"):
        value = _string_attribute(exc, attribute)
        if value is not None and _SAFE_BACKEND_CODE.fullmatch(value) is not None:
            return value
    return type(exc).__name__


def _string_attribute(exc: BaseException, name: str) -> str | None:
    """Безопасно читает строковый атрибут исключения."""
    value = _attribute(exc, name)
    return value if isinstance(value, str) and value else None


def _attribute(exc: BaseException, name: str) -> object:
    """Читает явный атрибут, не позволяя свойству backend сломать перевод."""
    try:
        return getattr(exc, name, None)
    except Exception:
        return None


__all__ = ["raise_backend_error", "translate_backend_error"]
