"""Пример проверки перекрытия элемента перед физическим кликом (hit_test)."""

from typing import Any

from browser_stealth import async_click


async def main(page: Any) -> None:
    result = await async_click(
        page,
        selector="#submit",
        hit_test=True,
        on_intercept="return",
    )
    if not result.clicked:
        print(result.status, result.reason, result.top_element)
