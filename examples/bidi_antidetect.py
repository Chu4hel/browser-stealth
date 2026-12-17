"""Антидетект BiDi применяется preload script к новым документам."""

from browser_stealth import AntidetectConfig
from browser_stealth.bidi import apply_antidetect_bidi, bidi_session


async def main(driver: object) -> None:
    config = AntidetectConfig.preset_aggressive()
    async with bidi_session(driver) as session:
        script_id = await apply_antidetect_bidi(session, config=config)
        tab_id = await session.new_tab()
        await session.navigate("about:blank", context_id=tab_id)
        await session.remove_preload_script(script_id)
