"""Шина событий WebDriver BiDi."""

from __future__ import annotations

import inspect
from collections import defaultdict
from collections.abc import Awaitable, Callable

from browser_stealth.logging import get_logger as setup_logger

logger = setup_logger(__name__)

EventHandler = Callable[[dict[str, object]], Awaitable[None] | None]


class BiDiEventBus:
    """Реестр и диспетчер обработчиков событий WebDriver BiDi."""

    def __init__(self) -> None:
        """Инициализирует пустую шину событий."""
        self._listeners: dict[str, list[EventHandler]] = defaultdict(list)

    def on(self, event_name: str, handler: EventHandler) -> None:
        """Регистрирует обработчик события WebDriver BiDi.

        Args:
            event_name: Имя события или ``*`` для подписки на все события.
            handler: Синхронный или асинхронный обработчик параметров события.
        """
        self._listeners[event_name].append(handler)

    def off(self, event_name: str, handler: EventHandler) -> None:
        """Удаляет первую регистрацию обработчика события.

        Если обработчик не зарегистрирован, вызов ничего не делает.

        Args:
            event_name: Имя события, для которого зарегистрирован обработчик.
            handler: Удаляемый обработчик.
        """
        listeners = self._listeners.get(event_name)
        if listeners and handler in listeners:
            listeners.remove(handler)

    async def emit(
        self,
        event_name: str,
        params: dict[str, object],
        *,
        format_error: Callable[[object], str] | None = None,
    ) -> None:
        """Вызывает подписчиков конкретного события и wildcard ``*``.

        Ошибки отдельных обработчиков фиксируются в отладочном логе и не
        прерывают доставку остальным подписчикам.

        Args:
            event_name: Имя события WebDriver BiDi.
            params: Параметры события.
            format_error: Опциональная функция безопасного форматирования ошибок.
        """
        handlers = list(self._listeners.get(event_name, [])) + list(self._listeners.get("*", []))
        for handler in handlers:
            try:
                result = handler(params)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                error_text = format_error(exc) if format_error is not None else str(exc)
                logger.debug(
                    "Ошибка в обработчике события BiDi '%s': %s",
                    event_name,
                    error_text,
                )


__all__ = ["BiDiEventBus", "EventHandler"]
