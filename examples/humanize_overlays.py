"""Пример декларативного закрытия фоновых оверлеев через dismiss_overlays."""

import asyncio

from browser_stealth import OverlayPolicy, dismiss_overlays


async def main(tab: object) -> None:
    policy = OverlayPolicy(
        protected_selectors=("form#auth-form", "[data-qa='checkout']"),
        allow_escape=True,
        allow_backdrop_click=True,
        max_rounds=3,
    )
    result = await dismiss_overlays(tab, policy, timeout=5.0)
    print(result.dismissed, result.closed_count, result.methods)


if __name__ == "__main__":
    asyncio.run(main(None))
