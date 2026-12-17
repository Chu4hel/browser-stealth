"""Единый резолвер системных и пользовательских прокси без подключения."""

import asyncio

from browser_stealth.proxy.resolver import SmartProxyResolver


async def main() -> None:
    resolver = SmartProxyResolver()
    working_url = await resolver.resolve("1.2.3.4:8080:user:pass")
    health = await resolver.check_health("http://1.2.3.4:8080")
    print(working_url, health.is_alive, health.latency_ms)


asyncio.run(main())
