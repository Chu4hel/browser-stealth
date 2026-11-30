"""Owned BiDi-only сессия создаётся через session.new."""

import asyncio

from browser_stealth.bidi import bidi_session


async def main() -> None:
    async with bidi_session(
        "ws://127.0.0.1:4444/session",
        auto_create_session=True,
    ) as session:
        assert session.owns_session is True
        await session.navigate("about:blank")
        value = await session.evaluate_value("1 + 1")
        print(value)


asyncio.run(main())
