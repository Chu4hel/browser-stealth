"""Регрессионные тесты поперечного дрейфа WindMouse внутри bounds цели.

Раньше ограничение в math_utils.py работало только по осям движения, и при
горизонтальном или почти горизонтальном подходе ветер уводил курсор по Y в
соседний пункт компактного меню (ISSUE-20261120-B7A1). Теперь bounds целевого
элемента удерживает поперечный дрейф: если старт лежит внутри bounds по оси,
курсор не выходит за неё.
"""

from __future__ import annotations

import random
from typing import NamedTuple

import pytest

from browser_stealth import WindMouseGenerator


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


def _make_generator(*, wind: float = 3.0) -> WindMouseGenerator:
    """Создаёт генератор с параметрами из ISSUE."""
    return WindMouseGenerator(gravity=9.0, wind=wind, max_step=15.0, target_area=8.0)


def _trajectories(
    generator: WindMouseGenerator,
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    bounds: tuple[float, float, float, float] | None,
    seeds: int = 300,
    with_delays: bool = False,
) -> list[list[tuple[int, int]]]:
    """Генерирует по одной траектории на каждый seed, отбрасывая задержки.

    Args:
        generator: Генератор WindMouse.
        start: Начальная точка.
        end: Конечная точка.
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max).
        seeds: Количество детерминированных прогонов.
        with_delays: Запрашивать ли точки с задержками (как в async_move_mouse).

    Returns:
        Список траекторий из пар (x, y).
    """
    trajectories: list[list[tuple[int, int]]] = []
    for seed in range(seeds):
        random.seed(seed)
        raw = generator.generate(start, end, bounds=bounds, with_delays=with_delays)
        trajectories.append([(point[0], point[1]) for point in raw])
    return trajectories


def _hits(
    trajectories: list[list[tuple[int, int]]], box: BoundingBox
) -> list[list[tuple[int, int]]]:
    """Возвращает траектории, заходящие в заданную область."""
    return [
        trajectory for trajectory in trajectories if any(box.contains(x, y) for x, y in trajectory)
    ]


@pytest.mark.parametrize(
    ("dest_y", "neighbour"),
    [(160, COMPLAIN_ITEM), (140, ITEM_ABOVE)],
    ids=["down-into-complain", "up-into-item-above"],
)
def test_horizontal_drift_stays_inside_target_item(dest_y: int, neighbour: BoundingBox) -> None:
    """Поперечный ветер не выносит курсор ни вниз, ни вверх за пределы пункта."""
    start = (350, dest_y)
    dest = (200, dest_y)
    trajectories = _trajectories(_make_generator(), start, dest, bounds=HIDE_ITEM.bounds)

    assert not _hits(trajectories, neighbour)


def test_bounds_confinement_holds_for_any_wind() -> None:
    """Даже при сильном ветре курсор остаётся в коридоре целевого пункта."""
    start = (350, 160)
    dest = (200, 160)
    for wind in (1.0, 3.0, 6.0, 9.0):
        trajectories = _trajectories(
            _make_generator(wind=wind), start, dest, bounds=HIDE_ITEM.bounds
        )
        assert not _hits(trajectories, COMPLAIN_ITEM), f"Занос при wind={wind}"
        assert all(
            HIDE_ITEM.y < y < HIDE_ITEM.y + HIDE_ITEM.height
            for trajectory in trajectories
            for _, y in trajectory
        ), f"Ветер вывел курсор за пункт при wind={wind}"


def test_delayed_trajectory_stays_inside_target_item() -> None:
    """Реальный путь async_move_mouse (with_delays=True) также удерживается bounds."""
    start = (350, 160)
    dest = (200, 160)
    trajectories = _trajectories(
        _make_generator(), start, dest, bounds=HIDE_ITEM.bounds, with_delays=True
    )

    assert not _hits(trajectories, COMPLAIN_ITEM)


def test_upward_approach_does_not_drift_below_start_row() -> None:
    """При подъёме bounds закрывает нижнюю сторону, которую не защищал max()."""
    start = (250, 164)
    dest = (180, 162)
    trajectories = _trajectories(_make_generator(), start, dest, bounds=HIDE_ITEM.bounds)

    assert not _hits(trajectories, COMPLAIN_ITEM)
    assert all(y >= dest[1] for trajectory in trajectories for _, y in trajectory)
    assert all(max(y for _, y in trajectory) <= start[1] for trajectory in trajectories)


def test_short_horizontal_move_stays_inside_item() -> None:
    """Короткий подвод остаётся безопасным и с bounds."""
    start = (210, 160)
    dest = (200, 160)
    trajectories = _trajectories(_make_generator(), start, dest, bounds=HIDE_ITEM.bounds)

    assert not _hits(trajectories, COMPLAIN_ITEM)
