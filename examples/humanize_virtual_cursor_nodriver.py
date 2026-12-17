"""Пассивный виртуальный курсор на вкладке nodriver."""

from browser_stealth.humanize import VirtualCursor


async def draw_cursor(tab: object) -> None:
    """Перемещает SVG-стрелку и автоматически удаляет overlay при выходе."""
    async with VirtualCursor(tab, x=100, y=100, trail_length=12) as cursor:
        await cursor.move_to(320, 180)
