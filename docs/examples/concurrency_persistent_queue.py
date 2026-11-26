"""Создание durable-очереди SQLite во временном каталоге."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth.concurrency import PersistentTaskQueue


async def main() -> None:
    with TemporaryDirectory() as tmp_dir:
        queue = PersistentTaskQueue(
            Path(tmp_dir) / "scraping_queue.db",
            lease_ttl=30.0,
            dedup_ttl=3600.0,
            max_pending=1000,
        )
        try:
            print(type(queue).__name__)
        finally:
            await queue.close()


asyncio.run(main())
