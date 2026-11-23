"""Тесты воспроизведения бага заноса мыши WindMouse в соседний пункт 'Пожаловаться'.

Воспроизводит реальные условия HH.ru и компактных всплывающих меню:
1. Пологое/горизонтальное перемещение: боковой ветер не ограничен по оси Y (40-90% заносов).
2. Слегка восходящее пологое движение (start_y=164, dest_y=162): ограничение max() защищает
   только верх, но позволяет ветру выбить курсор вниз в опасный соседний пункт (55% заносов).
3. Подход снизу вверх (start_y=300, dest_y=150): курсор неизбежно пересекает смежный пункт (100%).
4. Отсутствие параметра bounds в WindMouseGenerator (нет возможности защитить границы меню).
5. Игнорирование _stealth_mouse_pos в async_move_mouse при start=None (сброс в (0, 0)).
"""

from __future__ import annotations

import inspect
import random
from typing import NamedTuple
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


# Геометрия контекстного меню HH.ru (компактные пункты меню высотой 30px)
# Пункт «Скрыть эту вакансию»
HIDE_ITEM = BoundingBox(x=100.0, y=135.0, width=200.0, height=30.0)
# Пункт «Пожаловаться на вакансию» (расположен ровно под ним)
COMPLAIN_ITEM = BoundingBox(x=100.0, y=165.0, width=200.0, height=30.0)


