"""Проверка одной итерации reaper на локальных идентификаторах воркеров."""

import asyncio
import time

from browser_stealth.concurrency import IdleBrowserReaper, IdleReaperConfig


async def main() -> None:
    workers = ["profile-a"]

    async def close_browser(profile: str) -> None:
        workers.remove(profile)

    async with IdleBrowserReaper(
        close_worker_fn=close_browser,
        is_worker_busy_fn=lambda profile: False,
        get_active_workers_fn=lambda: list(workers),
        get_last_used_fn=lambda profile: time.time() - 3600.0,
        config=IdleReaperConfig(
            idle_timeout_seconds=1.0,
            scale_to_zero_seconds=2.0,
            check_interval_seconds=60.0,
        ),
    ) as reaper:
        assert await reaper.reap() == 1

    assert workers == []


asyncio.run(main())
