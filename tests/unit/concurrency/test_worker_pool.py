"""Контрактные тесты WorkerPool: sync/async, heartbeat, retry и ownership lease."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from browser_stealth.concurrency.limiter import DomainRateLimiter
from browser_stealth.concurrency.models import ClaimedJob, Job
from browser_stealth.concurrency.pool import WorkerPool
from browser_stealth.concurrency.queues import InMemoryTaskQueue, PersistentTaskQueue


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


async def _wait_for_count(
    predicate: Callable[[], int], expected: int, *, timeout: float = 2.0
) -> None:
    async with asyncio.timeout(timeout):
        while predicate() < expected:
            await asyncio.sleep(0)


class RecordingQueue(InMemoryTaskQueue):
    """Наблюдаемая InMemory-очередь с историей claim/finish и коротким lease."""

    def __init__(self, *, lease_ttl: float = 0.15) -> None:
        super().__init__(lease_ttl=lease_ttl, enable_metrics=False)
        self.claims: list[ClaimedJob[Any]] = []
        self.heartbeats: list[ClaimedJob[Any]] = []
        self.acks: list[ClaimedJob[Any]] = []
        self.nacks: list[tuple[ClaimedJob[Any], str, float | None]] = []
        self.releases: list[ClaimedJob[Any]] = []
        self.nack_started = asyncio.Event()
        self.ack_started = asyncio.Event()
        self.ack_gate = asyncio.Event()
        self.ack_gate.set()
        self.nack_gate = asyncio.Event()
        self.nack_gate.set()

    async def claim(self) -> ClaimedJob[Any] | None:
        claim = await super().claim()
        if claim is not None:
            self.claims.append(claim)
        return claim

    async def heartbeat(self, claim: ClaimedJob[Any]) -> bool:
        self.heartbeats.append(claim)
        return await super().heartbeat(claim)

    async def ack(self, claim: ClaimedJob[Any]) -> bool:
        self.acks.append(claim)
        self.ack_started.set()
        await self.ack_gate.wait()
        return await super().ack(claim)

    async def nack(self, claim: ClaimedJob[Any], error: str, retry_at: float | None = None) -> bool:
        self.nacks.append((claim, error, retry_at))
        self.nack_started.set()
        await self.nack_gate.wait()
        return await super().nack(claim, error, retry_at=retry_at)

    async def release(self, claim: ClaimedJob[Any], retry_at: float | None = None) -> bool:
        self.releases.append(claim)
        return await super().release(claim, retry_at=retry_at)


@pytest.mark.parametrize("handler_kind", ["async", "sync"])
@pytest.mark.asyncio
async def test_worker_pool_completes_async_and_sync_handlers(
    handler_kind: str,
) -> None:
    """Оба вида handler получают Job и успешный ack увеличивает completed ровно один раз."""
    queue = RecordingQueue()
    received: list[Job[Any]] = []
    main_thread = threading.get_ident()
    handler_threads: list[int] = []

    if handler_kind == "async":

        async def handler(job: Job[Any]) -> None:
            received.append(job)
            handler_threads.append(threading.get_ident())
    else:

        def handler(job: Job[Any]) -> None:
            received.append(job)
            handler_threads.append(threading.get_ident())

    job = Job(payload={"kind": "custom", "value": 42}, job_id=handler_kind)
    assert await queue.enqueue(job)
    pool = WorkerPool(queue, handler, max_workers=1, retry_backoff=0.0)
    try:
        await pool.start()
        await _wait_for_count(lambda: pool.completed_count, 1)
    finally:
        await pool.stop()

    assert received == [job]
    assert len(queue.acks) == 1
    assert queue.acks[0].attempt == 1
    assert pool.completed_count == 1
    assert pool.failed_count == 0
    assert queue.nacks == []
    assert queue.releases == []
    if handler_kind == "sync":
        assert handler_threads[0] != main_thread
    else:
        assert handler_threads[0] == main_thread


@pytest.mark.asyncio
async def test_worker_pool_heartbeat_keeps_long_handler_lease_alive() -> None:
    """Heartbeat продлевает lease, пока заблокированный handler ещё выполняется."""
    queue = RecordingQueue(lease_ttl=0.06)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def handler(job: Job[Any]) -> None:
        started.set()
        await finish.wait()

    assert await queue.enqueue(Job(payload={"long": True}, job_id="long"))
    pool = WorkerPool(queue, handler, max_workers=1)
    original_heartbeat = queue.heartbeat
    heartbeats_done = asyncio.Event()

    async def observe_heartbeat(claim: ClaimedJob[Any]) -> bool:
        result = await original_heartbeat(claim)
        if len(queue.heartbeats) >= 3:
            heartbeats_done.set()
        return result

    queue.heartbeat = observe_heartbeat  # type: ignore[method-assign]
    try:
        await pool.start()
        await asyncio.wait_for(started.wait(), timeout=1.0)
        first = queue.claims[0]
        await asyncio.wait_for(heartbeats_done.wait(), timeout=1.0)
        assert len(queue.claims) == 1
        assert await queue.size() == 1
        assert queue.heartbeats[-1] is first
        assert pool.completed_count == 0

        finish.set()
        await _wait_for_count(lambda: pool.completed_count, 1)
    finally:
        finish.set()
        await pool.stop()

    assert len(queue.claims) == 1
    assert len(queue.acks) == 1
    assert len(queue.heartbeats) >= 3
    assert pool.failed_count == 0


@pytest.mark.asyncio
async def test_worker_pool_stale_ack_does_not_increase_completed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Если lease потерян до ACK, завершение handler не считается успешным."""
    now = 100_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    queue = RecordingQueue(lease_ttl=5.0)
    handler_started = asyncio.Event()
    finish_handler = asyncio.Event()
    ack_started = asyncio.Event()
    finish_ack = asyncio.Event()
    original_ack = queue.ack

    async def delayed_ack(claim: ClaimedJob[Any]) -> bool:
        ack_started.set()
        await finish_ack.wait()
        return await original_ack(claim)

    queue.ack = delayed_ack  # type: ignore[method-assign]

    async def handler(job: Job[Any]) -> None:
        handler_started.set()
        await finish_handler.wait()

    assert await queue.enqueue(Job(payload={}, job_id="stale-ack"))
    pool = WorkerPool(queue, handler, max_workers=1)
    worker = pool._worker_loop
    loop_finished = asyncio.Event()

    async def observe_worker() -> None:
        try:
            await worker()
        finally:
            loop_finished.set()

    pool._worker_loop = observe_worker  # type: ignore[method-assign]
    try:
        await pool.start()
        await asyncio.wait_for(handler_started.wait(), timeout=1.0)
        first = queue.claims[0]

        now = first.lease.expires_at
        assert await queue.enqueue(Job(payload={}, job_id="replacement"))
        second = await queue.claim()
        assert second is not None
        assert second.attempt == 2

        finish_handler.set()
        await asyncio.wait_for(ack_started.wait(), timeout=1.0)
        finish_ack.set()
        await _wait_for_count(lambda: len(queue.acks), 1)
        # Ждём завершения handler и выхода worker loop после остановки.
        await pool.stop()
        await asyncio.wait_for(loop_finished.wait(), timeout=1.0)
        assert pool.completed_count == 0
        assert pool.failed_count == 0
        assert queue.nacks == []
        assert await queue.ack(second)
    finally:
        finish_handler.set()
        finish_ack.set()
        await pool.stop()


