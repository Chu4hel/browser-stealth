"""Пассивный виртуальный курсор на странице Playwright."""

from browser_stealth.humanize import VirtualCursor


async def draw_cursor(page: object) -> None:
    """Показывает движение, скрытие и повторное отображение overlay."""
    async with VirtualCursor(page, x=100, y=100, trail_length=12) as cursor:
        await cursor.move_to(320, 180)
        await cursor.hide()
        await cursor.show()
