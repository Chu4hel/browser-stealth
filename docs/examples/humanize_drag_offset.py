"""Пример перетаскивания ползунка на смещение без target-элемента."""

import asyncio
from typing import Any

from browser_stealth import human_drag_offset


async def main(tab: Any) -> None:
    result = await human_drag_offset(tab, x=412, y=318, dx=86, dy=0, settle_ms=140)
    assert (result.end_x, result.end_y) == (498, 318)


if __name__ == "__main__":
    asyncio.run(main(None))
