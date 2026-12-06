"""Перенос синтезированного отпечатка в конфигурацию Playwright."""

import asyncio

from playwright.async_api import async_playwright

from browser_stealth import apply_antidetect_playwright
from browser_stealth.fingerprint import FingerprintSynthesizer


async def main() -> None:
    synthesizer = FingerprintSynthesizer(mode="procedural")
    profile = synthesizer.synthesize(seed="my_stable_seed_123")
    config = profile.to_antidetect_config()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        try:
            context = await browser.new_context()
            await apply_antidetect_playwright(context, config=config)
            page = await context.new_page()
            await page.goto("data:text/html,<title>Fingerprint</title>")
            print(page is not None)
        finally:
            await browser.close()


asyncio.run(main())