@pytest.mark.asyncio
async def test_worker_pool_stale_ack_keeps_replacement_processing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Просроченный ACK старого handler не завершает Job, уже захваченный другим владельцем."""
    now = 200_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    queue = RecordingQueue(lease_ttl=5.0)
    handler_started = asyncio.Event()
    finish_handler = asyncio.Event()
    ack_called = asyncio.Event()
    finish_ack = asyncio.Event()
    original_ack = queue.ack

    async def delayed_ack(claim: ClaimedJob[Any]) -> bool:
        ack_called.set()
        await finish_ack.wait()
        return await original_ack(claim)

    queue.ack = delayed_ack  # type: ignore[method-assign]

    async def handler(job: Job[Any]) -> None:
        handler_started.set()
        await finish_handler.wait()

    assert await queue.enqueue(Job(payload={}, job_id="stale-replacement"))
    pool = WorkerPool(queue, handler, max_workers=1)
    try:
        await pool.start()
        await asyncio.wait_for(handler_started.wait(), timeout=1.0)
        stale = queue.claims[0]
        now = stale.lease.expires_at
        current = await queue.claim()
        assert current is not None
        assert current.attempt == 2

        finish_handler.set()
        await asyncio.wait_for(ack_called.wait(), timeout=1.0)
        finish_ack.set()
        await _wait_for_count(lambda: len(queue.acks), 1)
        await asyncio.wait_for(queue.ack_started.wait(), timeout=1.0)
        assert pool.completed_count == 0
        assert await queue.ack(current)
    finally:
        finish_handler.set()
        finish_ack.set()
        await pool.stop()


def _require(claim: ClaimedJob[Any] | None) -> ClaimedJob[Any]:
    assert claim is not None
    return claim


@pytest.mark.asyncio
async def test_worker_pool_handler_error_nacks_with_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ошибка handler приводит к nack, положительному backoff и failed_count."""
    now = 300_000.0
    monkeypatch.setattr("browser_stealth.concurrency.pool.time.time", lambda: now)
    monkeypatch.setattr("browser_stealth.concurrency.pool.random.uniform", lambda low, high: 0.0)
    queue = RecordingQueue()
    calls = 0

    async def handler(job: Job[Any]) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("handler failed")

    assert await queue.enqueue(Job(payload={}, job_id="error", max_attempts=2))
    pool = WorkerPool(queue, handler, max_workers=1, retry_backoff=2.0)
    try:
        await pool.start()
        await _wait_for_count(lambda: pool.failed_count, 1)
    finally:
        await pool.stop()

    assert calls == 1
    assert pool.completed_count == 0
    assert len(queue.nacks) == 1
    claim, error, retry_at = queue.nacks[0]
    assert claim.attempt == 1
    assert error == "handler failed"
    assert retry_at == now + 2.0
    assert await queue.size() == 1
    assert await queue.claim() is None


