import asyncio
import random
import time
from typing import Any

from browser_stealth.logging import get_logger as setup_logger

logger = setup_logger(__name__)

from ._actions_helpers import (
    _async_type_nodriver,
    _async_type_playwright,
    _build_selenium_key_map,
    _ensure_nodriver,
    _ensure_playwright,
    _ensure_selenium,
    _generate_scroll_points,
    _is_nodriver,
    _is_playwright,
    _resolve_async_element_coordinates,
    _run_with_timeout,
    _safe_get_async_url,
    async_human_sleep,
    async_safe_insert_text,
    click,
    human_sleep,
    safe_dom_insert_text,
)
from .math_utils import (
    BezierCurveGenerator,
    JitterDelayGenerator,
    KeyboardTypoGenerator,
    WindMouseGenerator,
)
from .touch import (
    TouchGestureGenerator,
    TouchPoint,
    async_touch_swipe,
    async_touch_tap,
)

__all__ = [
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
    "async_safe_insert_text",
    "async_scroll_to",
    "async_touch_swipe",
    "async_touch_tap",
    "async_type_text",
    "click",
    "estimate_typing_duration",
    "human_sleep",
    "move_mouse",
    "safe_dom_insert_text",
    "scroll_to",
    "type_text",
]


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


async def async_type_text(
    page: Any,
    selector: str,
    text: str,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
    post_typing_delay: tuple[float, float] = (0.25, 0.8),
    jitter_mouse: bool = True,
    timeout: float | None = None,
    react_fallback: bool = True,
) -> None:
    """Имитирует ввод текста с опечатками Playwright или nodriver.

    Поддерживает адаптивный ввод: если длина текста превышает paste_threshold,
    текст вставляется целиком через нативный CDP-ввод (Input.insertText или Ctrl+V через клипборд)
    с естественными паузами обдумывания до и после вставки.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        selector: Селектор поля ввода.
        text: Текст для ввода.
        error_rate: Вероятность совершения опечатки (0.0 - 1.0).
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        key_hold_time: Диапазон задержки удержания клавиши (keyDown -> keyUp) в секундах.
        layout_error_rate: Вероятность ошибки переключения раскладки в начале ввода (0.0 - 1.0).
        delayed_fix_rate: Вероятность отложенного исправления опечатки навигацией стрелками (0.0 - 1.0).
        paste_threshold: Порог длины текста для вставки через буфер обмена. Если None, ввод всегда посимвольный.
        paste_delay_before: Диапазон паузы обдумывания перед вставкой из буфера (в секундах).
        paste_delay_after: Диапазон паузы проверки после вставки из буфера (в секундах).
        paste_mode: Режим быстрой вставки ('cdp_insert', 'cdp_paste', 'dom').
        post_typing_delay: Диапазон паузы восприятия после набора текста в секундах.
        jitter_mouse: Выполнять ли микросмещение курсора мыши (2-6 px) после набора текста.
        timeout: Таймаут выполнения операции в секундах.
        react_fallback: Выполнять ли DOM-сверку и вставку через нативный setter
            после посимвольного ввода для React/Vue/Angular controlled inputs.
    """

    if paste_threshold is None:
        estimated_time = estimate_typing_duration(
            text,
            speed_wpm=speed_wpm,
            error_rate=error_rate,
            paste_threshold=paste_threshold,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
        )
        if estimated_time > 60:
            logger.info(
                "Посимвольный набор текста длиной %d символов займет ориентировочно %.1f с. "
                "Для ускорения укажите 'paste_threshold'.",
                len(text),
                estimated_time,
            )

    async def _type() -> None:
        delay_gen = JitterDelayGenerator(strategy="lognormal", jitter=0.25)
        typo_gen = KeyboardTypoGenerator()

        if _is_nodriver(page):
            await _async_type_nodriver(
                page,
                selector,
                text,
                error_rate=error_rate,
                speed_wpm=speed_wpm,
                key_hold_time=key_hold_time,
                layout_error_rate=layout_error_rate,
                delayed_fix_rate=delayed_fix_rate,
                paste_threshold=paste_threshold,
                paste_delay_before=paste_delay_before,
                paste_delay_after=paste_delay_after,
                delay_gen=delay_gen,
                typo_gen=typo_gen,
                paste_mode=paste_mode,
                react_fallback=react_fallback,
            )
        elif _is_playwright(page):
            await _async_type_playwright(
                page,
                selector,
                text,
                error_rate=error_rate,
                speed_wpm=speed_wpm,
                layout_error_rate=layout_error_rate,
                delayed_fix_rate=delayed_fix_rate,
                paste_threshold=paste_threshold,
                paste_delay_before=paste_delay_before,
                paste_delay_after=paste_delay_after,
                delay_gen=delay_gen,
                typo_gen=typo_gen,
                paste_mode=paste_mode,
                react_fallback=react_fallback,
            )
        else:
            raise ValueError(
                f"Не удалось определить тип переданного объекта: {type(page)}. "
                "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
            )

        # Пауза восприятия после окончания ввода
        if post_typing_delay and post_typing_delay[1] > 0:
            await asyncio.sleep(random.uniform(*post_typing_delay))

        # Микроджиттер мыши после набора текста (смещение руки на 2-6 px от текущей позиции курсора)
        if jitter_mouse:
            mouse_pos = getattr(page, "_stealth_mouse_pos", None)
            if (
                isinstance(mouse_pos, tuple)
                and len(mouse_pos) == 2
                and isinstance(mouse_pos[0], (int, float))
                and isinstance(mouse_pos[1], (int, float))
            ):
                cx, cy = int(mouse_pos[0]), int(mouse_pos[1])
                jx = max(0, cx + random.choice([-1, 1]) * random.randint(2, 6))
                jy = max(0, cy + random.choice([-1, 1]) * random.randint(2, 6))
                try:
                    setattr(page, "_stealth_mouse_pos", (jx, jy))
                except Exception:
                    pass

                try:
                    if _is_nodriver(page):
                        _ensure_nodriver()
                        from nodriver.cdp import input_ as cdp_input

                        await page.send(
                            cdp_input.dispatch_mouse_event(
                                type_="mouseMoved",
                                x=jx,
                                y=jy,
                            )
                        )
                    elif _is_playwright(page):
                        _ensure_playwright()
                        await page.mouse.move(jx, jy)
                except Exception:
                    pass

    await _run_with_timeout(_type(), timeout)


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


