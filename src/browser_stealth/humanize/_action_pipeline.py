"""Единый pipeline для target-oriented человеко-подобных действий."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from browser_stealth._click_types import ActionResult
from browser_stealth.exceptions import ElementObscuredError
from browser_stealth.humanize.math_utils import BezierCurveGenerator, WindMouseGenerator
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators.backends.protocol import LocatorBackend, TopLevelPoint, ViewportRect
from browser_stealth.locators.models import LocatorState
from browser_stealth.locators.resolver import ElementResolver, ResolvedTarget
from browser_stealth.locators.vision import VisionProvider


def _pick_point_in_rect(rect: ViewportRect) -> TopLevelPoint:
    """Выбирает точку в центральной области элемента с небольшим естественным смещением."""
    margin_x = min(4.0, rect.width * 0.2)
    margin_y = min(4.0, rect.height * 0.2)
    dx = random.uniform(-margin_x, margin_x) if rect.width > 4 else 0.0
    dy = random.uniform(-margin_y, margin_y) if rect.height > 4 else 0.0
    return TopLevelPoint(x=rect.x + rect.width / 2.0 + dx, y=rect.y + rect.height / 2.0 + dy)


async def _move_along_trajectory(
    backend: LocatorBackend,
    *,
    start: TopLevelPoint,
    end: TopLevelPoint,
    algorithm: str,
    rect: ViewportRect,
    deadline: Deadline,
) -> None:
    bounds = (rect.x, rect.y, rect.x + rect.width, rect.y + rect.height)
    point_delays: list[float]
    if algorithm == "windmouse":
        raw_wind = WindMouseGenerator().generate(
            (int(start.x), int(start.y)),
            (int(end.x), int(end.y)),
            bounds=bounds,
        )
        points = [(px, py) for px, py, _ in raw_wind]
        point_delays = [step_delay for _, _, step_delay in raw_wind]
    else:
        points = BezierCurveGenerator().generate(
            (int(start.x), int(start.y)),
            (int(end.x), int(end.y)),
            steps=15,
            bounds=bounds,
        )
        point_delays = [0.005] * len(points)
    for (px, py), step_delay in zip(points, point_delays, strict=False):
        if deadline.expired():
            break
        await backend.move_mouse(TopLevelPoint(float(px), float(py)))
        sleep_for = min(step_delay, max(0.0, deadline.remaining()))
        if sleep_for > 0:
            await asyncio.sleep(sleep_for)
    await backend.move_mouse(end)


async def _prepare_target_for_action(
    resolver: ElementResolver,
    context: Any,
    target: Any,
    *,
    expected_state: LocatorState,
    deadline: Deadline,
    vision_provider: VisionProvider | None = None,
) -> tuple[LocatorBackend, ResolvedTarget, ViewportRect]:
    resolved = await resolver.resolve(
        context,
        target,
        timeout=deadline.remaining(),
        state=expected_state,
        vision_provider=vision_provider,
        _deadline=deadline,
    )
    backend = resolved._backend
    resolved = await resolver.re_resolve_for_action(
        backend,
        resolved,
        expected_state=expected_state,
        deadline=deadline,
        vision_provider=vision_provider,
    )
    await backend.scroll_into_view(resolved._frame_ctx, resolved._handle, deadline)
    resolved = await resolver.re_resolve_for_action(
        backend,
        resolved,
        expected_state=expected_state,
        deadline=deadline,
        vision_provider=vision_provider,
    )
    rect = await backend.get_top_level_bbox(
        resolved._frame_ctx, resolved._frame_path, resolved._handle
    )
    return backend, resolved, rect


async def _assert_hit_test(
    backend: LocatorBackend,
    resolved: ResolvedTarget,
    point: TopLevelPoint,
) -> None:
    outcome = await backend.hit_test_top_level(
        resolved._frame_ctx, resolved._frame_path, resolved._handle, point
    )
    if outcome.status not in {"target", "descendant"}:
        raise ElementObscuredError(
            f"Элемент недоступен для физического взаимодействия: status={outcome.status}",
            operation="action",
        )


async def execute_click(
    context: Any,
    target: Any,
    *,
    timeout: float = 10.0,
    algorithm: str = "windmouse",
    hold_time: tuple[float, float] = (0.04, 0.1),
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Выполняет полный pipeline человеко-подобного клика по цели.

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        timeout: Общий таймаут операции в секундах.
        algorithm: Алгоритм построения траектории движения курсора.
        hold_time: Диапазон длительности удержания кнопки мыши в секундах.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    deadline = Deadline.from_timeout(timeout)
    resolver = ElementResolver()
    async with asyncio.timeout(deadline.remaining()):
        backend, resolved, rect = await _prepare_target_for_action(
            resolver,
            context,
            target,
            expected_state="enabled",
            deadline=deadline,
            vision_provider=vision_provider,
        )
        point = _pick_point_in_rect(rect)
        await _move_along_trajectory(
            backend,
            start=TopLevelPoint(0.0, 0.0),
            end=point,
            algorithm=algorithm,
            rect=rect,
            deadline=deadline,
        )
        await _assert_hit_test(backend, resolved, point)
        await backend.mouse_down(point)
        await asyncio.sleep(min(random.uniform(*hold_time), max(0.0, deadline.remaining())))
        await backend.mouse_up(point)
        return ActionResult(
            action="click",
            status="clicked",
            target=resolved.ref,
            resolution=resolved.resolution,
            elapsed_ms=deadline.elapsed_ms(),
            candidate_count=resolved.resolution.candidate_count,
        )


async def execute_hover(
    context: Any,
    target: Any,
    *,
    timeout: float = 10.0,
    algorithm: str = "windmouse",
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Наводит курсор на цель с предварительным hit-test.

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        timeout: Общий таймаут операции в секундах.
        algorithm: Алгоритм построения траектории движения курсора.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    deadline = Deadline.from_timeout(timeout)
    resolver = ElementResolver()
    async with asyncio.timeout(deadline.remaining()):
        backend, resolved, rect = await _prepare_target_for_action(
            resolver,
            context,
            target,
            expected_state="enabled",
            deadline=deadline,
            vision_provider=vision_provider,
        )
        point = _pick_point_in_rect(rect)
        await _move_along_trajectory(
            backend,
            start=TopLevelPoint(0.0, 0.0),
            end=point,
            algorithm=algorithm,
            rect=rect,
            deadline=deadline,
        )
        await _assert_hit_test(backend, resolved, point)
        return ActionResult(
            action="hover",
            status="hovered",
            target=resolved.ref,
            resolution=resolved.resolution,
            elapsed_ms=deadline.elapsed_ms(),
            candidate_count=resolved.resolution.candidate_count,
        )


async def execute_scroll_to(
    context: Any,
    target: Any,
    *,
    timeout: float = 10.0,
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Прокручивает страницу к цели (attached -> scroll -> visible).

    Args:
        context: Контекст страницы или сессии браузера.
        target: Целевой элемент или локатор.
        timeout: Общий таймаут операции в секундах.
        vision_provider: Провайдер визуального поиска элементов, если используется.

    Returns:
        Результат выполнения действия ``ActionResult``.
    """
    deadline = Deadline.from_timeout(timeout)
    resolver = ElementResolver()
    async with asyncio.timeout(deadline.remaining()):
        resolved = await resolver.resolve(
            context,
            target,
            timeout=deadline.remaining(),
            state="attached",
            vision_provider=vision_provider,
            _deadline=deadline,
        )
        backend = resolved._backend
        await backend.scroll_into_view(resolved._frame_ctx, resolved._handle, deadline)
        resolved = await resolver.re_resolve_for_action(
            backend,
            resolved,
            expected_state="visible",
            deadline=deadline,
            vision_provider=vision_provider,
        )
        return ActionResult(
            action="scroll",
            status="scrolled",
            target=resolved.ref,
            resolution=resolved.resolution,
            elapsed_ms=deadline.elapsed_ms(),
            candidate_count=resolved.resolution.candidate_count,
        )


