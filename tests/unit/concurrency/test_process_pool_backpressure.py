"""Тесты bounded backpressure и ownership BrowserProcessPool."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from chutils.exceptions import BulkheadLimitExceeded

from browser_stealth.concurrency.pool import BrowserProcessPool


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


class Worker:
    """Минимальный worker с наблюдаемым закрытием."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_busy_single_worker_waits_then_returns_existing_worker() -> None:
    """Занятый worker не вытесняется: второй get ждёт и получает тот же экземпляр."""
    pool = BrowserProcessPool(
        worker_factory=_factory,
        max_parallel_workers=1,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    worker = await pool.get_or_create_worker("busy")
    lock = pool.get_worker_lock("busy")
    await lock.acquire()
    waiter = asyncio.create_task(pool.get_or_create_worker("busy"))
    try:
        await _wait_until(lambda: pool._waiting == 1)
        assert not waiter.done()
        assert pool.workers["busy"] is worker
        assert worker.closed is False
    finally:
        lock.release()

    assert await asyncio.wait_for(waiter, timeout=1.0) is worker
    await pool.close_all()
    assert pool._waiting == 0


async def _factory(key: str) -> Worker:
    return Worker(key)


@pytest.mark.parametrize("max_waiting", [0, 1, 32])
@pytest.mark.asyncio
async def test_waiting_capacity_rejects_overflow_and_33rd_request(
    max_waiting: int,
) -> None:
    """max_waiting ограничивает waiters; 33-й запрос получает BulkheadLimitExceeded."""
    pool = BrowserProcessPool(
        worker_factory=_factory,
        max_parallel_workers=1,
        max_waiting=max_waiting,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    worker = await pool.get_or_create_worker("owner")
    lock = pool.get_worker_lock("owner")
    await lock.acquire()
    requests = [
        asyncio.create_task(pool.get_or_create_worker(f"waiter-{index}")) for index in range(33)
    ]

    def rejected_count() -> int:
        return sum(
            1
            for request in requests
            if request.done() and not request.cancelled() and request.exception() is not None
        )

    try:
        await _wait_until(lambda: rejected_count() == 33 - max_waiting)
        assert pool._waiting == max_waiting
        assert all(not request.done() for request in requests[:max_waiting])
        assert all(request.done() for request in requests[max_waiting:])
        assert len(pool.workers) == 1
        assert pool.workers["owner"] is worker
        assert worker.closed is False
    finally:
        lock.release()
        for request in requests:
            if not request.done():
                request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
        await pool.close_all()

    results = await asyncio.gather(*requests, return_exceptions=True)
    rejected_results = [result for result in results if isinstance(result, BulkheadLimitExceeded)]
    assert len(rejected_results) == 33 - max_waiting
    assert all(isinstance(exc, BulkheadLimitExceeded) for exc in rejected_results)
    assert pool._waiting == 0
    assert len(pool.workers) <= 1


@pytest.mark.asyncio
async def test_acquire_timeout_removes_waiter_and_preserves_capacity() -> None:
    """Таймаут ожидания не оставляет waiter и после освобождения слота создаёт worker."""
    pool = BrowserProcessPool(
        worker_factory=_factory,
        max_parallel_workers=1,
        max_waiting=1,
        acquire_timeout=0.02,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    worker = await pool.get_or_create_worker("owner")
    lock = pool.get_worker_lock("owner")
    await lock.acquire()
    try:
        with pytest.raises(BulkheadLimitExceeded, match="Таймаут"):
            await pool.get_or_create_worker("late")
        assert pool._waiting == 0
        assert pool.workers == {"owner": worker}
    finally:
        lock.release()
        await pool.close_all()


@pytest.mark.asyncio
async def test_concurrent_factory_calls_for_same_key_are_coalesced() -> None:
    """Один создаваемый key запускает factory один раз и обслуживает всех waiters."""
    started = asyncio.Event()
    finish = asyncio.Event()
    calls = 0

    async def factory(key: str) -> Worker:
        nonlocal calls
        calls += 1
        started.set()
        await finish.wait()
        return Worker(key)

    pool = BrowserProcessPool(
        worker_factory=factory,
        max_parallel_workers=1,
        max_waiting=32,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    requests = [asyncio.create_task(pool.get_or_create_worker("same")) for _ in range(8)]
    try:
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await _wait_until(lambda: pool._waiting == 7)
        assert calls == 1
        finish.set()
        workers = await asyncio.wait_for(asyncio.gather(*requests), timeout=1.0)
    finally:
        finish.set()
        await pool.close_all()
        await asyncio.gather(*requests, return_exceptions=True)

    assert calls == 1
    assert all(worker is workers[0] for worker in workers)
    assert pool._waiting == 0


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_cancel_shared_factory() -> None:
    """Отмена waiter, ожидающего чужую factory, не отменяет общий creating-task."""
    started = asyncio.Event()
    finish = asyncio.Event()
    cancelled = asyncio.Event()
    calls = 0

    async def factory(key: str) -> Worker:
        nonlocal calls
        calls += 1
        started.set()
        try:
            await finish.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return Worker(key)

    pool = BrowserProcessPool(
        worker_factory=factory,
        max_parallel_workers=1,
        max_waiting=1,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    owner_request = asyncio.create_task(pool.get_or_create_worker("same"))
    try:
        await asyncio.wait_for(started.wait(), timeout=1.0)
        waiter = asyncio.create_task(pool.get_or_create_worker("same"))
        await _wait_until(lambda: pool._waiting == 1)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert pool._waiting == 0
        assert cancelled.is_set() is False
        assert pool._creating["same"].cancelled() is False

        finish.set()
        owner = await asyncio.wait_for(owner_request, timeout=1.0)
        assert owner.key == "same"
        assert calls == 1
    finally:
        finish.set()
        await pool.close_all()
        await asyncio.gather(owner_request, return_exceptions=True)

    assert cancelled.is_set() is False


@pytest.mark.asyncio
async def test_failed_factory_releases_slot_for_next_request() -> None:
    """Исключение factory удаляет creating, освобождает слот и не кэширует ошибку."""
    attempts = 0
    fail = True

    async def factory(key: str) -> Worker:
        nonlocal attempts
        attempts += 1
        if fail:
            raise RuntimeError("factory failed")
        return Worker(key)

    pool = BrowserProcessPool(
        worker_factory=factory,
        max_parallel_workers=1,
        max_waiting=1,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    try:
        with pytest.raises(RuntimeError, match="factory failed"):
            await pool.get_or_create_worker("retry")
        assert pool._creating == {}
        assert pool._workers == {}
        assert pool._waiting == 0

        fail = False
        worker = await asyncio.wait_for(pool.get_or_create_worker("retry"), timeout=1.0)
        assert worker.key == "retry"
        assert attempts == 2
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_close_all_closes_idle_workers_and_rejects_new_creation() -> None:
    """close_all закрывает свободных workers, но занятый остаётся живым до явного закрытия."""
    closed: list[str] = []

    async def closer(worker: Worker) -> None:
        closed.append(worker.key)
        worker.closed = True

    pool = BrowserProcessPool(
        worker_factory=_factory,
        worker_closer=closer,
        max_parallel_workers=1,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    busy = await pool.get_or_create_worker("busy")
    lock = pool.get_worker_lock("busy")
    await lock.acquire()
    await asyncio.wait_for(pool.close_all(), timeout=1.0)
    assert closed == []
    assert busy.closed is False
    assert pool.workers == {"busy": busy}
    assert pool.is_worker_busy("busy")
    with pytest.raises(BulkheadLimitExceeded):
        await pool.get_or_create_worker("new")

    lock.release()
    assert await pool.close_worker("busy")
    await pool.close_all()
    assert closed == ["busy"]
    assert busy.closed is True
    assert pool.workers == {}


@pytest.mark.asyncio
async def test_close_all_during_creation_does_not_oversubscribe() -> None:
    """Закрытие во время factory отменяет создание и не оставляет лишний worker."""
    started = asyncio.Event()
    finish = asyncio.Event()
    cancelled = asyncio.Event()

    async def factory(key: str) -> Worker:
        started.set()
        try:
            await finish.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return Worker(key)

    pool = BrowserProcessPool(
        worker_factory=factory,
        max_parallel_workers=1,
        max_waiting=1,
        idle_timeout_seconds=0,
        scale_to_zero_seconds=0,
    )
    request = asyncio.create_task(pool.get_or_create_worker("creating"))
    waiter = asyncio.create_task(pool.get_or_create_worker("waiting"))
    try:
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await _wait_until(lambda: pool._waiting == 1)
        await asyncio.wait_for(pool.close_all(), timeout=1.0)
        assert cancelled.is_set()
        assert pool._creating == {}
        assert pool._workers == {}
        assert pool._waiting == 0
        with pytest.raises(BulkheadLimitExceeded):
            await pool.get_or_create_worker("after-close")
    finally:
        finish.set()
        results = await asyncio.gather(request, waiter, return_exceptions=True)
        assert any(
            isinstance(result, (asyncio.CancelledError, BulkheadLimitExceeded))
            for result in results
        )
