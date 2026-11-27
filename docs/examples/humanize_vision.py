"""Пример использования VisionProvider совместно с LocatorSpec и human_click."""

import asyncio

from browser_stealth import (
    BrowserSession,
    LocatorSpec,
    VisionMatch,
    VisualQuery,
    human_click,
)


class CustomVisionProvider:
    """Минимальная реализация асинхронного VisionProvider."""

    async def locate(self, image: bytes, query: VisualQuery) -> list[VisionMatch]:
        # В реальном коде здесь вызывается OCR/VLM-сервис
        return [VisionMatch(bbox=(120.0, 240.0, 140.0, 42.0), confidence=0.92, label="submit")]


async def main() -> None:
    provider = CustomVisionProvider()
    async with BrowserSession.open(provider="playwright", headless=True) as session:
        await session.goto("https://example.com")
        target = LocatorSpec(vision=VisualQuery(text="Кнопка Войти"))
        result = await human_click(session, target, vision_provider=provider)
        print(result.status, result.target.ref_id if result.target else None)


if __name__ == "__main__":
    asyncio.run(main())
