"""Управляемая сессия браузера с route guard и безопасным закрытием."""

import asyncio

from browser_stealth import BrowserSession, NavigationRequest, RouteDecision


async def guard_navigation(request: NavigationRequest) -> RouteDecision:
    if "blocked.example" in request.url:
        return RouteDecision.deny("Домен запрещён политикой")
    return RouteDecision.allow()


async def main() -> None:
    async with BrowserSession.open(
        provider="nodriver",
        mode="auto",
        profile_dir="profiles/account-1",
    ) as session:
        await session.add_route_guard(guard_navigation)
        await session.goto("https://example.com")
        status = await session.status()
        print(status.state, status.connection_mode, status.proxy.source)


asyncio.run(main())
