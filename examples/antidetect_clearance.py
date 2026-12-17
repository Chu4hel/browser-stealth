"""Перенос cookies и User-Agent после решения Cloudflare в браузере."""

from browser_stealth.antidetect import extract_clearance_cookies


async def get_clearance(page: object) -> dict[str, object]:
    """Извлекает cf_clearance и User-Agent из страницы Playwright или nodriver."""
    return await extract_clearance_cookies(page)
