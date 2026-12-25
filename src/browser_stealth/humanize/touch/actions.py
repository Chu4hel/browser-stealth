"""Сенсорные взаимодействия, генератор жестов и эмуляция тач-событий."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import math
import random
from dataclasses import dataclass
from typing import Any

from .._actions_helpers import (
    _ensure_nodriver,
    _is_nodriver,
    _is_playwright,
    _run_with_timeout,
)
from ..math_utils import BezierCurveGenerator

_TOUCH_END_CLEANUP_TIMEOUT = 1.0

__all__ = [
    "TouchGestureGenerator",
    "TouchPoint",
    "async_touch_swipe",
    "async_touch_tap",
]


@dataclass(slots=True)
class TouchPoint:
    """Точка сенсорного касания с физическими параметрами пятна контакта.

    Attributes:
        x: Координата X на экране.
        y: Координата Y на экране.
        radius_x: Радиус эллипса касания по оси X (в пикселях).
        radius_y: Радиус эллипса касания по оси Y (в пикселях).
        rotation_angle: Угол поворота эллипса касания в градусах.
        force: Сила нажатия (давление) пальца в диапазоне 0.0 - 1.0.
        delay: Задержка перед переходом к следующей точке (в секундах).
    """

    x: float
    y: float
    radius_x: float = 12.0
    radius_y: float = 12.0
    rotation_angle: float = 0.0
    force: float = 0.7
    delay: float = 0.01


class TouchGestureGenerator:
    """Генератор биомеханических сенсорных траекторий (касания, свайпы, зум)."""

    def __init__(
        self,
        *,
        default_radius: float = 12.0,
        default_force: float = 0.7,
        jitter: float = 0.1,
    ) -> None:
        """Инициализирует генератор сенсорных жестов.

        Args:
            default_radius: Базовый радиус пятна касания пальца (в пикселях).
            default_force: Базовая сила нажатия (0.0 - 1.0).
            jitter: Амплитуда случайных микроколебаний.
        """
        self.default_radius = default_radius
        self.default_force = default_force
        self.jitter = jitter

    def generate_tap(
        self,
        x: float,
        y: float,
        *,
        hold_time: float = 0.08,
        bounds: tuple[float, float, float, float] | None = None,
    ) -> list[TouchPoint]:
        """Генерирует последовательность точек для одиночного касания (tap).

        Args:
            x: Координата X касания.
            y: Координата Y касания.
            hold_time: Время удержания пальца на экране в секундах.
            bounds: Границы целевого элемента (x_min, y_min, x_max, y_max).
                Если заданы, микросдвиг пальца не выходит за них с отступом 1 px
                от краёв, чтобы касание не попало на границу соседнего элемента.
                Без границ дрейф может попасть в соседний элемент компактного меню.

        Returns:
            Список точек TouchPoint (касание и микросдвиг).
        """
        rx = self.default_radius + random.uniform(-1.0, 1.0) * self.jitter * self.default_radius
        ry = self.default_radius + random.uniform(-1.0, 1.0) * self.jitter * self.default_radius
        f = max(0.1, min(1.0, self.default_force + random.uniform(-0.05, 0.05)))

        # Начальная точка касания (touchstart)
        p1 = TouchPoint(
            x=x,
            y=y,
            radius_x=rx,
            radius_y=ry,
            force=f * 0.8,
            delay=hold_time * 0.5,
        )
        # Микросдвиг во время удержания пальца (finger tremor)
        jitter_x = random.uniform(-1.5, 1.5) * self.jitter
        jitter_y = random.uniform(-1.5, 1.5) * self.jitter
        tap_x = x + jitter_x
        tap_y = y + jitter_y
        if bounds is not None:
            min_x, min_y, max_x, max_y = bounds
            # Отступ в 1 px: пиксель max_y уже принадлежит соседнему элементу
            # (диапазоны [y, y + height) соседних пунктов меню не пересекаются).
            if max_x - min_x > 2.0:
                tap_x = min(max(tap_x, min_x + 1.0), max_x - 1.0)
            if max_y - min_y > 2.0:
                tap_y = min(max(tap_y, min_y + 1.0), max_y - 1.0)
        p2 = TouchPoint(
            x=tap_x,
            y=tap_y,
            radius_x=rx * 1.05,
            radius_y=ry * 1.05,
            force=f,
            delay=hold_time * 0.5,
        )
        return [p1, p2]

    def generate_swipe(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        *,
        steps: int = 25,
        curve: str = "bezier",
        bounds: tuple[float, float, float, float] | None = None,
    ) -> list[TouchPoint]:
        """Генерирует траекторию свайпа пальцем с реалистичной физикой нажима и пятна контакта.

        Args:
            start: Начальные координаты (X, Y).
            end: Конечные координаты (X, Y).
            steps: Количество промежуточных точек.
            curve: Алгоритм генерации траектории ('bezier').
            bounds: Границы целевой области (x_min, y_min, x_max, y_max).
                Если заданы и старт лежит внутри bounds по оси, боковой изгиб
                Безье не выходит за эту ось с отступом 1 px. Нужно для свайпов
                внутри узкой полосы (карусель, слайдер), иначе кривая уводит
                палец в соседний ряд элементов.

        Returns:
            Список точек TouchPoint вдоль пути свайпа.
        """
        steps = max(3, steps)
        bezier = BezierCurveGenerator()
        raw_points = bezier.generate(
            (int(start[0]), int(start[1])),
            (int(end[0]), int(end[1])),
            steps=steps,
            bounds=bounds,
        )

        result: list[TouchPoint] = []
        for i, (px, py) in enumerate(raw_points):
            t = i / float(steps - 1)
            # Сила нажатия: нарастает от 0.4 до 0.8-0.9 в середине и спадает к концу
            force_bell = math.sin(math.pi * t)
            force = max(
                0.2,
                min(
                    1.0,
                    0.3 + 0.55 * force_bell + random.uniform(-0.03, 0.03) * self.jitter,
                ),
            )

            # Радиус пятна контакта пропорционален силе нажатия
            r_scale = 0.8 + 0.4 * force_bell
            rx = self.default_radius * r_scale + random.uniform(-0.5, 0.5)
            ry = self.default_radius * r_scale * 1.1 + random.uniform(-0.5, 0.5)

            step_delay = 0.008 + 0.006 * (1.0 - force_bell)

            result.append(
                TouchPoint(
                    x=float(px),
                    y=float(py),
                    radius_x=rx,
                    radius_y=ry,
                    force=force,
                    delay=step_delay,
                )
            )
        return result

    def generate_pinch(
        self,
        center: tuple[float, float],
        start_distance: float,
        end_distance: float,
        *,
        steps: int = 20,
        angle: float = 0.0,
    ) -> list[tuple[TouchPoint, TouchPoint]]:
        """Генерирует двухпальцевый жест сжатия / масштабирования (pinch/zoom).

        Args:
            center: Координаты центра жеста (X, Y).
            start_distance: Начальное расстояние между пальцами.
            end_distance: Конечное расстояние между пальцами.
            steps: Количество промежуточных фаз.
            angle: Угол наклона оси жеста в радианах.

        Returns:
            Список пар TouchPoint (finger1, finger2) для каждого шага.

        Raises:
            ValueError: Если start_distance или end_distance отрицательны.
        """
        if start_distance < 0 or end_distance < 0:
            raise ValueError(
                "Расстояния между пальцами не могут быть отрицательными: "
                f"start_distance={start_distance}, end_distance={end_distance}"
            )
        steps = max(2, steps)
        cx, cy = center
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        result: list[tuple[TouchPoint, TouchPoint]] = []
        for i in range(steps):
            t = i / float(steps - 1)
            smooth_t = t * t * (3.0 - 2.0 * t)
            current_dist = start_distance + (end_distance - start_distance) * smooth_t
            half_dist = current_dist / 2.0

            # Палец 1
            f1_x = cx - half_dist * cos_a + random.uniform(-1.0, 1.0) * self.jitter
            f1_y = cy - half_dist * sin_a + random.uniform(-1.0, 1.0) * self.jitter
            # Палец 2
            f2_x = cx + half_dist * cos_a + random.uniform(-1.0, 1.0) * self.jitter
            f2_y = cy + half_dist * sin_a + random.uniform(-1.0, 1.0) * self.jitter

            force = 0.6 + 0.2 * math.sin(math.pi * t)
            rx = self.default_radius * 1.0
            ry = self.default_radius * 1.1

            p1 = TouchPoint(x=f1_x, y=f1_y, radius_x=rx, radius_y=ry, force=force, delay=0.01)
            p2 = TouchPoint(x=f2_x, y=f2_y, radius_x=rx, radius_y=ry, force=force, delay=0.01)
            result.append((p1, p2))

        return result


async def async_touch_tap(
    page: Any,
    x: float,
    y: float,
    *,
    hold_time: float = 0.08,
    bounds: tuple[float, float, float, float] | None = None,
    timeout: float | None = None,
) -> None:
    """Имитирует сенсорное касание (tap) на мобильном экране в Playwright или nodriver.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        x: Координата X касания.
        y: Координата Y касания.
        hold_time: Время удержания пальца (в секундах).
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max).
            Не даёт микросдвигу пальца выйти в соседний элемент.
        timeout: Таймаут выполнения операции (в секундах).
    """

    async def _dispatch_js_touch(points: list[TouchPoint]) -> None:
        evaluate = getattr(page, "evaluate", None)
        if not callable(evaluate):
            raise TypeError(
                "Playwright-страница не предоставляет touchscreen.tap и evaluate "
                "для генерации сенсорных событий."
            )
        events = [("touchstart" if i == 0 else "touchmove", pt) for i, pt in enumerate(points)]
        sent_any = False
        try:
            for event_type, pt in events:
                payload = json.dumps(
                    {
                        "type": event_type,
                        "x": pt.x,
                        "y": pt.y,
                        "rx": pt.radius_x,
                        "ry": pt.radius_y,
                        "force": pt.force,
                    }
                )
                script = (
                    "(function(ev) {"
                    "  if (typeof document === 'undefined') return false;"
                    "  var target = document.elementFromPoint(ev.x, ev.y) || document.body;"
                    "  var touchObj = null;"
                    "  try {"
                    "    touchObj = new Touch({ identifier: 1, target: target,"
                    "      clientX: ev.x, clientY: ev.y, pageX: ev.x, pageY: ev.y,"
                    "      radiusX: ev.rx, radiusY: ev.ry, force: ev.force });"
                    "  } catch (e) {}"
                    "  var touches = touchObj ? [touchObj] : [];"
                    "  var event = null;"
                    "  try {"
                    "    event = new TouchEvent(ev.type, { bubbles: true, cancelable: true,"
                    "      touches: touches, targetTouches: touches,"
                    "      changedTouches: touches });"
                    "  } catch (e) {"
                    "    event = new Event(ev.type, { bubbles: true, cancelable: true });"
                    "  }"
                    "  target.dispatchEvent(event);"
                    "  return true;"
                    f"}})({payload})"
                )
                res = evaluate(script)
                if inspect.isawaitable(res):
                    await res
                sent_any = True
                if pt.delay > 0:
                    await asyncio.sleep(pt.delay)
        finally:
            if sent_any:
                end_payload = json.dumps({"type": "touchend", "x": points[-1].x, "y": points[-1].y})
                end_script = (
                    "(function(ev) {"
                    "  if (typeof document === 'undefined') return false;"
                    "  var target = document.elementFromPoint(ev.x, ev.y) || document.body;"
                    "  var event = null;"
                    "  try {"
                    "    var t = new Touch({ identifier: 1, target: target,"
                    "      clientX: ev.x, clientY: ev.y, pageX: ev.x, pageY: ev.y });"
                    "    event = new TouchEvent('touchend', { bubbles: true, cancelable: true,"
                    "      touches: [], targetTouches: [], changedTouches: [t] });"
                    "  } catch (e) {"
                    "    event = new Event('touchend', { bubbles: true, cancelable: true });"
                    "  }"
                    "  target.dispatchEvent(event);"
                    "  return true;"
                    f"}})({end_payload})"
                )
                with contextlib.suppress(TimeoutError):
                    res = evaluate(end_script)
                    if inspect.isawaitable(res):
                        await asyncio.wait_for(res, timeout=_TOUCH_END_CLEANUP_TIMEOUT)

    async def _tap() -> None:
        generator = TouchGestureGenerator()
        points = generator.generate_tap(x, y, hold_time=hold_time, bounds=bounds)
        if not points:
            return

        if _is_nodriver(page):
            _ensure_nodriver()
            from nodriver.cdp import input_ as cdp_input

            sent_any = False
            try:
                for i, pt in enumerate(points):
                    event_type = "touchStart" if i == 0 else "touchMove"
                    cdp_pt = cdp_input.TouchPoint(
                        x=pt.x,
                        y=pt.y,
                        radius_x=pt.radius_x,
                        radius_y=pt.radius_y,
                        rotation_angle=pt.rotation_angle,
                        force=pt.force,
                        id_=1,
                    )
                    await page.send(
                        cdp_input.dispatch_touch_event(type_=event_type, touch_points=[cdp_pt])
                    )
                    sent_any = True
                    if pt.delay > 0:
                        await asyncio.sleep(pt.delay)
            finally:
                if sent_any:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            page.send(
                                cdp_input.dispatch_touch_event(type_="touchEnd", touch_points=[])
                            ),
                            timeout=_TOUCH_END_CLEANUP_TIMEOUT,
                        )
        elif hasattr(page, "touchscreen") and callable(getattr(page.touchscreen, "tap", None)):
            await page.touchscreen.tap(x, y)
        elif _is_playwright(page):
            await _dispatch_js_touch(points)
        else:
            raise ValueError(
                f"Не удалось определить тип переданного объекта: {type(page)}. "
                "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
            )

    await _run_with_timeout(_tap(), timeout)


async def async_touch_swipe(
    page: Any,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    steps: int = 25,
    bounds: tuple[float, float, float, float] | None = None,
    timeout: float | None = None,
) -> None:
    """Имитирует свайп пальцем по экрану в Playwright или nodriver.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        start: Начальные координаты (X, Y).
        end: Конечные координаты (X, Y).
        steps: Количество промежуточных шагов движения пальца.
        bounds: Границы целевой области (x_min, y_min, x_max, y_max).
            Не даёт боковому изгибу траектории выйти в соседний элемент.
        timeout: Таймаут выполнения операции (в секундах).
    """

    async def _swipe() -> None:
        generator = TouchGestureGenerator()
        points = generator.generate_swipe(start, end, steps=steps, bounds=bounds)

        if _is_nodriver(page):
            _ensure_nodriver()
            from nodriver.cdp import input_ as cdp_input

            for i, pt in enumerate(points):
                event_type = "touchStart" if i == 0 else "touchMove"
                cdp_pt = cdp_input.TouchPoint(
                    x=pt.x,
                    y=pt.y,
                    radius_x=pt.radius_x,
                    radius_y=pt.radius_y,
                    rotation_angle=pt.rotation_angle,
                    force=pt.force,
                    id_=1,
                )
                await page.send(
                    cdp_input.dispatch_touch_event(type_=event_type, touch_points=[cdp_pt])
                )
                if pt.delay > 0:
                    await asyncio.sleep(pt.delay)

            await page.send(cdp_input.dispatch_touch_event(type_="touchEnd", touch_points=[]))
        elif _is_playwright(page) or hasattr(page, "mouse"):
            await page.mouse.move(points[0].x, points[0].y)
            await page.mouse.down()
            for pt in points[1:]:
                await page.mouse.move(pt.x, pt.y)
                if pt.delay > 0:
                    await asyncio.sleep(pt.delay)
            await page.mouse.up()
        else:
            raise ValueError(
                f"Не удалось определить тип переданного объекта: {type(page)}. "
                "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
            )

    await _run_with_timeout(_swipe(), timeout)
