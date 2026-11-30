"""Пул браузеров nodriver с user_data_dir по имени профиля."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth import launch_nodriver
from browser_stealth.concurrency import BrowserProcessPool


async def close_browser(browser: object) -> None:
    """Останавливает браузер перед освобождением слота пула."""
    await browser.stop()


async def use_profile(profile: str) -> None:
    """Открывает отдельный браузер для профиля."""
    async with TemporaryDirectory() as tmp_dir:
        pool = BrowserProcessPool(
            worker_factory=lambda name: launch_nodriver(
                user_data_dir=Path(tmp_dir) / name,
                headless=False,
            ),
            worker_closer=close_browser,
            max_parallel_workers=2,
            max_waiting=32,
            acquire_timeout=None,
            idle_timeout_seconds=120,
            scale_to_zero_seconds=300,
        )
        try:
            async with pool.get_worker_lock(profile):
                browser = await pool.get_or_create_worker(profile)
                page = await browser.get("data:text/html,<title>Worker</title>")
                print(await page.evaluate("document.title"))
        finally:
            await pool.close_all()


asyncio.run(use_profile("profile-a"))
