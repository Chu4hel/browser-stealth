"""Пример ожидания готовности SPA-страницы через wait_for_page_ready."""

import asyncio

from browser_stealth import wait_for_page_ready


async def main(tab: object) -> None:
    status = await wait_for_page_ready(
        tab,
        expected_selectors=["[data-qa='vacancy-title']", "main form"],
        timeout=20.0,
        poll_interval=0.25,
        check_anti_bot=True,
    )
    if status:
        print("Готово:", status.matched_selector)
    elif status.anti_bot_detected:
        print("Обнаружен антибот:", status.anti_bot_kind)


if __name__ == "__main__":
    asyncio.run(main(None))
