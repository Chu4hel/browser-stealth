"""Экспорт cookies/storage из Playwright и сохранение .chprofile."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright

from browser_stealth import ProfileManager


async def main() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context()
            await context.add_cookies(
                [
                    {
                        "name": "session",
                        "value": "example",
                        "url": "https://example.com/",
                    }
                ]
            )
            profile = await ProfileManager.export_from_playwright(context)

            with TemporaryDirectory() as tmp_dir:
                path = ProfileManager.save(profile, Path(tmp_dir) / "account.chprofile")
                loaded = ProfileManager.load(path)
                print(path.name, len(loaded.cookies))
        finally:
            await browser.close()


asyncio.run(main())
