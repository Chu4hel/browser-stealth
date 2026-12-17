"""Пример серии кадров анимированной canvas-капчи через inspect.burst."""

import asyncio
from typing import Any

from browser_stealth import inspect


async def main(tab: Any) -> None:
    frames = await inspect.burst(tab, frames=6, interval=0.15, selector="#captcha", scale=2)
    print(len(frames))


if __name__ == "__main__":
    asyncio.run(main(None))
