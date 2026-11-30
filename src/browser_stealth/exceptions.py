"""Исключения библиотеки browser-stealth."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from browser_stealth._click_types import ClickResult
from browser_stealth.errors import (
    CapabilityOperation,
    CapabilityReport,
    ErrorKind,
    JSONValue,
    SafeCause,
)
from browser_stealth.redaction import safe_message as _safe_message

if TYPE_CHECKING:
    from browser_stealth.locators.models import CandidateDescription


class BrowserStealthError(Exception):
    """Базовое исключение с безопасным структурированным контрактом.

    Позиционные аргументы совместимы с :class:`Exception`, но их текстовое
    представление редактируется до попадания в сообщение и диагностику.
    Сырые исключения backend передаются только через ``__cause__``; для
    сериализации предназначен :class:`browser_stealth.errors.SafeCause`.

    Attributes:
        code: Стабильный машинно-читаемый код ошибки.
        kind: Категория ошибки из безопасного контракта.
        retryable: Можно ли повторить операцию без изменения состояния.
        message: Безопасное текстовое сообщение.
        cause: Безопасное представление первопричины, если оно известно.
        operation: Операция управляемой сессии, во время которой возникла ошибка.
        capabilities: Отчёт о неподдерживаемой возможности провайдера.
    """

    CODE: str = "browser_stealth_error"
    KIND: ErrorKind = "unknown"
    RETRYABLE: bool = False

    def __init__(
        self,
        *args: object,
        code: str | None = None,
        kind: ErrorKind | None = None,
        retryable: bool | None = None,
        safe_message: str | None = None,
        cause: SafeCause | None = None,
        operation: CapabilityOperation | None = None,
        capabilities: CapabilityReport | None = None,
    ) -> None:
        """Создаёт ошибку, сохраняя совместимость позиционных сообщений.

        Args:
            *args: Позиционные аргументы в том же виде, что у ``Exception``.
            code: Код ошибки; по умолчанию берётся ``CODE`` класса.
            kind: Категория ошибки; по умолчанию берётся ``KIND`` класса.
            retryable: Признак повторяемости; по умолчанию берётся ``RETRYABLE``.
            safe_message: Явное безопасное сообщение вместо позиционных аргументов.
            cause: Безопасное описание первопричины.
            operation: Операция, завершившаяся ошибкой.
            capabilities: Отчёт о поддержке операции провайдером.
        """
        self.code = self.CODE if code is None else code
        self.kind = self.KIND if kind is None else kind
        self.retryable = self.RETRYABLE if retryable is None else retryable
        self.cause = cause
        self.operation = operation
        self.capabilities = capabilities

        if safe_message is not None:
            message = _safe_message(safe_message)
        elif len(args) == 1:
            message = _safe_message(args[0])
        elif args and all(isinstance(arg, str) for arg in args):
            message = _safe_message(str(args))
        elif args:
            message = _safe_message(args)
        else:
            message = ""
        self.message = message
        if not args and safe_message is None:
            super().__init__()
        elif len(args) > 1 and all(isinstance(arg, str) for arg in args) and message == str(args):
            super().__init__(*args)
        else:
            super().__init__(message)

    @property
    def safe_message(self) -> str:
        """Безопасное сообщение об ошибке без сырых backend-данных."""
        return self.message

    def to_dict(self) -> dict[str, JSONValue]:
        """Возвращает безопасную диагностику без сырых backend-исключений.

        Returns:
            Словарь схемы версии 1 с необязательными ``cause`` и ``capabilities``.
        """
        payload: dict[str, JSONValue] = {
            "schema_version": 1,
            "code": self.code,
            "kind": self.kind,
            "retryable": self.retryable,
            "message": self.message,
            "operation": self.operation,
        }
        if self.cause is not None:
            payload["cause"] = self.cause.model_dump(mode="json")
        if self.capabilities is not None:
            payload["capabilities"] = self.capabilities.model_dump(mode="json")
        return payload


class LocatorError(BrowserStealthError):
    """Базовое исключение слоя локаторов и разрешения элементов."""

    CODE: str = "invalid_locator"
    KIND: ErrorKind = "locator"


class ElementNotFoundError(LocatorError, RuntimeError):
    """Элемент или frame не найдены (совместимо с legacy RuntimeError)."""

    CODE: str = "element_not_found"
    KIND: ErrorKind = "locator"


class AmbiguousElementError(LocatorError):
    """По заданному локатору найдено более одного подходящего кандидата."""

    CODE: str = "ambiguous_element"
    KIND: ErrorKind = "locator"

    def __init__(
        self,
        *args: object,
        candidate_count: int = 0,
        candidates: Iterable[CandidateDescription] = (),
        code: str | None = None,
        kind: ErrorKind | None = None,
        retryable: bool | None = None,
        safe_message: str | None = None,
        cause: SafeCause | None = None,
        operation: CapabilityOperation | None = None,
        capabilities: CapabilityReport | None = None,
    ) -> None:
        """Создаёт ошибку неоднозначности с безопасным списком кандидатов."""
        self.candidate_count = candidate_count
        self.candidates = tuple(candidates)
        if not args and safe_message is None:
            safe_message = f"Найдено несколько подходящих элементов ({candidate_count})"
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

    def to_dict(self) -> dict[str, JSONValue]:
        """Добавляет candidate_count и безопасных candidates к диагностике.

        Returns:
            Словарь с диагностической информацией об ошибке и кандидатах.
        """
        payload = super().to_dict()
        payload["candidate_count"] = self.candidate_count
        payload["candidates"] = [item.model_dump(mode="json") for item in self.candidates]
        return payload


class StaleTargetError(LocatorError):
    """Цель устарела из-за навигации, смены документа или отсоединения от DOM."""

    CODE: str = "stale_target"
    KIND: ErrorKind = "stale"


class ElementObscuredError(LocatorError):
    """Элемент перекрыт другим элементом и недоступен для физического взаимодействия."""

    CODE: str = "element_obscured"
    KIND: ErrorKind = "obscured"


class ClickInterceptedError(ElementObscuredError):
    """Физический клик заблокирован результатом hit-test."""

    def __init__(self, result: ClickResult) -> None:
        """Создаёт ошибку с безопасным диагностическим результатом."""
        self.result = result
        reason = f", reason={result.reason}" if result.reason else ""
        super().__init__(
            f"Клик заблокирован hit-test: status={result.status}{reason}, "
            f"координаты=({result.x}, {result.y}).",
            operation="action",
        )


class UnsupportedBrowserFlagError(BrowserStealthError):
    """Исключение, возникающее при передаче неподдерживаемых флагов Chromium.

    Такие флаги вызывают системный инфобар, демаскируют автоматизацию
    и нарушают геометрию viewport.

    Attributes:
        flags: Аргументы запуска, которые были признаны неподдерживаемыми.
    """

    def __init__(
        self,
        flags: Iterable[str] = (),
        *,
        message: str | None = None,
    ) -> None:
        """Инициализирует исключение неподдерживаемых флагов.

        Args:
            flags: Аргументы запуска, которые были признаны неподдерживаемыми.
            message: Пользовательское сообщение об ошибке.
        """
        self.flags = tuple(flags)
        if message is None:
            listed = ", ".join(self.flags) or "<неизвестно>"
            message = (
                f"Обнаружены неподдерживаемые аргументы Chromium: {listed}. "
                "Такие флаги показывают системный инфобар, демаскируют автоматизацию "
                "и нарушают геометрию viewport. Удалите их из browser_args: скрытие "
                "автоматизации уже реализовано через CDP-инъекции browser-stealth."
            )
        super().__init__(message)


class InspectionError(BrowserStealthError):
    """Исключение, возникающее при неудачном чтении состояния страницы.

    Поднимается функциями :mod:`browser_stealth.inspect`, когда вкладка
    недоступна, CDP-вызов завершился ошибкой или вернул неожиданный формат.
    """


class OptionalDependencyError(BrowserStealthError, ImportError):
    """Исключение, возникающее при отсутствии опциональной зависимости библиотеки.

    Наследуется также от встроенного ``ImportError``, чтобы код потребителя мог
    перехватывать отсутствие опциональных пакетов привычным способом.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        dependency: str = "",
        hint: str | None = None,
    ) -> None:
        """Инициализирует исключение отсутствующей зависимости.

        Args:
            message: Сообщение об ошибке.
            dependency: Имя отсутствующей библиотеки (например, 'playwright', 'nodriver').
            hint: Подсказка по установке (например, 'pip install browser-stealth[playwright]').
        """
        self.dependency = dependency
        self.hint = hint
        if not message:
            message = f"Требуется опциональная зависимость '{dependency}'."
            if hint:
                message += f" {hint}"
        super().__init__(message)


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


