"""Unit-тесты ограниченной очистки ресурсов сессии."""

from __future__ import annotations

import asyncio
import threading

import pytest

from browser_stealth.session._resources import CleanupRunner, ResourceScope, once


@pytest.mark.asyncio
async def test_runner_dispatches_sync_and_async_cleanup() -> None:
    loop_thread = threading.get_ident()
    sync_threads: list[int] = []
    async_threads: list[int] = []

    def sync_cleanup() -> None:
        sync_threads.append(threading.get_ident())

    async def async_cleanup() -> None:
        async_threads.append(threading.get_ident())

    runner = CleanupRunner(timeout=None)
    await runner.run("sync", sync_cleanup)
    await runner.run("async", async_cleanup)

    assert sync_threads[0] != loop_thread
    assert async_threads == [loop_thread]
    assert not runner.has_timeout
    assert runner.cleanup_complete
    assert runner.issues == ()
    assert runner.errors == []


@pytest.mark.asyncio
async def test_runner_records_safe_errors_and_continues() -> None:
    calls: list[str] = []

    async def failing_cleanup() -> None:
        calls.append("failing")
        raise RuntimeError("password=hunter2")

    def successful_cleanup() -> None:
        calls.append("successful")

    runner = CleanupRunner(timeout=None)
    await runner.run("broken", failing_cleanup)
    await runner.run("working", successful_cleanup)

    assert calls == ["failing", "successful"]
    assert runner.cleanup_complete
    assert len(runner.issues) == 1
    issue = runner.issues[0]
    assert issue.label == "broken"
    assert issue.code == "cleanup_failed"
    assert issue.error_type == "RuntimeError"
    assert issue.retryable is False
    assert "hunter2" not in issue.message
    assert runner.errors == [f"broken: {issue.message}"]


@pytest.mark.asyncio
async def test_handler_timeout_is_an_error_not_a_deadline() -> None:
    calls: list[str] = []

    async def timeout_cleanup() -> None:
        calls.append("timeout")
        raise TimeoutError("backend cleanup failed")

    def later_cleanup() -> None:
        calls.append("later")

    runner = CleanupRunner(timeout=1.0)
    await runner.run("timeout", timeout_cleanup)
    await runner.run("later", later_cleanup)

    assert calls == ["timeout", "later"]
    assert not runner.timed_out
    assert runner.cleanup_complete
    assert runner.issues[0].code == "cleanup_failed"


@pytest.mark.asyncio
async def test_resource_scope_is_lifo_and_returns_runner() -> None:
    calls: list[str] = []

    def first_cleanup() -> None:
        calls.append("first")

    async def failing_cleanup() -> None:
        calls.append("second")
        raise ValueError("cleanup failed")

    def third_cleanup() -> None:
        calls.append("third")

    scope = ResourceScope()
    scope.defer("first", first_cleanup)
    scope.defer("second", failing_cleanup)
    scope.defer("third", third_cleanup)
    errors: list[str] = []

    runner = await scope.cleanup(errors)

    assert calls == ["third", "second", "first"]
    assert isinstance(runner, CleanupRunner)
    assert runner.cleanup_complete
    assert [issue.label for issue in runner.issues] == ["second"]
    assert errors == list(runner.errors)


@pytest.mark.asyncio
async def test_hung_cleanup_consumes_shared_deadline() -> None:
    started = asyncio.Event()
    later_calls: list[str] = []

    async def hung_cleanup() -> None:
        started.set()
        await asyncio.Event().wait()

    def later_cleanup() -> None:
        later_calls.append("later")

    scope = ResourceScope()
    scope.defer("later", later_cleanup)
    scope.defer("hung", hung_cleanup)
    runner = CleanupRunner(timeout=0.05)
    errors: list[str] = []

    result = await scope.cleanup(errors, runner=runner)

    assert started.is_set()
    assert result is runner
    assert runner.has_timeout
    assert runner.timed_out
    assert not runner.cleanup_complete
    assert later_calls == []
    assert len(runner.issues) == 1
    issue = runner.issues[0]
    assert issue.label == "hung"
    assert issue.code == "cleanup_timeout"
    assert issue.error_type == "TimeoutError"
    assert errors == list(runner.errors)

    await runner.run("after_timeout", later_cleanup)
    assert later_calls == []


@pytest.mark.asyncio
async def test_cancellation_propagates_and_stops_runner() -> None:
    started = asyncio.Event()
    later_calls: list[str] = []

    async def cancellable_cleanup() -> None:
        started.set()
        await asyncio.Event().wait()

    runner = CleanupRunner(timeout=None)
    task = asyncio.create_task(runner.run("cancelled", cancellable_cleanup))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert runner.cancelled
    assert not runner.timed_out
    assert not runner.cleanup_complete
    assert runner.issues == ()
    assert runner.errors == []

    await runner.run("after_cancel", lambda: later_calls.append("later"))
    assert later_calls == []


@pytest.mark.asyncio
async def test_once_is_idempotent_for_concurrent_calls() -> None:
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def cleanup() -> None:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()

    wrapped = once(cleanup)
    tasks = [asyncio.create_task(wrapped()) for _ in range(5)]
    await started.wait()
    release.set()
    await asyncio.gather(*tasks)

    assert calls == 1
