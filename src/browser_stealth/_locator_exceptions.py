"""Исключения слоя локаторов, разрешения элементов и физического клика."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from browser_stealth._base_exceptions import BrowserStealthError
from browser_stealth._click_types import ClickResult
from browser_stealth.errors import (
    CapabilityOperation,
    CapabilityReport,
    ErrorKind,
    JSONValue,
    SafeCause,
)

if TYPE_CHECKING:
    from browser_stealth.locators.models import CandidateDescription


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


class ElementTimeoutError(ElementNotFoundError):
    """Таймаут ожидания элемента."""

    CODE: str = "resolution_timeout"
    KIND: ErrorKind = "timeout"
    RETRYABLE: bool = True


__all__ = [
    "AmbiguousElementError",
    "ClickInterceptedError",
    "ElementNotFoundError",
    "ElementObscuredError",
    "ElementTimeoutError",
    "LocatorError",
    "StaleTargetError",
]
