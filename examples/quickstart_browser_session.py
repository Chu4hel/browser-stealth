"""Управляемая сессия браузера с route guard и безопасным закрытием."""

import asyncio


async def main() -> None:
    # Зависимость провайдера нужна только при запуске примера.
    from browser_stealth import BrowserSession, NavigationRequest, RouteDecision

    async def guard_navigation(request: NavigationRequest) -> RouteDecision:
        if "blocked.example" in request.url:
            return RouteDecision.deny("Домен запрещён политикой")
        return RouteDecision.allow()

    async with BrowserSession.open(
        provider="nodriver",
        mode="auto",
        profile_dir="profiles/account-1",
        close_timeout=5.0,
    ) as session:
        page = await session.new_page()
        pages = await session.pages()
        assert session.native is not None
        assert page in pages
        await session.add_route_guard(guard_navigation)
        await session.goto("https://example.com")
        status = await session.status()
        refreshed = await session.refresh()
        print(status.state, status.connection_mode, status.proxy.source)
        print(refreshed.current_url)

    status = await session.status()
    print(status.state, status.cleanup_complete, status.cleanup_issues)


if __name__ == "__main__":
    asyncio.run(main())
