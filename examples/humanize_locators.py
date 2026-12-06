"""Пример строгих локаторов и человеко-подобных действий human_*."""

import asyncio

from browser_stealth import (
    BrowserSession,
    FrameSpec,
    LocatorSpec,
    human_click,
    human_type,
)


async def main() -> None:
    async with BrowserSession.open(provider="playwright", headless=True) as session:
        await session.goto("https://example.com/login")

        email_spec = LocatorSpec(
            primary="#email",
            role="textbox",
            name="Почта",
            state="editable",
        )
        await human_type(session, email_spec, text="user@example.com")

        submit_spec = LocatorSpec(
            frame=FrameSpec(name="auth-frame"),
            primary="button.submit",
            role="button",
            name="Войти",
        )
        result = await human_click(session, submit_spec)
        print(result.status, result.resolution.resolved_by if result.resolution else None)


if __name__ == "__main__":
    asyncio.run(main())
