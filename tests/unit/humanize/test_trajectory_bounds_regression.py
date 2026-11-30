"""Регрессионные тесты похожих заносов за пределы целевого элемента.

Проверяют соседние с WindMouse пути, где траектория тоже могла выйти за
компактный пункт меню:

* BezierCurveGenerator — алгоритм по умолчанию в async_move_mouse, чьи
  контрольные точки при deviation=0.2 уводили курсор по Y на 20+ px;
* TouchGestureGenerator.generate_tap — зажим по bounds попадал ровно на
  границу max_y, которая уже принадлежит соседнему пункту;
* вертикальный подход WindMouse — поперечный дрейф по X при сильном ветре.

Свайпы используют тот же Bezier и без bounds вылетают из узкой полосы; у pinch
проверяется, что явно заданные расстояния не бывают отрицательными.
"""

from __future__ import annotations

import random
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth import (
    BezierCurveGenerator,
    TouchGestureGenerator,
    TouchPoint,
    WindMouseGenerator,
)
from browser_stealth.humanize.actions import async_move_mouse
from browser_stealth.humanize.touch import async_touch_swipe, async_touch_tap


class BoundingBox(NamedTuple):
    """Прямоугольная область элемента в экранных координатах."""

    x: float
    y: float
    width: float
    height: float

    def contains(self, px: float, py: float) -> bool:
        """Проверяет попадание точки в пределы элемента.

        Args:
            px: Координата X.
            py: Координата Y.

        Returns:
            True, если точка лежит внутри прямоугольника или на его границе.
        """
        return self.x <= px <= (self.x + self.width) and self.y <= py <= (self.y + self.height)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Возвращает границы в формате (x_min, y_min, x_max, y_max)."""
        return (self.x, self.y, self.x + self.width, self.y + self.height)


# Контекстное меню hh.ru: три пункта по 30 px друг под другом.
ITEM_ABOVE = BoundingBox(x=100.0, y=105.0, width=200.0, height=30.0)
HIDE_ITEM = BoundingBox(x=100.0, y=135.0, width=200.0, height=30.0)
COMPLAIN_ITEM = BoundingBox(x=100.0, y=165.0, width=200.0, height=30.0)
# Соседние по горизонтали области того же ряда меню.
LEFT_ITEM = BoundingBox(x=0.0, y=135.0, width=100.0, height=30.0)
RIGHT_ITEM = BoundingBox(x=300.0, y=135.0, width=100.0, height=30.0)
# Широкая полоса (карусель/слайдер) для горизонтального свайпа.
WIDE_ROW = BoundingBox(x=100.0, y=135.0, width=400.0, height=30.0)
# Узкая вертикальная колонка для длинного свайпа.
COLUMN = BoundingBox(x=280.0, y=0.0, width=40.0, height=600.0)
LEFT_COLUMN = BoundingBox(x=240.0, y=0.0, width=40.0, height=600.0)
RIGHT_COLUMN = BoundingBox(x=320.0, y=0.0, width=40.0, height=600.0)


def _violations(
    points: list[tuple[float, float]], boxes: tuple[BoundingBox, ...]
) -> list[tuple[float, float]]:
    """Возвращает точки, попавшие хотя бы в одну из соседних областей."""
    return [point for point in points if any(box.contains(*point) for box in boxes)]


@pytest.mark.parametrize("deviation", [0.1, 0.2, 0.5])
def test_bezier_horizontal_drift_stays_inside_item(deviation: float) -> None:
    """Bezier с bounds не выносит курсор по Y в соседний пункт меню.

    Без ограничения при deviation=0.2 занос в «Пожаловаться» наблюдался
    в 43% прогонов: отклонение контрольных точек достигало 30 px.
    """
    generator = BezierCurveGenerator()
    offenders: list[tuple[int, tuple[float, float]]] = []

    for seed in range(300):
        random.seed(seed)
        points = generator.generate(
            (350, 160), (200, 160), steps=30, deviation=deviation, bounds=HIDE_ITEM.bounds
        )
        offenders.extend(
            (seed, point) for point in _violations(points, (COMPLAIN_ITEM, ITEM_ABOVE))
        )

    assert not offenders, f"Bezier зашёл в соседний пункт: {offenders[:5]}"


def test_bezier_vertical_approach_keeps_x_inside_item() -> None:
    """При подводе сверху контрольные точки не выносят курсор по X за меню."""
    generator = BezierCurveGenerator()
    offenders: list[tuple[int, tuple[float, float]]] = []

    for seed in range(300):
        random.seed(seed)
        points = generator.generate(
            (200, 100), (200, 150), steps=30, deviation=0.2, bounds=HIDE_ITEM.bounds
        )
        offenders.extend((seed, point) for point in _violations(points, (LEFT_ITEM, RIGHT_ITEM)))

    assert not offenders, f"Bezier вышел за пункт по X: {offenders[:5]}"


def test_bezier_invalid_bounds_raises() -> None:
    """Вырожденные bounds в Bezier отвергаются так же, как в WindMouse."""
    with pytest.raises(ValueError, match="bounds"):
        BezierCurveGenerator().generate((0, 0), (10, 10), bounds=(0.0, 10.0, 0.0, 20.0))


@pytest.mark.asyncio
async def test_async_move_mouse_bezier_bounds_confines_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """async_move_mouse с algorithm='bezier' пробрасывает bounds в Bezier."""
    page: Any = MagicMock()
    page.mouse = MagicMock()
    page.mouse.move = AsyncMock()
    monkeypatch.setattr("browser_stealth.humanize.pointer.actions._is_playwright", lambda p: True)
    monkeypatch.setattr("browser_stealth.humanize.pointer.actions.asyncio.sleep", AsyncMock())
    random.seed(0)

    await async_move_mouse(
        page,
        x=200,
        y=160,
        start=(350, 160),
        algorithm="bezier",
        bounds=HIDE_ITEM.bounds,
    )

    points = [(call.args[0], call.args[1]) for call in page.mouse.move.call_args_list]
    assert points
    assert not _violations(points, (COMPLAIN_ITEM, ITEM_ABOVE))


def test_touch_tap_bottom_edge_does_not_cross_into_neighbour() -> None:
    """Тап по нижней границе пункта не попадает пикселем в «Пожаловаться».

    jitter=5/1.5 даёт сдвиг до 5 px, поэтому без ограничения касание уходило
    в y=165..168. Зажим в bounds должен оставлять 1 px запаса до границы.
    """
    generator = TouchGestureGenerator(jitter=5.0 / 1.5)
    offenders: list[tuple[int, float, float]] = []

    for seed in range(100):
        random.seed(seed)
        points = generator.generate_tap(200, 163, bounds=HIDE_ITEM.bounds)
        offenders.extend(
            (seed, point.x, point.y) for point in points if COMPLAIN_ITEM.contains(point.x, point.y)
        )

    assert not offenders, f"Тап вышел в «Пожаловаться»: {offenders[:5]}"


def test_touch_tap_top_edge_does_not_cross_into_item_above() -> None:
    """Симметрично тап по верхней границе не задевает пункт выше."""
    generator = TouchGestureGenerator(jitter=5.0 / 1.5)
    offenders: list[tuple[int, float, float]] = []

    for seed in range(100):
        random.seed(seed)
        points = generator.generate_tap(200, 137, bounds=HIDE_ITEM.bounds)
        offenders.extend(
            (seed, point.x, point.y) for point in points if ITEM_ABOVE.contains(point.x, point.y)
        )

    assert not offenders, f"Тап вышел в верхний пункт: {offenders[:5]}"


def test_windmouse_vertical_approach_keeps_x_inside_item() -> None:
    """При вертикальном подводе сильный ветер не выносит курсор по X вбок."""
    generator = WindMouseGenerator(gravity=9.0, wind=9.0, max_step=15.0, target_area=8.0)
    offenders: list[tuple[int, tuple[int, int]]] = []

    for seed in range(300):
        random.seed(seed)
        points = generator.generate(
            (200, 100), (200, 150), bounds=HIDE_ITEM.bounds, with_delays=False
        )
        offenders.extend((seed, point) for point in _violations(points, (LEFT_ITEM, RIGHT_ITEM)))

    assert not offenders, f"Ветер вынес курсор по X: {offenders[:5]}"


def test_swipe_horizontal_curve_stays_inside_narrow_row() -> None:
    """Боковой изгиб свайпа не выносит палец в соседний ряд элементов.

    Без bounds свайп 110→490 внутри полосы высотой 30 px выходил за неё
    в 79% прогонов: deviation=0.2 даёт изгиб до 38 px по Y.
    """
    generator = TouchGestureGenerator()
    offenders: list[tuple[int, float, float]] = []

    for seed in range(300):
        random.seed(seed)
        points = generator.generate_swipe((110, 150), (490, 150), bounds=WIDE_ROW.bounds)
        offenders.extend(
            (seed, point.x, point.y)
            for point in points
            if COMPLAIN_ITEM.contains(point.x, point.y) or ITEM_ABOVE.contains(point.x, point.y)
        )

    assert not offenders, f"Свайп вышел из полосы: {offenders[:5]}"


def test_swipe_vertical_curve_stays_inside_narrow_column() -> None:
    """Длинный вертикальный свайп не выходит боком за узкую колонку.

    Без bounds изгиб 0.2 * 380 ≈ 76 px, занос в соседние колонки — 61%.
    """
    generator = TouchGestureGenerator()
    offenders: list[tuple[int, float, float]] = []

    for seed in range(300):
        random.seed(seed)
        points = generator.generate_swipe((300, 110), (300, 490), bounds=COLUMN.bounds)
        offenders.extend(
            (seed, point.x, point.y)
            for point in points
            if LEFT_COLUMN.contains(point.x, point.y) or RIGHT_COLUMN.contains(point.x, point.y)
        )

    assert not offenders, f"Свайп вышел из колонки: {offenders[:5]}"


@pytest.mark.asyncio
async def test_async_touch_swipe_passes_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """async_touch_swipe пробрасывает bounds в генератор и не вылетает из полосы."""
    page: Any = MagicMock()
    page.mouse = MagicMock()
    page.mouse.move = AsyncMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()
    monkeypatch.setattr("browser_stealth.humanize.touch.actions._is_playwright", lambda p: True)
    monkeypatch.setattr("browser_stealth.humanize.touch.actions.asyncio.sleep", AsyncMock())
    random.seed(0)

    await async_touch_swipe(page, (110, 150), (490, 150), bounds=WIDE_ROW.bounds)

    points = [(call.args[0], call.args[1]) for call in page.mouse.move.call_args_list]
    assert points
    assert not _violations(points, (COMPLAIN_ITEM, ITEM_ABOVE))


@pytest.mark.asyncio
async def test_async_touch_tap_passes_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """async_touch_tap пробрасывает bounds в generate_tap."""
    page: Any = MagicMock()
    page.touchscreen = MagicMock()
    page.touchscreen.tap = AsyncMock()
    seen: dict[str, Any] = {}

    def fake_generate_tap(
        self: TouchGestureGenerator, x: float, y: float, **kwargs: Any
    ) -> list[TouchPoint]:
        seen.update(kwargs)
        return [TouchPoint(x=200.0, y=160.0)]

    monkeypatch.setattr(TouchGestureGenerator, "generate_tap", fake_generate_tap)

    await async_touch_tap(page, 200, 163, bounds=HIDE_ITEM.bounds)

    assert seen["bounds"] == HIDE_ITEM.bounds
    page.touchscreen.tap.assert_awaited_once_with(200, 163)


@pytest.mark.parametrize("start_distance,end_distance", [(-1.0, 10.0), (10.0, -1.0)])
def test_pinch_negative_distance_raises(start_distance: float, end_distance: float) -> None:
    """Отрицательное расстояние сближает пальцы наоборот и не имеет смысла."""
    with pytest.raises(ValueError, match="отрицательн"):
        TouchGestureGenerator().generate_pinch((200, 150), start_distance, end_distance)


def test_pinch_jitter_does_not_compound_beyond_requested_span() -> None:
    """Разброс пальцев остаётся в пределах заданного расстояния плюс jitter."""
    generator = TouchGestureGenerator(jitter=3.0)
    # start_distance=100 → пальцы на x=150..250, end_distance=40 → 180..220.
    # Допуск 3.1 px на микроколебания, круглых выходов за него быть не должно.
    allowed = BoundingBox(x=145.0, y=145.0, width=110.0, height=10.0)
    offenders: list[tuple[int, float, float]] = []

    for seed in range(300):
        random.seed(seed)
        pairs = generator.generate_pinch((200, 150), 100, 40, angle=0.0)
        for finger1, finger2 in pairs:
            offenders.extend(
                (seed, point.x, point.y)
                for point in (finger1, finger2)
                if not allowed.contains(point.x, point.y)
            )

    assert not offenders, f"Pinch вышел за пределы жеста: {offenders[:5]}"


def test_generate_points_matches_generate_with_bounds() -> None:
    """generate_points передаёт bounds и даёт тот же путь, что generate."""
    generator = WindMouseGenerator()
    random.seed(42)
    without_delays = generator.generate(
        (350, 160), (200, 160), bounds=HIDE_ITEM.bounds, with_delays=False
    )
    random.seed(42)
    points = generator.generate_points((350, 160), (200, 160), bounds=HIDE_ITEM.bounds)

    assert points == [(point[0], point[1]) for point in without_delays]
    assert not _violations(points, (COMPLAIN_ITEM,))
