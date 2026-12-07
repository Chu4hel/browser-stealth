import asyncio
import json
import random
import time
from typing import Any, Literal, cast

from ..._click_types import ActionResult, ClickResult, ClickStatus, DragOffsetResult
from ...exceptions import BrowserStealthError, ClickInterceptedError
from .._actions_helpers import (
    _build_selenium_key_map,
    _ensure_nodriver,
    _ensure_playwright,
    _ensure_selenium,
    _generate_scroll_points,
    _is_nodriver,
    _is_playwright,
    _resolve_async_element_box_and_coordinates,
    _run_with_timeout,
    _safe_get_async_url,
    async_human_sleep,
    async_safe_clear_text,
    async_safe_insert_text,
    click,
    human_sleep,
    safe_dom_clear_text,
    safe_dom_insert_text,
)
from ..input.typing_actions import async_type_text, estimate_typing_duration, type_text
from ..math_utils import BezierCurveGenerator, WindMouseGenerator
from ..touch.actions import (
    TouchGestureGenerator,
    TouchPoint,
    async_touch_swipe,
    async_touch_tap,
)
from .scripts import build_hit_test_script

__all__ = [
    "ActionResult",
    "ClickResult",
    "ClickStatus",
    "DragOffsetResult",
    "TouchGestureGenerator",
    "TouchPoint",
    "_build_selenium_key_map",
    "_ensure_nodriver",
    "_ensure_playwright",
    "_ensure_selenium",
    "_generate_scroll_points",
    "_is_nodriver",
    "_is_playwright",
    "_safe_get_async_url",
    "async_click",
    "async_human_sleep",
    "async_move_mouse",
    "async_safe_clear_text",
    "async_safe_insert_text",
    "async_scroll_to",
    "async_touch_swipe",
    "async_touch_tap",
    "async_type_text",
    "click",
    "estimate_typing_duration",
    "human_sleep",
    "move_mouse",
    "safe_dom_clear_text",
    "safe_dom_insert_text",
    "scroll_to",
    "type_text",
]

_HIT_TEST_RESPONSES: dict[ClickStatus, frozenset[str]] = {
    "clicked": frozenset({"target", "descendant"}),
    "intercepted": frozenset({"overlay", "no_hit"}),
    "target_not_found": frozenset({"missing_target", "invalid_selector"}),
    "outside_viewport": frozenset({"outside_viewport"}),
}


