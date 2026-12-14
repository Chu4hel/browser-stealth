"""Регрессионные тесты заноса WindMouse в соседний пункт компактного меню.

Заменяют репродукционный набор ff6c7927: после добавления bounds в
WindMouseGenerator (ISSUE-20261120-B7A1) поперечный дрейф удерживается внутри
целевого пункта, поэтому тесты проверяют отсутствие заноса, а не его наличие.
"""

from __future__ import annotations

import inspect
import itertools
import random
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth import WindMouseGenerator
from browser_stealth.humanize.actions import async_move_mouse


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


# Геометрия контекстного меню HH.ru (компактные пункты высотой 30 px).
ITEM_ABOVE = BoundingBox(x=100.0, y=105.0, width=200.0, height=30.0)
HIDE_ITEM = BoundingBox(x=100.0, y=135.0, width=200.0, height=30.0)
COMPLAIN_ITEM = BoundingBox(x=100.0, y=165.0, width=200.0, height=30.0)


def _make_generator(*, wind: float = 3.0) -> WindMouseGenerator:
    """Создаёт генератор с параметрами из ISSUE."""
    return WindMouseGenerator(gravity=9.0, wind=wind, max_step=15.0, target_area=8.0)


def _hits(
    generator: WindMouseGenerator,
    start: tuple[int, int],
    dest: tuple[int, int],
    box: BoundingBox,
    *,
    bounds: tuple[float, float, float, float] | None,
    with_delays: bool = False,
    seeds: int = 300,
) -> list[int]:
    """Возвращает seed'ы траекторий, заходящих в заданную область."""
    violated: list[int] = []
    for seed in range(seeds):
        random.seed(seed)
        raw = generator.generate(start, dest, bounds=bounds, with_delays=with_delays)
        if any(box.contains(point[0], point[1]) for point in raw):
            violated.append(seed)
    return violated


class TestMenuComplainOvershootRegression:
    """Проверяет, что bounds не даёт ветру увести курсор в соседний пункт."""

    def test_horizontal_approach_stays_inside_hide_item(self) -> None:
        """При пологом движении сбоку курсор не выходит за пункт «Скрыть»."""
        start = (350, 160)
        dest = (200, 160)
        violations = _hits(_make_generator(), start, dest, COMPLAIN_ITEM, bounds=HIDE_ITEM.bounds)
        assert not violations, f"Занос в «Пожаловаться» при seed {violations[:5]}"

    def test_horizontal_approach_does_not_enter_item_above(self) -> None:
        """Симметричный дрейф вверх также удерживается bounds."""
        start = (350, 140)
        dest = (200, 140)
        violations = _hits(_make_generator(), start, dest, ITEM_ABOVE, bounds=HIDE_ITEM.bounds)
        assert not violations, f"Занос в верхний пункт при seed {violations[:5]}"

    @pytest.mark.parametrize("wind", [3.0, 6.0, 9.0])
    def test_strong_wind_does_not_break_bounds(self, wind: float) -> None:
        """Даже сильный ветер не выносит курсор за границы целевого пункта."""
        start = (350, 160)
        dest = (200, 160)
        violations = _hits(
            _make_generator(wind=wind), start, dest, COMPLAIN_ITEM, bounds=HIDE_ITEM.bounds
        )
        assert not violations, f"Занос при wind={wind}: seed {violations[:5]}"

    def test_delayed_path_stays_inside_hide_item(self) -> None:
        """Путь с задержками (как в async_move_mouse) тоже удерживается bounds."""
        start = (350, 160)
        dest = (200, 160)
        violations = _hits(
            _make_generator(),
            start,
            dest,
            COMPLAIN_ITEM,
            bounds=HIDE_ITEM.bounds,
            with_delays=True,
        )
        assert not violations, f"Занос в «Пожаловаться» при seed {violations[:5]}"

    def test_slight_upward_approach_does_not_blow_down(self) -> None:
        """Ограничение по bounds закрывает незащищённую нижнюю сторону подъёма."""
        start = (250, 164)
        dest = (180, 162)
        generator = _make_generator()
        violations = _hits(generator, start, dest, COMPLAIN_ITEM, bounds=HIDE_ITEM.bounds)
        assert not violations, f"Занос вниз при подъёме, seed {violations[:5]}"

        for seed in range(300):
            random.seed(seed)
            points = generator.generate(start, dest, bounds=HIDE_ITEM.bounds, with_delays=False)
            assert max(y for _, y in points) <= start[1], f"Курсор ушёл ниже старта при seed {seed}"

    def test_start_outside_bounds_is_not_teleported(self) -> None:
        """Подвод извне bounds не защёлкивается внутрь элемента скачком.

        Ограничение по оси применяется только там, где старт уже лежит внутри
        bounds. При подходе снизу вверх курсор обязан пересечь промежуточную
        область — это геометрия, а не занос.
        """
        start = (200, 300)
        dest = (200, 150)
        generator = _make_generator()
        random.seed(0)
        points = generator.generate(start, dest, bounds=HIDE_ITEM.bounds, with_delays=False)

        assert points[0] == start
        assert points[-1] == dest
        max_step = max(
            abs(next_x - prev_x) + abs(next_y - prev_y)
            for (prev_x, prev_y), (next_x, next_y) in itertools.pairwise(points)
        )
        assert max_step <= 20, f"Обнаружен скачок траектории: {max_step} px"

    def test_bounds_parameter_is_supported(self) -> None:
        """WindMouseGenerator принимает bounds и в generate, и в generate_points."""
        generator = WindMouseGenerator()
        assert "bounds" in inspect.signature(generator.generate).parameters
        assert "bounds" in inspect.signature(generator.generate_points).parameters

    def test_invalid_bounds_raises(self) -> None:
        """Вырожденные bounds отвергаются, чтобы не отключать ограничение молча."""
        generator = WindMouseGenerator()
        with pytest.raises(ValueError, match="bounds"):
            generator.generate((0, 0), (10, 10), bounds=(10.0, 0.0, 10.0, 20.0))

    @pytest.mark.asyncio
    async def test_async_move_mouse_starts_from_saved_position(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Без явного start движение продолжается из _stealth_mouse_pos, а не из (0, 0)."""
        page: Any = MagicMock()
        page._stealth_mouse_pos = (400, 300)
        page.mouse = MagicMock()
        page.mouse.move = AsyncMock()
        monkeypatch.setattr(
            "browser_stealth.humanize.pointer._backends._is_playwright", lambda p: True
        )

        await async_move_mouse(page, x=200, y=150, start=None)

        calls = page.mouse.move.call_args_list
        assert calls
        first_move_x, first_move_y = calls[0].args[0], calls[0].args[1]
        assert abs(first_move_x - 400) < 50 and abs(first_move_y - 300) < 50, (
            f"Ожидался старт около (400, 300), фактически: ({first_move_x}, {first_move_y})"
        )

    @pytest.mark.asyncio
    async def test_async_move_mouse_explicit_start_overrides_saved_position(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Явный start имеет приоритет над сохранённой позицией."""
        page: Any = MagicMock()
        page._stealth_mouse_pos = (400, 300)
        page.mouse = MagicMock()
        page.mouse.move = AsyncMock()
        monkeypatch.setattr(
            "browser_stealth.humanize.pointer._backends._is_playwright", lambda p: True
        )

        await async_move_mouse(page, x=200, y=150, start=(50, 60))

        calls = page.mouse.move.call_args_list
        assert calls
        first_move_x, first_move_y = calls[0].args[0], calls[0].args[1]
        assert abs(first_move_x - 50) < 50 and abs(first_move_y - 60) < 50
