"""Borrowed BiDi-сессия не завершает исходную Selenium-сессию."""

import asyncio

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

from browser_stealth.bidi import bidi_session


async def main() -> None:
    options = Options()
    options.enable_bidi = True
    driver = webdriver.Chrome(options=options)
    try:
        async with bidi_session(driver) as session:
            assert session.owns_session is False
            await session.navigate("data:text/html,<title>BiDi</title>")
            title = await session.evaluate_value("document.title")
            print(title)

        driver.get("data:text/html,<title>After BiDi</title>")
        print(driver.current_url)
    finally:
        driver.quit()


asyncio.run(main())
