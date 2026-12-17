"""Совместимый legacy-API очереди без сетевой обработки."""

import asyncio

from browser_stealth.concurrency import InMemoryTaskQueue, ScrapingTask


async def main() -> None:
    queue = InMemoryTaskQueue()
    await queue.push(ScrapingTask(url="https://example.com/1", priority=10))
    task = await queue.pop()
    if task is not None:
        await queue.complete(task)
    assert await queue.size() == 0


asyncio.run(main())
