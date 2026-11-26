"""Низкоуровневый BiDiClient с явным session.end перед close()."""

import asyncio

from browser_stealth.bidi import BiDiClient


async def main() -> None:
    client = BiDiClient("ws://127.0.0.1:4444/session")
    try:
        await client.connect()
        await client.session_status()
        await client.session_new({"alwaysMatch": {}})
        contexts = await client.browsing_context_get_tree(max_depth=0)
        print(len(contexts))
    finally:
        try:
            if client.session_bound and client.is_connected:
                await client.session_end()
        finally:
            await client.close()


asyncio.run(main())
