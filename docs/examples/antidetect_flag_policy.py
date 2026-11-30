"""Строгая и диагностическая политики обработки флагов Chromium."""

import asyncio

from browser_stealth import FlagPolicy, UnsupportedBrowserFlagError, launch_nodriver


async def main() -> None:
    try:
        await launch_nodriver(
            browser_args=["--use-fake-ui-for-media-stream"],
            browser_args_policy=FlagPolicy.ERROR,
            headless=False,
        )
    except UnsupportedBrowserFlagError as exc:
        print("Удалите флаги:", exc.flags)

    async with launch_nodriver(
        browser_args=["--enable-automation"],
        browser_args_policy=FlagPolicy.IGNORE,
        headless=False,
    ) as browser:
        page = await browser.get("about:blank")
        print(page is not None)


asyncio.run(main())