def _parse_hit_test_response(raw: Any, *, x: int, y: int, selector: str) -> ClickResult:
    """Проверяет и нормализует ответ JavaScript hit-test."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise BrowserStealthError("Hit-test вернул некорректный JSON.") from None
    if not isinstance(raw, dict):
        raise BrowserStealthError("Hit-test вернул неожиданный формат ответа.")

    status = raw.get("status")
    reason = raw.get("reason")
    top_element = raw.get("top_element")
    if not isinstance(status, str) or status not in _HIT_TEST_RESPONSES:
        raise BrowserStealthError("Hit-test вернул неизвестный статус.")
    if not isinstance(reason, str) or reason not in _HIT_TEST_RESPONSES[status]:
        raise BrowserStealthError("Hit-test вернул неизвестную причину результата.")
    if top_element is not None and not isinstance(top_element, str):
        raise BrowserStealthError("Hit-test вернул некорректное описание верхнего элемента.")

    return ClickResult(
        status=status,
        x=x,
        y=y,
        selector=selector,
        reason=reason,
        top_element=top_element,
    )


def _saved_mouse_pos(owner: Any) -> tuple[int, int] | None:
    """Возвращает сохранённую позицию курсора из атрибута _stealth_mouse_pos.

    Args:
        owner: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.

    Returns:
        Сохранённые координаты (x, y) или None, если позиция неизвестна.
    """
    pos = getattr(owner, "_stealth_mouse_pos", None)
    if (
        isinstance(pos, tuple)
        and len(pos) == 2
        and isinstance(pos[0], (int, float))
        and isinstance(pos[1], (int, float))
    ):
        return (int(pos[0]), int(pos[1]))
    return None


def _resolve_start_point(owner: Any, start: tuple[int, int] | None) -> tuple[int, int]:
    """Выбирает начало траектории: явный start, сохранённая позиция или (0, 0).

    Args:
        owner: Объект страницы, вкладки или драйвера с _stealth_mouse_pos.
        start: Явно заданные начальные координаты.

    Returns:
        Начальные координаты для генератора траектории.
    """
    if start is not None:
        return start
    return _saved_mouse_pos(owner) or (0, 0)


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
        timeout: Максимальное время ожидания операции (в секундах).
    """

    async def _move() -> None:
        start_pt = _resolve_start_point(page, start)
        algo = algorithm.lower().replace("_", "").replace("-", "")
        if algo == "windmouse":
            wind_gen = WindMouseGenerator()
            points_with_delay = wind_gen.generate(start_pt, (x, y), bounds=bounds)

            if _is_nodriver(page):
                _ensure_nodriver()
                from nodriver.cdp import input_ as cdp_input

                for px, py, step_delay in points_with_delay:
                    await page.send(
                        cdp_input.dispatch_mouse_event(
                            type_="mouseMoved",
                            x=px,
                            y=py,
                        )
                    )
                    if step_delay > 0:
                        await asyncio.sleep(step_delay)
            elif _is_playwright(page):
                _ensure_playwright()

                for px, py, step_delay in points_with_delay:
                    await page.mouse.move(px, py)
                    if step_delay > 0:
                        await asyncio.sleep(step_delay)
            else:
                raise ValueError(
                    f"Не удалось определить тип переданного объекта: {type(page)}. "
                    "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
                )
            try:
                setattr(page, "_stealth_mouse_pos", (x, y))
            except Exception:
                pass
            return

        if _is_nodriver(page):
            _ensure_nodriver()
            from nodriver.cdp import input_ as cdp_input

            curve_gen = BezierCurveGenerator()
            points = curve_gen.generate(start_pt, (x, y), steps=steps, bounds=bounds)

            for px, py in points:
                await page.send(
                    cdp_input.dispatch_mouse_event(
                        type_="mouseMoved",
                        x=px,
                        y=py,
                    )
                )
                if delay_between_steps > 0:
                    await asyncio.sleep(delay_between_steps)
        elif _is_playwright(page):
            _ensure_playwright()

            curve_gen = BezierCurveGenerator()
            points = curve_gen.generate(start_pt, (x, y), steps=steps, bounds=bounds)

            for px, py in points:
                await page.mouse.move(px, py)
                if delay_between_steps > 0:
                    await asyncio.sleep(delay_between_steps)
        else:
            raise ValueError(
                f"Не удалось определить тип переданного объекта: {type(page)}. "
                "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
            )

        try:
            setattr(page, "_stealth_mouse_pos", (x, y))
        except Exception:
            pass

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
    """

    async def _scroll() -> None:
        if _is_nodriver(page):
            _ensure_nodriver()

            scroll_x_val = await page.evaluate("window.scrollX || window.pageXOffset || 0")
            scroll_y_val = await page.evaluate("window.scrollY || window.pageYOffset || 0")

            try:
                scroll_x = int(scroll_x_val)
            except (ValueError, TypeError):
                scroll_x = 0
            try:
                scroll_y = int(scroll_y_val)
            except (ValueError, TypeError):
                scroll_y = 0

            points = _generate_scroll_points(scroll_x, scroll_y, x, y, steps)
            for px, py in points:
                await page.evaluate(f"window.scrollTo({px}, {py})")
                if delay_between_steps > 0:
                    await asyncio.sleep(delay_between_steps)

        elif _is_playwright(page):
            _ensure_playwright()

            scroll_x = await page.evaluate("window.scrollX || window.pageXOffset || 0")
            scroll_y = await page.evaluate("window.scrollY || window.pageYOffset || 0")

            points = _generate_scroll_points(scroll_x, scroll_y, x, y, steps)
            for px, py in points:
                await page.evaluate(f"window.scrollTo({px}, {py})")
                if delay_between_steps > 0:
                    await asyncio.sleep(delay_between_steps)

        else:
            raise ValueError(
                f"Не удалось определить тип переданного объекта: {type(page)}. "
                "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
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
    """
    _ensure_selenium()
    from selenium.webdriver.common.action_chains import ActionChains

    start_pt = _resolve_start_point(driver, start)
    algo = algorithm.lower().replace("_", "").replace("-", "")

    if algo == "windmouse":
        wind_gen = WindMouseGenerator()
        points = wind_gen.generate(start_pt, (x, y), bounds=bounds)

        prev_x, prev_y = start_pt
        for px, py, step_delay in points:
            dx = px - prev_x
            dy = py - prev_y
            ActionChains(driver).move_by_offset(dx, dy).perform()
            prev_x, prev_y = px, py
            if step_delay > 0:
                time.sleep(step_delay)
        try:
            setattr(driver, "_stealth_mouse_pos", (x, y))
        except Exception:
            pass
        return

    curve_gen = BezierCurveGenerator()
    points_bezier = curve_gen.generate(start_pt, (x, y), steps=steps, bounds=bounds)

    prev_x, prev_y = start_pt
    for px, py in points_bezier:
        dx = px - prev_x
        dy = py - prev_y
        ActionChains(driver).move_by_offset(dx, dy).perform()
        prev_x, prev_y = px, py
        if delay_between_steps > 0:
            time.sleep(delay_between_steps)

    try:
        setattr(driver, "_stealth_mouse_pos", (x, y))
    except Exception:
        pass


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


