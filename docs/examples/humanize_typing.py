"""Человекоподобный набор текста в странице Playwright или nodriver."""

from browser_stealth.humanize.actions import async_type_text


async def type_query(page: object) -> None:
    """Вводит текст с опечатками и естественными паузами."""
    await async_type_text(
        page,
        "input[name='q']",
        "Купить авиабилеты онлайн",
        error_rate=0.08,
    )
