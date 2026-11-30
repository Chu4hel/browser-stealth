"""Обработка заданий WorkerPool без сети и браузера."""

import asyncio

from browser_stealth.concurrency import (
    DomainRateLimiter,
    InMemoryTaskQueue,
    Job,
    WorkerPool,
)


async def main() -> None:
    queue = InMemoryTaskQueue()
    processed: list[str] = []

    async def handle(task: Job[str]) -> None:
        processed.append(task.payload)

    await queue.enqueue(Job(payload="first"))
    await queue.enqueue(Job(payload="second"))
    pool = WorkerPool(
        queue=queue,
        handler=handle,
        limiter=DomainRateLimiter(default_delay=0.0),
        max_workers=2,
        retry_backoff=0.0,
    )
    await pool.run_until_complete()

    assert sorted(processed) == ["first", "second"]
    assert pool.completed_count == 2
    assert pool.failed_count == 0


asyncio.run(main())
