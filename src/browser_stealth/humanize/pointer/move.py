"""Движение мыши и прокрутка для Playwright, nodriver и Selenium."""

from __future__ import annotations

import time
from typing import Any

from .._actions_helpers import (
    _ensure_selenium,
    _generate_scroll_points,
    _run_with_timeout,
)
from ._backends import resolve_async_backend
from ._mouse_state import _remember_mouse_pos, _resolve_start_point
from ._trajectory import generate_trajectory


async def async_move_mouse(
    page: Any,
    x: int,
    y: int,
    start: tuple[int, int] | None = None,
    steps: int = 30,
    delay_between_steps: float = 0.01,
    algorithm: str = "bezier",
    *,
    bounds: tuple[float, float, float, float] | None = None,
    gravity: float | None = None,
    wind: float | None = None,
    max_step: float | None = None,
    target_area: float | None = None,
    timeout: float | None = None,
) -> None:
    """Имитирует плавное перемещение мыши Playwright или nodriver.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        x: Конечная координата X.
        y: Конечная координата Y.
        start: Начальные координаты X, Y. Если не задано, используется сохранённая
            позиция _stealth_mouse_pos, а при её отсутствии — (0, 0).
        steps: Количество промежуточных шагов движения (для алгоритма 'bezier').
        delay_between_steps: Задержка между шагами в секундах (для алгоритма 'bezier').
        algorithm: Алгоритм генерации траектории ('bezier' или 'windmouse').
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max). Не даёт
            боковому дрейфу вынести курсор в соседний элемент.
        gravity: Переопределение силы гравитации WindMouse.
        wind: Переопределение силы ветра WindMouse.
        max_step: Переопределение максимального шага WindMouse.
        target_area: Переопределение радиуса целевой зоны WindMouse.
        timeout: Максимальное время ожидания операции (в секундах).

    Raises:
        ValueError: Если page не является объектом Playwright или nodriver.
    """

    async def _move() -> None:
        backend = resolve_async_backend(page)
        start_pt = _resolve_start_point(page, start)
        points = generate_trajectory(
            start_pt,
            (x, y),
            algorithm=algorithm,
            steps=steps,
            delay_between_steps=delay_between_steps,
            bounds=bounds,
            gravity=gravity,
            wind=wind,
            max_step=max_step,
            target_area=target_area,
        )
        await backend.move(page, points)
        _remember_mouse_pos(page, x, y)

    await _run_with_timeout(_move(), timeout)


async def async_scroll_to(
    page: Any,
    x: int,
    y: int,
    selector: str | None = None,
    steps: int = 10,
    delay_between_steps: float = 0.01,
    *,
    timeout: float | None = None,
) -> None:
    """Имитирует плавный скроллинг Playwright или nodriver.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        x: Конечная горизонтальная позиция скролла.
        y: Конечная вертикальная позиция скролла.
        selector: Необязательный селектор элемента для скролла.
        steps: Количество промежуточных шагов.
        delay_between_steps: Задержка между шагами в секундах.
        timeout: Максимальное время ожидания операции (в секундах).

    Raises:
        ValueError: Если page не является объектом Playwright или nodriver.
    """

    async def _scroll() -> None:
        backend = resolve_async_backend(page)
        await backend.scroll(
            page,
            x,
            y,
            steps=steps,
            delay_between_steps=delay_between_steps,
        )

    await _run_with_timeout(_scroll(), timeout)


def move_mouse(
    driver: Any,
    x: int,
    y: int,
    start: tuple[int, int] | None = None,
    steps: int = 30,
    delay_between_steps: float = 0.01,
    algorithm: str = "bezier",
    bounds: tuple[float, float, float, float] | None = None,
    gravity: float | None = None,
    wind: float | None = None,
    max_step: float | None = None,
    target_area: float | None = None,
) -> None:
    """Имитирует плавное перемещение мыши Selenium.

    Args:
        driver: Экземпляр Selenium WebDriver.
        x: Конечная координата X.
        y: Конечная координата Y.
        start: Начальные координаты X, Y. Если не задано, используется сохранённая
            позиция _stealth_mouse_pos, а при её отсутствии — (0, 0).
        steps: Количество промежуточных шагов (для алгоритма 'bezier').
        delay_between_steps: Задержка между шагами в секундах (для алгоритма 'bezier').
        algorithm: Алгоритм генерации траектории ('bezier' или 'windmouse').
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max). Не даёт
            боковому дрейфу вынести курсор в соседний элемент.
        gravity: Переопределение силы гравитации WindMouse.
        wind: Переопределение силы ветра WindMouse.
        max_step: Переопределение максимального шага WindMouse.
        target_area: Переопределение радиуса целевой зоны WindMouse.
    """
    _ensure_selenium()
    from selenium.webdriver.common.action_chains import ActionChains

    start_pt = _resolve_start_point(driver, start)
    points = generate_trajectory(
        start_pt,
        (x, y),
        algorithm=algorithm,
        steps=steps,
        delay_between_steps=delay_between_steps,
        bounds=bounds,
        gravity=gravity,
        wind=wind,
        max_step=max_step,
        target_area=target_area,
    )

    prev_x, prev_y = start_pt
    for px, py, step_delay in points:
        dx = px - prev_x
        dy = py - prev_y
        ActionChains(driver).move_by_offset(dx, dy).perform()
        prev_x, prev_y = px, py
        if step_delay > 0:
            time.sleep(step_delay)

    _remember_mouse_pos(driver, x, y)


def scroll_to(
    driver: Any,
    x: int,
    y: int,
    selector: str | None = None,
    steps: int = 10,
    delay_between_steps: float = 0.01,
) -> None:
    """Имитирует плавный скроллинг Selenium.

    Args:
        driver: Экземпляр Selenium WebDriver.
        x: Конечная горизонтальная позиция скролла.
        y: Конечная вертикальная позиция скролла.
        selector: Необязательный селектор элемента для скролла.
        steps: Количество промежуточных шагов.
        delay_between_steps: Задержка между шагами в секундах.
    """
    _ensure_selenium()

    scroll_x = driver.execute_script("return window.scrollX || window.pageXOffset || 0;")
    scroll_y = driver.execute_script("return window.scrollY || window.pageYOffset || 0;")

    points = _generate_scroll_points(scroll_x, scroll_y, x, y, steps)
    for px, py in points:
        driver.execute_script(f"window.scrollTo({px}, {py});")
        if delay_between_steps > 0:
            time.sleep(delay_between_steps)
