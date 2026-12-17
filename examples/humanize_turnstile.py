"""Обнаружение и интерактивное решение Cloudflare Turnstile."""

from browser_stealth.humanize.turnstile import solve_cf_turnstile


async def solve_turnstile(page: object) -> None:
    """Передвигает курсор и нажимает чекбокс доступными браузеру событиями."""
    solved = await solve_cf_turnstile(page, timeout=15.0)
    if solved:
        print("Turnstile успешно пройден!")
