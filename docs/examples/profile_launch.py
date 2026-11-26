"""Запуск nodriver из разрешённого user-data-dir без поля BrowserProfile.path."""

import asyncio
from pathlib import Path

from browser_stealth import launch_nodriver, resolve_profile_dir


async def main() -> None:
    profile = resolve_profile_dir(Path.home() / ".browser-stealth" / "profile-a")
    async with launch_nodriver(user_data_dir=profile, headless=False) as browser:
        page = await browser.get("data:text/html,<title>Profile</title>")
        print(await page.evaluate("document.title"))


asyncio.run(main())
