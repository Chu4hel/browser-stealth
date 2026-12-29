"""Тесты регистрации cleanup-функций и хуков завершения."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest

from browser_stealth import lifecycle


@pytest.fixture
def isolated_callbacks() -> Iterator[None]:
    """Сохраняет и восстанавливает глобальный список cleanup-колбэков."""
    saved = list(lifecycle._callbacks)
    lifecycle._callbacks.clear()
    try:
        yield
    finally:
        lifecycle._callbacks.clear()
        lifecycle._callbacks.extend(saved)


def test_register_returns_function_and_deduplicates(isolated_callbacks: None) -> None:
    """register_cleanup возвращает функцию и не дублирует её в списке."""

    def cleanup() -> None:
        pass

    registered = lifecycle.register_cleanup(cleanup)
    lifecycle.register_cleanup(cleanup)

    assert registered is cleanup
    assert lifecycle._callbacks.count(cleanup) == 1


def test_unregister_cleanup_reports_membership(isolated_callbacks: None) -> None:
    """unregister_cleanup удаляет функцию и сообщает, была ли она зарегистрирована."""

    def cleanup() -> None:
        pass

    lifecycle.register_cleanup(cleanup)

    assert lifecycle.unregister_cleanup(cleanup) is True
    assert lifecycle.unregister_cleanup(cleanup) is False


def test_run_cleanups_executes_in_lifo_order_and_survives_errors(
    isolated_callbacks: None,
) -> None:
    """Очистки вызываются в обратном порядке, ошибка одной не прерывает остальные."""
    calls: list[str] = []

    def first() -> None:
        calls.append("first")

    def broken() -> None:
        calls.append("broken")
        raise RuntimeError("boom")

    def last() -> None:
        calls.append("last")

    lifecycle.register_cleanup(first)
    lifecycle.register_cleanup(broken)
    lifecycle.register_cleanup(last)

    lifecycle._run_cleanups()

    assert calls == ["last", "broken", "first"]
    assert lifecycle._callbacks == []


def test_run_cleanups_executes_async_callback_without_running_loop(
    isolated_callbacks: None,
) -> None:
    """Асинхронная очистка выполняется через asyncio.run, если цикл не запущен."""
    calls: list[str] = []

    async def cleanup() -> None:
        await asyncio.sleep(0)
        calls.append("async")

    lifecycle.register_cleanup(cleanup)

    lifecycle._run_cleanups()

    assert calls == ["async"]
    assert lifecycle._callbacks == []


@pytest.mark.asyncio
async def test_run_cleanups_schedules_async_callback_with_running_loop(
    isolated_callbacks: None,
) -> None:
    """При запущенном цикле асинхронная очистка ставится задачей и выполняется."""
    calls: list[str] = []

    async def cleanup() -> None:
        calls.append("async")

    lifecycle.register_cleanup(cleanup)

    lifecycle._run_cleanups()
    await asyncio.sleep(0.01)

    assert calls == ["async"]
    assert lifecycle._callbacks == []


def test_patch_windows_asyncio_transport_cleanup_is_idempotent() -> None:
    """Повторный вызов патча не поднимает исключений."""
    lifecycle.patch_windows_asyncio_transport_cleanup()
    lifecycle.patch_windows_asyncio_transport_cleanup()