def type_text(
    driver: Any,
    selector: str,
    text: str,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
    post_typing_delay: tuple[float, float] = (0.25, 0.8),
    jitter_mouse: bool = True,
) -> None:
    """Имитирует ввод текста с опечатками Selenium.

    Поддерживает адаптивный ввод: если длина текста превышает paste_threshold,
    текст вставляется целиком (Ctrl+V / Paste) с естественными паузами обдумывания.

    Args:
        driver: Экземпляр Selenium WebDriver.
        selector: CSS-селектор поля ввода.
        text: Текст для ввода.
        error_rate: Вероятность совершения опечатки (0.0 - 1.0).
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        layout_error_rate: Вероятность ошибки переключения раскладки в начале ввода (0.0 - 1.0).
        delayed_fix_rate: Вероятность отложенного исправления опечатки навигацией стрелками (0.0 - 1.0).
        paste_threshold: Порог длины текста для вставки через буфер обмена. Если None, ввод всегда посимвольный.
        paste_delay_before: Диапазон паузы обдумывания перед вставкой из буфера (в секундах).
        paste_delay_after: Диапазон паузы проверки после вставки из буфера (в секундах).
        paste_mode: Режим быстрой вставки ('cdp_insert', 'dom').
        post_typing_delay: Диапазон паузы восприятия после набора текста в секундах.
        jitter_mouse: Выполнять ли микросмещение курсора мыши (2-6 px) после набора текста.
    """
    if paste_threshold is None:
        estimated_time = estimate_typing_duration(
            text,
            speed_wpm=speed_wpm,
            error_rate=error_rate,
            paste_threshold=paste_threshold,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
        )
        if estimated_time > 60:
            logger.info(
                "Посимвольный набор текста длиной %d символов займет ориентировочно %.1f с. "
                "Для ускорения укажите 'paste_threshold'.",
                len(text),
                estimated_time,
            )

    _ensure_selenium()
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys

    element = driver.find_element(By.CSS_SELECTOR, selector)
    element.click()

    # Адаптивная вставка длинного текста через буфер обмена
    if paste_threshold is not None and len(text) >= paste_threshold:
        delay_before = (
            random.uniform(*paste_delay_before)
            if paste_delay_before and paste_delay_before[1] > 0
            else 0.0
        )
        if delay_before > 0:
            time.sleep(delay_before)

        cdp_success = False
        if paste_mode == "cdp_insert" and hasattr(driver, "execute_cdp_cmd"):
            try:
                driver.execute_cdp_cmd("Input.insertText", {"text": text})
                cdp_success = True
            except Exception:
                cdp_success = False

        if not cdp_success:
            driver.execute_script(
                "arguments[0].focus(); document.execCommand('insertText', false, arguments[1]);",
                element,
                text,
            )

        delay_after = (
            random.uniform(*paste_delay_after)
            if paste_delay_after and paste_delay_after[1] > 0
            else 0.0
        )
        if delay_after > 0:
            time.sleep(delay_after)

        if jitter_mouse:
            try:
                from selenium.webdriver.common.action_chains import ActionChains

                dx = random.choice([-1, 1]) * random.randint(2, 6)
                dy = random.choice([-1, 1]) * random.randint(2, 6)
                ActionChains(driver).move_by_offset(dx, dy).perform()
            except Exception:
                pass
        return

    char_delay = 60.0 / (speed_wpm * 5)
    delay_gen = JitterDelayGenerator(strategy="lognormal", jitter=0.25)
    typo_gen = KeyboardTypoGenerator()
    sequence = typo_gen.generate_sequence(
        text,
        error_rate=error_rate,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
    )

    selenium_keys_map = _build_selenium_key_map(Keys)

    for action in sequence:
        if action.action == "type":
            element.send_keys(action.char)
        elif action.action == "backspace":
            element.send_keys(Keys.BACKSPACE)
        elif action.action == "key":
            element.send_keys(selenium_keys_map.get(action.char, action.char))

        delay = delay_gen.generate(char_delay)
        if delay > 0:
            time.sleep(delay)

    if post_typing_delay and post_typing_delay[1] > 0:
        time.sleep(random.uniform(*post_typing_delay))

    if jitter_mouse:
        try:
            from selenium.webdriver.common.action_chains import ActionChains

            dx = random.choice([-1, 1]) * random.randint(2, 6)
            dy = random.choice([-1, 1]) * random.randint(2, 6)
            ActionChains(driver).move_by_offset(dx, dy).perform()
        except Exception:
            pass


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
) -> None:
    """Имитирует реалистичный клик мышью (с плавным наведением, микропаузами и удержанием кнопки).

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        selector: Селектор целевого элемента (если x, y не заданы).
        x: Конечная координата X.
        y: Конечная координата Y.
        start: Начальные координаты курсора.
        algorithm: Алгоритм движения ('windmouse' или 'bezier').
        button: Кнопка мыши ('left', 'right', 'middle').
        hold_time: Диапазон задержки удержания кнопки мыши (в секундах).
        timeout: Таймаут выполнения операции в секундах.
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max). Не даёт
            боковому дрейфу вынести курсор в соседний элемент.
    """

    async def _click() -> None:
        target_x = x
        target_y = y

        if target_x is None or target_y is None:
            if selector is None:
                raise ValueError("Необходимо указать координаты (x, y) или CSS-селектор selector.")

            target_x, target_y = await _resolve_async_element_coordinates(page, selector)

        # 1. Плавное перемещение к цели
        await async_move_mouse(
            page,
            x=target_x,
            y=target_y,
            start=start,
            algorithm=algorithm,
            bounds=bounds,
        )

        # 2. Пауза перед нажатием
        await asyncio.sleep(random.uniform(0.04, 0.12))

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

    await _run_with_timeout(_click(), timeout)


