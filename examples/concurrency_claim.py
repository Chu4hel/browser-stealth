"""Ручной claim, heartbeat и ACK без сетевой обработки."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth.concurrency import Job, PersistentTaskQueue


async def main() -> None:
    with TemporaryDirectory() as tmp_dir:
        queue = PersistentTaskQueue(Path(tmp_dir) / "jobs.db")
        processed: list[str] = []

        def process(payload: dict[str, object]) -> None:
            processed.append(str(payload["url"]))

        try:
            await queue.enqueue(Job(payload={"url": "https://example.com"}, priority=10))
            claim = await queue.claim()
            if claim is None:
                return
            try:
                if not await queue.heartbeat(claim):
                    return
                process(claim.job.payload)
                if not await queue.ack(claim):
                    return
            except Exception as exc:
                await queue.nack(claim, str(exc))

            assert processed == ["https://example.com"]
            assert await queue.size() == 0
        finally:
            await queue.close()


asyncio.run(main())
