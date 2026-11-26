"""Session-scoped очистка ресурсов."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeAlias

from browser_stealth.logging import get_logger
from browser_stealth.redaction import safe_message

logger = get_logger(__name__)

Cleanup: TypeAlias = Callable[[], Awaitable[None] | None]


def once(cleanup: Cleanup) -> Cleanup:
    """Оборачивает cleanup так, чтобы он выполнялся не более одного раза."""
    called = False

    async def wrapped() -> None:
        nonlocal called
        if called:
            return
        called = True
        result = cleanup()
        if inspect.isawaitable(result):
            await result

    return wrapped


@dataclass(frozen=True, slots=True)
class _Resource:
    label: str
    cleanup: Cleanup


class ResourceScope:
    """LIFO-очередь ресурсов сессии."""

    def __init__(self) -> None:
        self._resources: list[_Resource] = []

    def defer(self, label: str, cleanup: Cleanup) -> None:
        """Регистрирует ресурс для обратного освобождения."""
        self._resources.append(_Resource(label=label, cleanup=once(cleanup)))

    async def cleanup(self, errors: list[str]) -> None:
        """Освобождает все ресурсы, продолжая работу после ошибок."""
        while self._resources:
            resource = self._resources.pop()
            try:
                result = resource.cleanup()
                if inspect.isawaitable(result):
                    await result
            except BaseException as exc:
                message = f"{resource.label}: {safe_message(exc)}"
                errors.append(message)
                logger.warning("Ошибка очистки ресурса %s: %s", resource.label, safe_message(exc))


__all__ = ["Cleanup", "ResourceScope", "once"]