async def execute_type(
    context: Any,
    target: Any,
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
    """Фокусирует редактируемую цель после hit-test и выполняет ввод текста.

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
    deadline = Deadline.from_timeout(timeout)
    resolver = ElementResolver()
    async with asyncio.timeout(deadline.remaining()):
        backend, resolved, rect = await _prepare_target_for_action(
            resolver,
            context,
            target,
            expected_state="editable",
            deadline=deadline,
            vision_provider=vision_provider,
        )
        point = _pick_point_in_rect(rect)
        await _assert_hit_test(backend, resolved, point)
        await backend.mouse_down(point)
        await backend.mouse_up(point)
        await backend.type_into_handle(
            resolved._frame_ctx,
            resolved._handle,
            text,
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
        )
        return ActionResult(
            action="type",
            status="typed",
            target=resolved.ref,
            resolution=resolved.resolution,
            elapsed_ms=deadline.elapsed_ms(),
            candidate_count=resolved.resolution.candidate_count,
        )


async def execute_drag(
    context: Any,
    source: Any,
    target: Any,
    *,
    timeout: float = 15.0,
    algorithm: str = "windmouse",
    vision_provider: VisionProvider | None = None,
) -> ActionResult:
    """Выполняет drag-and-drop: проверка source перед mouse_down и target перед mouse_up.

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
    deadline = Deadline.from_timeout(timeout)
    resolver = ElementResolver()
    async with asyncio.timeout(deadline.remaining()):
        backend, src_resolved, src_rect = await _prepare_target_for_action(
            resolver,
            context,
            source,
            expected_state="enabled",
            deadline=deadline,
            vision_provider=vision_provider,
        )
        dst_resolved = await resolver.resolve(
            context,
            target,
            timeout=deadline.remaining(),
            state="enabled",
            vision_provider=vision_provider,
            _deadline=deadline,
        )
        src_point = _pick_point_in_rect(src_rect)
        await _move_along_trajectory(
            backend,
            start=TopLevelPoint(0.0, 0.0),
            end=src_point,
            algorithm=algorithm,
            rect=src_rect,
            deadline=deadline,
        )
        await _assert_hit_test(backend, src_resolved, src_point)
        await backend.mouse_down(src_point)

        try:
            dst_resolved = await resolver.re_resolve_for_action(
                backend,
                dst_resolved,
                expected_state="enabled",
                deadline=deadline,
                vision_provider=vision_provider,
            )
            dst_rect = await backend.get_top_level_bbox(
                dst_resolved._frame_ctx, dst_resolved._frame_path, dst_resolved._handle
            )
            dst_point = _pick_point_in_rect(dst_rect)
            await _move_along_trajectory(
                backend,
                start=src_point,
                end=dst_point,
                algorithm=algorithm,
                rect=dst_rect,
                deadline=deadline,
            )
            await _assert_hit_test(backend, dst_resolved, dst_point)
        finally:
            await backend.mouse_up(dst_point if "dst_point" in locals() else src_point)

        return ActionResult(
            action="drag",
            status="dragged",
            target=dst_resolved.ref,
            resolution=dst_resolved.resolution,
            elapsed_ms=deadline.elapsed_ms(),
            candidate_count=dst_resolved.resolution.candidate_count,
        )


__all__ = [
    "execute_click",
    "execute_drag",
    "execute_hover",
    "execute_scroll_to",
    "execute_type",
]
