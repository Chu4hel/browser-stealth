"""Мобильные тач-жесты с ограничением внутри компактного элемента."""

from browser_stealth.humanize.actions import async_touch_swipe, async_touch_tap


async def swipe_mobile_page(page: object) -> None:
    """Выполняет тап и свайп на странице с touch-поддержкой."""
    await async_touch_tap(page, x=200, y=450)
    await async_touch_swipe(page, start=(250, 700), end=(250, 200), steps=25)
    await async_touch_tap(page, x=200, y=163, bounds=(100, 135, 300, 165))
    await async_touch_swipe(
        page,
        start=(110, 150),
        end=(290, 150),
        bounds=(100, 135, 300, 165),
    )
