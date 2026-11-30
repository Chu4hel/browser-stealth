"""Публичные строгие humanize-действия поверх типизированных локаторов."""

from __future__ import annotations

from typing import Any

from browser_stealth._click_types import ActionResult
from browser_stealth.humanize._action_pipeline import (
    execute_click,
    execute_drag,
    execute_hover,
    execute_scroll_to,
    execute_type,
)
from browser_stealth.locators.models import ElementRef, LocatorSpec, VisionMatch
from browser_stealth.locators.resolver import ResolvedTarget
from browser_stealth.locators.vision import VisionProvider

ActionTarget = LocatorSpec | ResolvedTarget | ElementRef | VisionMatch | Any


async def human_click(
    context: Any,
    target: ActionTarget,
    *,
    timeout: float = 10.0,
    algorithm: str = "windmouse",
    hold_time: tuple[float, float] = (0.04, 0.1),
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Выполняет человеко-подобный клик по строгой цели.

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        timeout: Общий таймаут операции в секундах.
        algorithm: Алгоритм построения траектории движения курсора.
        hold_time: Диапазон времени удержания кнопки мыши в секундах.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    return await execute_click(
        context,
        target,
        timeout=timeout,
        algorithm=algorithm,
        hold_time=hold_time,
        vision_provider=vision_provider,
    )


async def human_type(
    context: Any,
    target: ActionTarget,
    *,
    text: str,
    timeout: float = 30.0,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
    react_fallback: bool = True,
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Выполняет человеко-подобный ввод текста в строгую редактируемую цель.

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        text: Текст для ввода.
        timeout: Общий таймаут операции в секундах.
        error_rate: Вероятность опечатки (0.0 - 1.0).
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        key_hold_time: Диапазон времени удержания клавиши в секундах.
        layout_error_rate: Вероятность ошибки раскладки (0.0 - 1.0).
        delayed_fix_rate: Вероятность отложенного исправления опечатки (0.0 - 1.0).
        paste_threshold: Порог длины текста для быстрой вставки.
        paste_delay_before: Диапазон паузы перед вставкой в секундах.
        paste_delay_after: Диапазон паузы после вставки в секундах.
        paste_mode: Режим быстрой вставки текста.
        react_fallback: Включать ли DOM-сверку для controlled inputs.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    return await execute_type(
        context,
        target,
        text=text,
        timeout=timeout,
        error_rate=error_rate,
        speed_wpm=speed_wpm,
        key_hold_time=key_hold_time,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
        paste_threshold=paste_threshold,
        paste_delay_before=paste_delay_before,
        paste_delay_after=paste_delay_after,
        paste_mode=paste_mode,
        react_fallback=react_fallback,
        vision_provider=vision_provider,
    )


async def human_hover(
    context: Any,
    target: ActionTarget,
    *,
    timeout: float = 10.0,
    algorithm: str = "windmouse",
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Наводит курсор мыши на строгую цель с проверкой hit-test.

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        timeout: Общий таймаут операции в секундах.
        algorithm: Алгоритм построения траектории движения курсора.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    return await execute_hover(
        context,
        target,
        timeout=timeout,
        algorithm=algorithm,
        vision_provider=vision_provider,
    )


async def human_drag(
    context: Any,
    source: ActionTarget,
    target: ActionTarget,
    *,
    timeout: float = 15.0,
    algorithm: str = "windmouse",
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Перетаскивает source на target с проверкой hit-test обоих элементов.

    Args:
        context: Контекст страницы или сессии браузера.
        source: Исходный элемент для перетаскивания.
        target: Целевой элемент назначения.
        timeout: Общий таймаут операции в секундах.
        algorithm: Алгоритм построения траектории движения курсора.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    return await execute_drag(
        context,
        source,
        target,
        timeout=timeout,
        algorithm=algorithm,
        vision_provider=vision_provider,
    )


async def human_scroll_to(
    context: Any,
    target: ActionTarget,
    *,
    timeout: float = 10.0,
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Прокручивает область видимости к цели (attached -> visible).

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        timeout: Общий таймаут операции в секундах.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    return await execute_scroll_to(
        context,
        target,
        timeout=timeout,
        vision_provider=vision_provider,
    )


__all__ = [
    "ActionTarget",
    "human_click",
    "human_drag",
    "human_hover",
    "human_scroll_to",
    "human_type",
]
