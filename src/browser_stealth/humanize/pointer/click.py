"""Оркестрация реалистичного клика: наведение, hit-test, нажатие."""

from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any, Literal, cast

from ..._click_types import ClickResult
from ...exceptions import BrowserStealthError, ClickInterceptedError
from .._actions_helpers import (
    _resolve_async_element_box_and_coordinates,
    _run_with_timeout,
)
from ._backends import resolve_async_backend
from ._hit_probe import _run_hit_test
from .move import async_move_mouse


async def async_click(
    page: Any,
    selector: str | None = None,
    x: int | None = None,
    y: int | None = None,
    start: tuple[int, int] | None = None,
    algorithm: str = "windmouse",
    button: str = "left",
    hold_time: tuple[float, float] = (0.06, 0.12),
    timeout: float | None = None,
    bounds: tuple[float, float, float, float] | None = None,
    *,
    gravity: float | None = None,
    wind: float | None = None,
    max_step: float | None = None,
    target_area: float | None = None,
    hit_test: bool = False,
    on_intercept: Literal["raise", "return"] = "raise",
) -> ClickResult:
    """Имитирует реалистичный клик мышью (с плавным наведением, микропаузами и удержанием кнопки).

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        selector: Селектор целевого элемента. Обязателен при hit_test=True,
            даже если заданы x и y.
        x: Конечная координата X.
        y: Конечная координата Y.
        start: Начальные координаты курсора.
        algorithm: Алгоритм движения ('windmouse' или 'bezier').
        button: Кнопка мыши ('left', 'right', 'middle').
        hold_time: Диапазон задержки удержания кнопки мыши (в секундах).
        timeout: Таймаут выполнения операции в секундах.
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max). Не даёт
            боковому дрейфу вынести курсор в соседний элемент.
        hit_test: Проверить elementFromPoint непосредственно перед нажатием.
        on_intercept: Режим отказа hit-test: исключение или возврат результата.

    Returns:
        ClickResult с координатами, статусом и candidate_count.

    Raises:
        ValueError: Если аргументы некорректны или page не является объектом
            Playwright или nodriver.
        ClickInterceptedError: Если hit-test не прошёл при on_intercept="raise".
        BrowserStealthError: Если после таймаута не удалось подтвердить результат.
    """
    started_at = time.monotonic()

    async def _click() -> ClickResult:
        target_x = x
        target_y = y
        expected_selector = selector or ""
        candidate_count: int | None = None

        if on_intercept not in ("raise", "return"):
            raise ValueError("on_intercept должен быть 'raise' или 'return'.")
        if hit_test and not expected_selector.strip():
            raise ValueError("Для hit_test=True необходимо указать CSS-селектор selector.")

        effective_bounds = bounds
        if target_x is None or target_y is None:
            if selector is None:
                raise ValueError("Необходимо указать координаты (x, y) или CSS-селектор selector.")

            (
                (target_x, target_y),
                resolved_bounds,
            ) = await _resolve_async_element_box_and_coordinates(page, selector)
            if effective_bounds is None:
                effective_bounds = resolved_bounds

        if hit_test:
            pre_hit = await _run_hit_test(
                page,
                selector=expected_selector,
                x=target_x,
                y=target_y,
                candidate_count=None,
                started_at=started_at,
            )
            if not pre_hit.clicked:
                if on_intercept == "raise":
                    raise ClickInterceptedError(pre_hit)
                return pre_hit

        # 1. Плавное перемещение к цели
        await async_move_mouse(
            page,
            x=target_x,
            y=target_y,
            start=start,
            algorithm=algorithm,
            bounds=effective_bounds,
            gravity=gravity,
            wind=wind,
            max_step=max_step,
            target_area=target_area,
        )

        # 2. Пауза перед нажатием
        await asyncio.sleep(random.uniform(0.04, 0.12))

        if selector is not None and hasattr(page, "evaluate") and callable(page.evaluate):
            try:
                raw_count = await page.evaluate(
                    f"document.querySelectorAll({json.dumps(selector)}).length"
                )
                if isinstance(raw_count, int) and not isinstance(raw_count, bool):
                    candidate_count = raw_count
            except Exception:
                pass

        hit_result: ClickResult | None = None
        if hit_test:
            hit_result = await _run_hit_test(
                page,
                selector=expected_selector,
                x=target_x,
                y=target_y,
                candidate_count=candidate_count,
                started_at=started_at,
            )
            if not hit_result.clicked:
                if on_intercept == "raise":
                    raise ClickInterceptedError(hit_result)
                return hit_result

        # 3. Нажатие, удержание и отпускание кнопки
        hold_delay = (
            random.uniform(*hold_time)
            if hold_time and hold_time[1] > 0
            else random.uniform(0.06, 0.12)
        )
        backend = resolve_async_backend(page)
        await backend.press(page, target_x, target_y, button=button)
        await asyncio.sleep(hold_delay)
        await backend.release(page, target_x, target_y, button=button)

        # 4. Пауза после клика
        await asyncio.sleep(random.uniform(0.03, 0.08))
        if hit_result is not None:
            return hit_result
        return ClickResult(
            "clicked",
            target_x,
            target_y,
            expected_selector,
            candidate_count=candidate_count,
            elapsed_ms=(time.monotonic() - started_at) * 1000.0,
        )

    try:
        result = await _run_with_timeout(_click(), timeout)
    except BrowserStealthError as exc:
        if hit_test and exc.code == "connection_closed":
            raise BrowserStealthError(
                "Не удалось подтвердить результат клика после hit-test.",
                code="click_unconfirmed",
            ) from exc
        raise
    if result is None:
        if hit_test:
            raise BrowserStealthError("Не удалось подтвердить результат клика после hit-test.")
        raise BrowserStealthError(
            "Действие клика не вернуло результат.",
            code="click_no_result",
        )
    return cast(ClickResult, result)
