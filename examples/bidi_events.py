"""Локальный обработчик BiDi-событий регистрируется до подписки."""

import asyncio

from browser_stealth.bidi import bidi_session


async def main(driver: object) -> None:
    loaded = asyncio.Event()

    def on_load(params: dict[str, object]) -> None:
        print(params.get("url"))
        loaded.set()

    async with bidi_session(driver) as session:
        session.client.events.on("browsingContext.load", on_load)
        try:
            await session.client.session.subscribe(["browsingContext.load"])
            await session.navigate("data:text/html,<title>Loaded</title>")
            await asyncio.wait_for(loaded.wait(), timeout=5.0)
        finally:
            await session.client.session.unsubscribe(["browsingContext.load"])
            session.client.events.off("browsingContext.load", on_load)
