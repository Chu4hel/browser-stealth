"""Запуск nodriver с конфигурацией антидетекта."""

import asyncio

from browser_stealth import AntidetectConfig, launch_nodriver


async def main() -> None:
    config = AntidetectConfig.preset_stealth_nodriver()
    async with launch_nodriver(
        config=config,
        browser_args=["--disable-blink-features=AutomationControlled"],
        headless=False,
    ) as browser:
        page = await browser.get("data:text/html,<title>Masked</title><h1>Готово</h1>")
        print(await page.evaluate("document.title"))


asyncio.run(main())