class TestMenuComplainOvershootReproduction:
    """Воспроизведение уязвимости WindMouse к заносу в смежный пункт меню."""

    def test_reproduce_horizontal_drift_overshoot_into_complain_item(self) -> None:
        """Воспроизводит занос при пологом/горизонтальном приближении курсора к пункту меню.

        Когда курсор подходит к пункту «Скрыть» сбоку (start_y == dest_y),
        условие 'dest_y > start_y' в math_utils.py не срабатывает. Боковой ветер (wind)
        свободно сносит курсор по вертикали вниз на 5+ px, попадая в зону «Пожаловаться».
        """
        generator = WindMouseGenerator(gravity=9.0, wind=3.0, max_step=15.0, target_area=8.0)
        # Целевая точка в нижней половине пункта «Скрыть» (y=160, допустимо внутри 135..165)
        dest = (200, 160)
        start = (350, 160)

        overshoot_seeds: list[int] = []
        total_trials = 300

        for seed in range(total_trials):
            random.seed(seed)
            trajectory = generator.generate(start, dest, with_delays=False)
            if any(COMPLAIN_ITEM.contains(x, y) for x, y in trajectory):
                overshoot_seeds.append(seed)

        overshoot_rate = (len(overshoot_seeds) / total_trials) * 100
        # Баг отловлен: при пологом горизонтальном движении > 40% заносов в «Пожаловаться»
        assert len(overshoot_seeds) > 0, "Ожидался занос курсора при горизонтальном движении"
        assert overshoot_rate > 35.0, (
            f"Ожидалась частота заноса > 35%, фактически: {overshoot_rate:.1f}% ({len(overshoot_seeds)}/{total_trials})"
        )

    def test_reproduce_slight_upward_trajectory_blows_down_into_complain(self) -> None:
        """Воспроизводит занос при пологом движении снизу-сбоку (start_y=164, dest_y=162).

        При start_y=164 и dest_y=162 условие dest_y < start_y включает current_y = max(current_y, dest_y),
        что защищает от ухода вверх (< 162), но оставляет незащищенным уход вниз (> 165).
        Случайный ветер w_y уносит курсор в зону 165..195 (пункт «Пожаловаться») с частотой > 50%.
        """
        generator = WindMouseGenerator(gravity=9.0, wind=3.0, max_step=15.0, target_area=8.0)
        start = (250, 164)
        dest = (180, 162)

        violations = 0
        total = 200

        for seed in range(total):
            random.seed(seed)
            trajectory = generator.generate(start, dest, with_delays=False)
            if any(COMPLAIN_ITEM.contains(x, y) for x, y in trajectory):
                violations += 1

        overshoot_rate = (violations / total) * 100
        # Баг воспроизводится в ~55% случаев
        assert violations > 0, "Ожидалось выявление заноса при пологом движении снизу-сбоку"
        assert overshoot_rate >= 40.0, (
            f"Ожидалась частота заноса >= 40%, фактически: {overshoot_rate:.1f}% ({violations}/{total})"
        )

    def test_reproduce_bottom_up_approach_crosses_complain_item(self) -> None:
        """Воспроизводит пересечение пункта 'Пожаловаться' при движении курсора снизу вверх.

        Если до открытия меню курсор находился в нижней части карточки вакансии (y=300),
        движение снизу вверх к пункту 'Скрыть' (y=150) физически пересекает пункт
        'Пожаловаться' (y: 165..195), вызывая паразитный hover и возможный миссклик.
        """
        generator = WindMouseGenerator(gravity=9.0, wind=3.0, max_step=15.0, target_area=8.0)
        start = (200, 300)
        dest = (200, 150)

        crossings = 0
        total = 100

        for seed in range(total):
            random.seed(seed)
            trajectory = generator.generate(start, dest, with_delays=False)
            # Траектория снизу вверх пересекает 'Пожаловаться' на пути к цели
            if any(COMPLAIN_ITEM.contains(x, y) for x, y in trajectory):
                crossings += 1

        # 100% траекторий снизу вверх пересекают опасный соседний пункт
        assert crossings == total, (
            f"Все траектории снизу вверх должны пересекать пункт 'Пожаловаться', фактически: {crossings}/{total}"
        )

    def test_windmouse_lacks_bounds_parameter_support(self) -> None:
        """Проверяет отсутствие поддержки безопасных границ (bounds) в сигнатуре WindMouseGenerator.

        В отличие от TouchGestureGenerator.generate_tap(bounds=...), генератор
        WindMouse не принимает bounding box целевого элемента и не может удержать
        траекторию внутри допустимой области.
        """
        generator = WindMouseGenerator()
        sig = inspect.signature(generator.generate)
        # Параметр 'bounds' в сигнатуре отсутствует
        assert "bounds" not in sig.parameters, (
            "WindMouseGenerator.generate уже имеет параметр 'bounds'"
        )

    @pytest.mark.asyncio
    async def test_async_move_mouse_resets_start_to_origin_instead_of_saved_position(
        self,
    ) -> None:
        """Воспроизводит сброс начальной координаты в (0, 0) вместо _stealth_mouse_pos.

        Если курсор уже находился в позиции (400, 300) (например, после предыдущего клика),
        вызов async_move_mouse без явного start использует (0, 0), телепортируя начало пути
        в левый верхний угол экрана и прочерчивая путь через весь документ.
        """
        # Моделируем объект страницы с сохраненной позицией мыши
        mock_page = MagicMock()
        mock_page._stealth_mouse_pos = (400, 300)
        mock_page.mouse = MagicMock()
        mock_page.mouse.move = AsyncMock()

        # Импортируем внутренний помощник проверки nodriver/playwright
        from browser_stealth.humanize import _actions_helpers

        orig_is_playwright = _actions_helpers._is_playwright
        _actions_helpers._is_playwright = lambda p: True
        try:
            # Вызываем async_move_mouse с start=None
            await async_move_mouse(mock_page, x=200, y=150, start=None)

            # Проверяем первый вызов move: он начался из точки около (0, 0), а не (400, 300)
            calls = mock_page.mouse.move.call_args_list
            assert len(calls) > 0
            first_move_x, first_move_y = calls[0].args[0], calls[0].args[1]
            # Начало движения было около 0, 0 (а не около 400, 300)
            assert first_move_x < 50 and first_move_y < 50, (
                f"Ожидался старт из (0, 0), фактически: ({first_move_x}, {first_move_y})"
            )
        finally:
            _actions_helpers._is_playwright = orig_is_playwright
