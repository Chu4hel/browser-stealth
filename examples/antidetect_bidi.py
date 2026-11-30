"""Маскировка borrowed WebDriver BiDi сессии Selenium."""

from browser_stealth import AntidetectConfig
from browser_stealth.bidi import apply_antidetect_bidi, bidi_session


async def mask_bidi_session(driver: object) -> str:
    """Применяет preload script, не завершая классическую сессию Selenium."""
    config = AntidetectConfig.preset_aggressive()
    async with bidi_session(driver) as session:
        return await apply_antidetect_bidi(session, config=config)
