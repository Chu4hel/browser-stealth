"""Шина событий WebDriver BiDi."""

from __future__ import annotations

import asyncio
import inspect
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from browser_stealth.logging import get_logger as setup_logger

logger = setup_logger(__name__)

EventHandler = Callable[[dict[str, object]], Awaitable[None] | None]


class BiDiEventBus:
    """Реестр и диспетчер обработчиков событий WebDriver BiDi."""

    def __init__(self) -> None:
        """Инициализирует пустую шину событий."""
        self._listeners: dict[str, list[EventHandler]] = defaultdict(list)
        self._tasks: set[asyncio.Task[Any]] = set()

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
            except Exception as exc:
                self._log_error(event_name, exc, format_error)
                continue
            if inspect.isawaitable(result):
                try:
                    task: asyncio.Task[Any] = asyncio.ensure_future(result)
                except RuntimeError:
                    self._log_error(
                        event_name,
                        RuntimeError("Нет активного event loop для async-обработчика"),
                        format_error,
                    )
                    continue
                self._tasks.add(task)

                def _on_task_done(
                    completed: asyncio.Task[Any],
                    name: str = event_name,
                    fmt: Callable[[object], str] | None = format_error,
                ) -> None:
                    self._finish_task(completed, name, fmt)

                task.add_done_callback(_on_task_done)

    def _finish_task(
        self,
        task: asyncio.Task[Any],
        event_name: str,
        format_error: Callable[[object], str] | None,
    ) -> None:
        """Убирает завершённую задачу и логирует её ошибку.

        Args:
            task: Завершённая задача обработчика.
            event_name: Имя события для диагностики.
            format_error: Функция безопасного форматирования ошибок.
        """
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            self._log_error(event_name, exc, format_error)

    @staticmethod
    def _log_error(
        event_name: str,
        exc: BaseException,
        format_error: Callable[[object], str] | None,
    ) -> None:
        """Записывает ошибку обработчика без прерывания доставки события.

        Args:
            event_name: Имя события для диагностики.
            exc: Исключение обработчика.
            format_error: Функция безопасного форматирования ошибок.
        """
        error_text = format_error(exc) if format_error is not None else str(exc)
        logger.debug(
            "Ошибка в обработчике события BiDi '%s': %s",
            event_name,
            error_text,
        )


__all__ = ["BiDiEventBus", "EventHandler"]
