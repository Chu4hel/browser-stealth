"""Session-scoped очистка ресурсов."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeAlias

from browser_stealth.errors import CleanupIssue
from browser_stealth.logging import get_logger

logger = get_logger(__name__)

Cleanup: TypeAlias = Callable[[], Awaitable[None] | None]


def _is_async_cleanup(cleanup: Cleanup) -> bool:
    return inspect.iscoroutinefunction(cleanup) or inspect.iscoroutinefunction(
        type(cleanup).__call__
    )


async def _invoke_cleanup(cleanup: Cleanup) -> None:
    if _is_async_cleanup(cleanup):
        result = cleanup()
    else:
        result = await asyncio.to_thread(cleanup)
    if inspect.isawaitable(result):
        await result


def once(cleanup: Cleanup) -> Cleanup:
    """Оборачивает cleanup так, чтобы он выполнялся не более одного раза.

    Args:
        cleanup: Синхронная или асинхронная функция очистки.

    Returns:
        Идемпотентная асинхронная обёртка над функцией очистки.
    """
    called = False

    async def wrapped() -> None:
        nonlocal called
        if called:
            return
        called = True
        await _invoke_cleanup(cleanup)

    return wrapped


def _consume_task_result(task: asyncio.Task[None]) -> None:
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


class CleanupRunner:
    """Выполняет очистку в пределах одного монотонного дедлайна."""

    def __init__(self, timeout: float | None) -> None:
        self._deadline = None if timeout is None else time.monotonic() + timeout
        self._issues: list[CleanupIssue] = []
        self.errors: list[str] = []
        self.timed_out = False
        self.cancelled = False

    @property
    def issues(self) -> tuple[CleanupIssue, ...]:
        """Возвращает структурированные ошибки очистки."""
        return tuple(self._issues)

    @property
    def has_timeout(self) -> bool:
        """Проверяет, ограничена ли очистка дедлайном."""
        return self._deadline is not None

    @property
    def cleanup_complete(self) -> bool:
        """Проверяет отсутствие таймаута и отмены очистки."""
        return not self.timed_out and not self.cancelled

    def _remaining_time(self) -> float | None:
        if self._deadline is None:
            return None
        return self._deadline - time.monotonic()

    def _record(self, label: str, exc: Exception, *, code: str = "cleanup_failed") -> str:
        message = f"{type(exc).__name__}: ошибка очистки {label}"
        self._issues.append(
            CleanupIssue(
                label=label,
                code=code,
                message=message,
                error_type=type(exc).__name__,
            )
        )
        self.errors.append(f"{label}: {message}")
        return message

    async def run(self, label: str, cleanup: Cleanup) -> None:
        """Выполняет одну очистку, сохраняя обычные ошибки для диагностики.

        Args:
            label: Имя ресурса в диагностике.
            cleanup: Синхронный или асинхронный обработчик освобождения.

        Raises:
            asyncio.CancelledError: Если очистка или вызывающая задача отменены.
        """
        if self.timed_out or self.cancelled:
            return
        remaining = self._remaining_time()
        if remaining is not None and remaining <= 0:
            self.timed_out = True
            exc = TimeoutError()
            error = self._record(label, exc, code="cleanup_timeout")
            logger.warning("Возможная утечка ресурса %s: %s", label, error)
            return
        invocation = asyncio.create_task(_invoke_cleanup(cleanup))
        try:
            done, _ = await asyncio.wait((invocation,), timeout=remaining)
        except asyncio.CancelledError:
            self.cancelled = True
            invocation.cancel()
            invocation.add_done_callback(_consume_task_result)
            raise
        if not done:
            self.timed_out = True
            invocation.cancel()
            invocation.add_done_callback(_consume_task_result)
            exc = TimeoutError()
            error = self._record(label, exc, code="cleanup_timeout")
            logger.warning("Возможная утечка ресурса %s: %s", label, error)
            return
        try:
            invocation.result()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        except Exception as exc:
            error = self._record(label, exc)
            logger.warning("Ошибка очистки ресурса %s: %s", label, error)


@dataclass(frozen=True, slots=True)
class _Resource:
    label: str
    cleanup: Cleanup


class ResourceScope:
    """LIFO-очередь ресурсов сессии."""

    def __init__(self) -> None:
        self._resources: list[_Resource] = []

    def defer(self, label: str, cleanup: Cleanup) -> None:
        """Регистрирует ресурс для обратного освобождения.

        Args:
            label: Имя ресурса для логирования и диагностики.
            cleanup: Синхронная или асинхронная функция освобождения.
        """
        self._resources.append(_Resource(label=label, cleanup=once(cleanup)))

    async def cleanup(
        self,
        errors: list[str],
        *,
        runner: CleanupRunner | None = None,
    ) -> CleanupRunner:
        """Освобождает ресурсы в LIFO-порядке в пределах общего дедлайна.

        Args:
            errors: Список для добавления безопасных строк ошибок.
            runner: Готовый обработчик очистки или общий дедлайн.

        Returns:
            Использованный обработчик со структурированной диагностикой.
        """
        active_runner = runner if runner is not None else CleanupRunner(timeout=None)
        error_offset = len(active_runner.errors)
        try:
            while self._resources and active_runner.cleanup_complete:
                resource = self._resources.pop()
                await active_runner.run(resource.label, resource.cleanup)
        finally:
            errors.extend(active_runner.errors[error_offset:])
        return active_runner


__all__ = ["Cleanup", "CleanupRunner", "ResourceScope", "once"]
