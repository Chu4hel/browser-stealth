"""Пример наблюдения за коротким откликом страницы через change."""

import asyncio
from typing import Any

from browser_stealth import change


async def main(page: Any) -> None:
    result = await change(
        page,
        page.click("button#verify"),
        selectors=["#error", "button#verify"],
        timeout=5.0,
    )
    print(result.changed, result.what)  # True ('class:verify-button-wrong', ...)
    print(result.transient, result.duration_ms)  # True 280.0 — отклик был и откатился


if __name__ == "__main__":
    asyncio.run(main(None))
