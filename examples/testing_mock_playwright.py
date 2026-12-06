"""Офлайн-работа с моком Playwright Page."""

import asyncio

from browser_stealth.testing import MockPlaywrightPage


async def main() -> None:
    page = MockPlaywrightPage("<div class='item'>Данные</div>")
    text = await page.locator(".item").inner_text()
    assert text == "Данные"
    print(text)


asyncio.run(main())
