"""Маскировка Playwright через init script контекста до создания страницы."""

import asyncio

from playwright.async_api import async_playwright

from browser_stealth import AntidetectConfig, apply_antidetect_playwright


async def main() -> None:
    config = AntidetectConfig.preset_aggressive()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        try:
            context = await browser.new_context()
            await apply_antidetect_playwright(context, config=config)
            page = await context.new_page()
            await page.goto("data:text/html,<title>Masked</title><h1>Готово</h1>")
            print(await page.title())
        finally:
            await browser.close()


asyncio.run(main())