class NavigationDeniedError(BrowserSessionError):
    """Навигация запрещена route guard."""

    CODE: str = "navigation_denied"
    KIND: ErrorKind = "navigation"


class NavigationTimeoutError(BrowserSessionTimeoutError):
    """Таймаут навигации."""

    CODE: str = "navigation_timeout"
    KIND: ErrorKind = "timeout"
    RETRYABLE: bool = True


class ElementTimeoutError(ElementNotFoundError):
    """Таймаут ожидания элемента."""

    CODE: str = "resolution_timeout"
    KIND: ErrorKind = "timeout"
    RETRYABLE: bool = True


class ProxyError(BrowserStealthError):
    """Некорректный или недоступный proxy."""

    CODE: str = "proxy_error"
    KIND: ErrorKind = "proxy"
    RETRYABLE: bool = False


class ProfileLeaseLostError(BrowserSessionProfileError):
    """Утерян lease/блокировка профиля."""

    CODE: str = "profile_lease_lost"
    KIND: ErrorKind = "profile"
    RETRYABLE: bool = False


class StorageError(BrowserStealthError):
    """Ошибка хранилища данных или профилей."""

    CODE: str = "storage_error"
    KIND: ErrorKind = "storage"
    RETRYABLE: bool = False


class QueueError(BrowserStealthError):
    """Ошибка очереди задач."""

    CODE: str = "queue_error"
    KIND: ErrorKind = "queue"
    RETRYABLE: bool = False


class BrowserCancelledError(BrowserStealthError):
    """Операция отменена."""

    CODE: str = "cancelled"
    KIND: ErrorKind = "cancelled"
    RETRYABLE: bool = False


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
