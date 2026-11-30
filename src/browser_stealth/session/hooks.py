"""Lifecycle-hooks управляемой браузерной сессии."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from browser_stealth.session.models import (
    BrowserSessionState,
    NavigationRequest,
    ResourceOwnership,
)


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """Решение route guard."""

    allowed: bool
    reason: str | None = None

    @classmethod
    def allow(cls) -> RouteDecision:
        """Разрешает навигацию.

        Returns:
            Экземпляр ``RouteDecision`` с разрешением навигации.
        """
        return cls(allowed=True)

    @classmethod
    def deny(cls, reason: str = "Навигация запрещена route guard") -> RouteDecision:
        """Запрещает навигацию.

        Args:
            reason: Причина запрета навигации.

        Returns:
            Экземпляр ``RouteDecision`` с отказом в навигации.
        """
        return cls(allowed=False, reason=reason)


@dataclass(frozen=True, slots=True)
class BrowserSessionEvent:
    """Событие lifecycle сессии."""

    kind: str
    sequence: int
    state: BrowserSessionState
    message: str | None = None
    url: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class CleanupContext:
    """Контекст пользоваческого cleanup hook."""

    phase: Literal["rollback", "close", "detach"]
    provider: str
    ownership: ResourceOwnership | None
    error_type: str | None = None


@dataclass(frozen=True, slots=True)
class HookToken:
    """Токен зарегистрированного hook."""

    value: int
    kind: Literal["route_guard", "observer", "cleanup"]


RouteGuard: TypeAlias = Callable[[NavigationRequest], Awaitable[RouteDecision]]
Observer: TypeAlias = Callable[[BrowserSessionEvent], Awaitable[None]]
CleanupHook: TypeAlias = Callable[[CleanupContext], Awaitable[None]]


__all__ = [
    "BrowserSessionEvent",
    "CleanupContext",
    "CleanupHook",
    "HookToken",
    "Observer",
    "RouteDecision",
    "RouteGuard",
]