@pytest.mark.asyncio
async def test_worker_pool_exhausted_retries_move_job_to_dead_letter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Повторные ошибки соблюдают max_attempts и создают ровно один DeadLetter."""
    now = 400_000.0
    monkeypatch.setattr("browser_stealth.concurrency.pool.time.time", lambda: now)
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    monkeypatch.setattr("browser_stealth.concurrency.pool.random.uniform", lambda low, high: 0.0)
    queue = RecordingQueue()
    calls = 0

    async def handler(job: Job[Any]) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("always fails")

    assert await queue.enqueue(Job(payload={}, job_id="dead", max_attempts=2))
    pool = WorkerPool(queue, handler, max_workers=1, retry_backoff=0.0)
    try:
        await pool.start()
        await _wait_for_count(lambda: pool.failed_count, 2)
        dead = list(await queue.dead_letters())
    finally:
        await pool.stop()

    assert calls == 2
    assert [claim.attempt for claim, _, _ in queue.nacks] == [1, 2]
    assert queue.nacks[1][2] == now
    assert len(dead) == 1
    assert dead[0].job.job_id == "dead"
    assert dead[0].attempts == 2
    assert dead[0].last_error == "always fails"
    assert pool.completed_count == 0
    assert pool.failed_count == 2


@pytest.mark.parametrize("queue_kind", ["memory", "persistent"])
@pytest.mark.asyncio
async def test_worker_pool_cancellation_releases_without_attempt(
    queue_kind: str, tmp_path: Path
) -> None:
    """Отмена worker во время handler освобождает lease и не делает nack/attempt."""
    queue: InMemoryTaskQueue | PersistentTaskQueue
    if queue_kind == "memory":
        queue = RecordingQueue(lease_ttl=30.0)
    else:
        queue = PersistentTaskQueue(tmp_path / "cancel.db", lease_ttl=30.0, enable_metrics=False)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def handler(job: Job[Any]) -> None:
        started.set()
        await finish.wait()

    assert await queue.enqueue(Job(payload={}, job_id="cancel", max_attempts=1))
    pool = WorkerPool(queue, handler, max_workers=1)
    try:
        await pool.start()
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await pool.stop()
        assert pool.completed_count == 0
        assert pool.failed_count == 0
    finally:
        finish.set()

    reclaimed = await queue.claim()
    assert reclaimed is not None
    assert reclaimed.job.job_id == "cancel"
    assert reclaimed.attempt == 1
    assert reclaimed.last_error is None
    assert await queue.ack(reclaimed)
    assert list(await queue.dead_letters()) == []
    if isinstance(queue, PersistentTaskQueue):
        await queue.close()


@pytest.mark.asyncio
async def test_worker_pool_limiter_slot_released_only_after_successful_acquire() -> None:
    """При отмене ожидающего semaphore WorkerPool не вызывает release чужого слота."""
    limiter = DomainRateLimiter(default_delay=0.0, max_domain_concurrency={"example.com": 1})
    url = "https://example.com/job"
    await limiter.acquire(url)
    releases = 0
    original_release = limiter.release

    def release(target: str) -> None:
        nonlocal releases
        releases += 1
        original_release(target)

    limiter.release = release  # type: ignore[method-assign]
    queue = InMemoryTaskQueue(enable_metrics=False)
    task = Job(
        payload={
            "kind": "scraping_task",
            "url": url,
            "payload": {},
            "attempts": 0,
            "last_error": None,
        },
        job_id="limited",
        max_attempts=1,
    )
    assert await queue.enqueue(task)
    handler_called = False

    async def handler(job: Job[Any]) -> None:
        nonlocal handler_called
        handler_called = True

    pool = WorkerPool(queue, handler, limiter=limiter, max_workers=1)
    release_recorded = asyncio.Event()
    original_super_release = queue.release

    async def observe_release(claim: ClaimedJob[Any], retry_at: float | None = None) -> bool:
        result = await original_super_release(claim, retry_at=retry_at)
        release_recorded.set()
        return result

    queue.release = observe_release  # type: ignore[method-assign]
    try:
        await pool.start()
        await _wait_until(
            lambda: bool(queue._records) and queue._records[task.job_id].status == "processing"
        )
        await pool.stop()
        await asyncio.wait_for(release_recorded.wait(), timeout=1.0)
    finally:
        original_release(url)

    assert handler_called is False
    assert releases == 0
    assert limiter._active_connections.get("example.com", 0) == 0


@pytest.mark.asyncio
async def test_worker_pool_cancels_handler_when_lease_is_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Heartbeat отменяет handler после потери lease и не считает попытку завершённой."""
    now = 100_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    queue = RecordingQueue(lease_ttl=0.06)
    original_heartbeat = queue.heartbeat

    async def lose_lease(claim: ClaimedJob[Any]) -> bool:
        nonlocal now
        now = claim.lease.expires_at
        return await original_heartbeat(claim)

    monkeypatch.setattr(queue, "heartbeat", lose_lease)
    started = asyncio.Event()
    finish = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(job: Job[Any]) -> None:
        started.set()
        try:
            await finish.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    assert await queue.enqueue(Job(payload={}, job_id="lost-lease", max_attempts=2))
    pool = WorkerPool(queue, handler, max_workers=1)
    try:
        await pool.start()
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.wait_for(cancelled.wait(), timeout=1.0)
        await pool.stop()
        assert pool.completed_count == 0
        assert pool.failed_count == 0
        assert queue.acks == []
        assert queue.nacks == []

        recovered = await queue.claim()
        assert recovered is not None
        assert recovered.attempt == 2
        assert recovered.last_error == "lease истёк"
        assert await queue.ack(recovered)
    finally:
        finish.set()
        await pool.stop()


@pytest.mark.asyncio
async def test_worker_pool_can_restart_and_preserves_counters() -> None:
    """Повторный start обрабатывает новые задания, не сбрасывая накопленные счётчики."""
    queue = RecordingQueue()
    received: list[str] = []

    async def handler(job: Job[Any]) -> None:
        received.append(job.job_id)

    pool = WorkerPool(queue, handler, max_workers=1, retry_backoff=0.0)
    try:
        assert await queue.enqueue(Job(payload={}, job_id="first"))
        await pool.start()
        await _wait_for_count(lambda: pool.completed_count, 1)
        await pool.stop()

        assert await queue.enqueue(Job(payload={}, job_id="second"))
        await pool.start()
        await _wait_for_count(lambda: pool.completed_count, 2)
    finally:
        await pool.stop()

    assert received == ["first", "second"]
    assert pool.completed_count == 2
    assert pool.failed_count == 0
    assert len(queue.acks) == 2
