"""Read-only инспекция локальной страницы nodriver."""

import asyncio

from browser_stealth import inspect, nodriver_session


async def main() -> None:
    async with nodriver_session(headless=True) as browser:
        tab = await browser.get(
            "data:text/html,<title>Логин</title><button id='login'>Войти</button>"
        )
        page = await inspect.snapshot(tab, max_nodes=50)
        buttons = await inspect.find(tab, role="button", text="Войти")
        print(page["title"], len(buttons))


asyncio.run(main())
