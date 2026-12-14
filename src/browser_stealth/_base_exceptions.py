"""Базовое исключение ``BrowserStealthError`` и общие инфраструктурные ошибки."""

from __future__ import annotations

from collections.abc import Iterable

from browser_stealth.errors import (
    CapabilityOperation,
    CapabilityReport,
    ErrorKind,
    JSONValue,
    SafeCause,
)
from browser_stealth.redaction import safe_message as _safe_message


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


class ChangeObservationError(BrowserStealthError):
    """Исключение, возникающее при неудачном наблюдении за результатом действия.

    Поднимается :func:`browser_stealth.expect.change`, когда вкладка не
    поддерживает ``evaluate``, наблюдатель не установился или страница стала
    недоступна во время слежения.
    """

    CODE: str = "change_observation_error"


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


class ProxyError(BrowserStealthError):
    """Некорректный или недоступный proxy."""

    CODE: str = "proxy_error"
    KIND: ErrorKind = "proxy"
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


__all__ = [
    "BrowserCancelledError",
    "BrowserStealthError",
    "ChangeObservationError",
    "InspectionError",
    "OptionalDependencyError",
    "ProxyError",
    "QueueError",
    "StorageError",
    "UnsupportedBrowserFlagError",
]