def estimate_typing_duration(
    text: str,
    speed_wpm: float = 40.0,
    error_rate: float = 0.05,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
) -> float:
    """Возвращает примерное время выполнения ввода в секундах.

    Позволяет потребителям библиотеки динамически настраивать
    внешние таймауты: timeout = estimate_typing_duration(text) * 1.5

    Args:
        text: Текст для ввода.
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        error_rate: Вероятность совершения опечатки (0.0 - 1.0).
        paste_threshold: Порог длины текста для вставки через буфер обмена.
            Если None, ввод всегда посимвольный. Если длина текста не меньше
            порога, учитывается только время пауз вставки.
        paste_delay_before: Диапазон паузы обдумывания перед вставкой из буфера.
        paste_delay_after: Диапазон паузы проверки после вставки из буфера.

    Returns:
        Примерное время выполнения ввода в секундах.
    """
    if not text:
        return 0.0

    if paste_threshold is not None and len(text) >= paste_threshold:
        delay_before = (paste_delay_before[0] + paste_delay_before[1]) / 2.0
        delay_after = (paste_delay_after[0] + paste_delay_after[1]) / 2.0
        return delay_before + delay_after

    char_delay = 60.0 / (speed_wpm * 5.0)
    # Среднее число нажатий с учётом опечаток: на каждую опечатку
    # приходится примерно два дополнительных нажатия (символ-ошибка,
    # Backspace и повторный ввод).
    expected_keystrokes = len(text) * (1.0 + 2.0 * error_rate)
    return expected_keystrokes * char_delay