async def _run_hit_test(
    page: Any,
    *,
    selector: str,
    x: int,
    y: int,
    candidate_count: int | None,
    started_at: float,
) -> ClickResult:
    """Выполняет JavaScript hit-test и формирует ClickResult."""
    script = build_hit_test_script(
        selector=selector,
        x=x,
        y=y,
    )
    if _is_nodriver(page):
        script = f"JSON.stringify({script})"
    raw = await page.evaluate(script)
    parsed = _parse_hit_test_response(
        raw,
        x=x,
        y=y,
        selector=selector,
    )
    return ClickResult(
        parsed.status,
        parsed.x,
        parsed.y,
        parsed.selector,
        reason=parsed.reason,
        top_element=parsed.top_element,
        candidate_count=candidate_count,
        elapsed_ms=(time.monotonic() - started_at) * 1000.0,
    )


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
        if _is_nodriver(page):
            _ensure_nodriver()
            from nodriver.cdp import input_ as cdp_input

            btn = "left" if button == "left" else ("right" if button == "right" else "middle")
            await page.send(
                cdp_input.dispatch_mouse_event(
                    type_="mousePressed",
                    x=target_x,
                    y=target_y,
                    button=cdp_input.MouseButton(btn),
                    click_count=1,
                )
            )
            await asyncio.sleep(hold_delay)
            await page.send(
                cdp_input.dispatch_mouse_event(
                    type_="mouseReleased",
                    x=target_x,
                    y=target_y,
                    button=cdp_input.MouseButton(btn),
                    click_count=1,
                )
            )
        elif _is_playwright(page):
            _ensure_playwright()
            await page.mouse.down(button=button)
            await asyncio.sleep(hold_delay)
            await page.mouse.up(button=button)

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

    result = await _run_with_timeout(_click(), timeout)
    if hit_test and result is None:
        raise BrowserStealthError("Не удалось подтвердить результат клика после hit-test.")
    return cast(ClickResult, result)


async def _mouse_press(page: Any, x: int, y: int) -> None:
    """Нажимает левую кнопку мыши в точке (x, y) для nodriver или Playwright."""
    if _is_nodriver(page):
        _ensure_nodriver()
        from nodriver.cdp import input_ as cdp_input

        await page.send(
            cdp_input.dispatch_mouse_event(
                type_="mousePressed",
                x=x,
                y=y,
                button=cdp_input.MouseButton("left"),
                click_count=1,
            )
        )
        return
    _ensure_playwright()
    await page.mouse.down(button="left")


async def _mouse_release(page: Any, x: int, y: int) -> None:
    """Отпускает левую кнопку мыши в точке (x, y) для nodriver или Playwright."""
    if _is_nodriver(page):
        _ensure_nodriver()
        from nodriver.cdp import input_ as cdp_input

        await page.send(
            cdp_input.dispatch_mouse_event(
                type_="mouseReleased",
                x=x,
                y=y,
                button=cdp_input.MouseButton("left"),
                click_count=1,
            )
        )
        return
    _ensure_playwright()
    await page.mouse.up(button="left")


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
    if not _is_nodriver(page) and not _is_playwright(page):
        raise ValueError("page должен быть объектом Playwright Page или nodriver Tab.")

    started_at = time.monotonic()
    end_x = x + dx
    end_y = y + dy
    press_hold = random.uniform(*hold_time) if hold_time and hold_time[1] > 0 else 0.0

    await async_move_mouse(page, x=x, y=y, algorithm=algorithm)
    await asyncio.sleep(random.uniform(0.04, 0.1))
    await _mouse_press(page, x, y)
    if press_hold > 0:
        await asyncio.sleep(press_hold)
    if dx or dy:
        await async_move_mouse(page, x=end_x, y=end_y, start=(x, y), algorithm=algorithm)
    if settle_ms > 0:
        await asyncio.sleep(settle_ms / 1000.0)
    await _mouse_release(page, end_x, end_y)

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
