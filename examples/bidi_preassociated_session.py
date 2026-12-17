"""Прямой pre-associated endpoint использует borrowed lifecycle."""

import asyncio

from browser_stealth.bidi import bidi_session


async def main() -> None:
    endpoint = "wss://bidi.example/session/123e4567-e89b-12d3-a456-426614174000"
    async with bidi_session(endpoint) as session:
        await session.navigate("about:blank")


asyncio.run(main())
