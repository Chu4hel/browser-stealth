"""Пулу вкладок передаётся асинхронная фабрика открытой вкладки."""

import asyncio

from browser_stealth.concurrency import SessionTabPool


async def open_tab() -> object:
    """Замените заглушку вызовом browser.get() или context.new_page()."""
    return object()


async def main() -> None:
    tabs = SessionTabPool(max_tabs=5, session_ttl_seconds=600)
    try:
        tab = await tabs.get_or_create_tab("session-1", factory=open_tab)
        print(tab is not None)
    finally:
        await tabs.close_session("session-1")


asyncio.run(main())
