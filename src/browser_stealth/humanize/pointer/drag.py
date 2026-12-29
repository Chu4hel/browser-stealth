"""Перетаскивание ползунка на смещение без target-элемента."""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

from ..._click_types import DragOffsetResult
from ._backends import resolve_async_backend
from .move import async_move_mouse


async def human_drag_offset(
    page: Any,
    x: int,
    y: int,
    dx: int,
    dy: int = 0,
    *,
    algorithm: str = "windmouse",
    hold_time: tuple[float, float] = (0.08, 0.18),
    settle_ms: int = 120,
) -> DragOffsetResult:
    """Перетаскивает ползунок на смещение без target-элемента.

    Слайдер-пазл требует зажать ползунок, протащить его на вычисленный dx и
    отпустить: точка отпускания не является DOM-элементом, поэтому hit-test по
    target здесь неприменим. Последовательность: движение к (x, y), нажатие,
    человеко-подобное движение к (x + dx, y + dy), пауза досыпания, отпускание.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        x: Координата X точки нажатия.
        y: Координата Y точки нажатия.
        dx: Смещение по X (может быть отрицательным).
        dy: Смещение по Y (может быть отрицательным).
        algorithm: Алгоритм движения ('windmouse' или 'bezier').
        hold_time: Диапазон паузы между нажатием и началом движения (в секундах).
        settle_ms: Пауза досыпания перед отпусканием кнопки (в миллисекундах).

    Returns:
        DragOffsetResult с точкой нажатия, смещением и фактическими задержками.

    Raises:
        ValueError: settle_ms отрицателен или page не является Playwright/nodriver объектом.
    """
    if settle_ms < 0:
        raise ValueError("settle_ms не может быть отрицательным.")
    backend = resolve_async_backend(page)

    started_at = time.monotonic()
    end_x = x + dx
    end_y = y + dy
    press_hold = random.uniform(*hold_time) if hold_time and hold_time[1] > 0 else 0.0

    await async_move_mouse(page, x=x, y=y, algorithm=algorithm)
    await asyncio.sleep(random.uniform(0.04, 0.1))
    await backend.press(page, x, y)
    try:
        if press_hold > 0:
            await asyncio.sleep(press_hold)
        if dx or dy:
            await async_move_mouse(page, x=end_x, y=end_y, start=(x, y), algorithm=algorithm)
        if settle_ms > 0:
            await asyncio.sleep(settle_ms / 1000.0)
    finally:
        await backend.release(page, end_x, end_y)

    return DragOffsetResult(
        "dragged",
        x,
        y,
        dx,
        dy,
        hold_ms=press_hold * 1000.0,
        settle_ms=settle_ms,
        elapsed_ms=(time.monotonic() - started_at) * 1000.0,
    )
