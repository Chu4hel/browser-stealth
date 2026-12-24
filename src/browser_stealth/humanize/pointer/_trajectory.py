"""Генерация точек траектории курсора без привязки к бэкенду браузера."""

from __future__ import annotations

from ..math_utils import BezierCurveGenerator, WindMouseGenerator

TrajectoryPoint = tuple[int, int, float]


def normalize_algorithm(algorithm: str) -> str:
    """Приводит имя алгоритма к виду без разделителей.

    Args:
        algorithm: Имя алгоритма в свободной форме ('windmouse', 'wind_mouse', 'bezier').

    Returns:
        Имя алгоритма без подчёркиваний и дефисов в нижнем регистре.
    """
    return algorithm.lower().replace("_", "").replace("-", "")


def generate_trajectory(
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    algorithm: str,
    steps: int,
    delay_between_steps: float,
    bounds: tuple[float, float, float, float] | None = None,
    gravity: float | None = None,
    wind: float | None = None,
    max_step: float | None = None,
    target_area: float | None = None,
) -> list[TrajectoryPoint]:
    """Строит точки движения (x, y, задержка) для выбранного алгоритма.

    Args:
        start: Начальные координаты курсора.
        end: Конечные координаты курсора.
        algorithm: Алгоритм движения ('windmouse' или 'bezier').
        steps: Количество промежуточных шагов (для алгоритма 'bezier').
        delay_between_steps: Задержка между шагами в секундах (для алгоритма 'bezier').
        bounds: Границы целевого элемента (x_min, y_min, x_max, y_max).
        gravity: Переопределение силы гравитации WindMouse.
        wind: Переопределение силы ветра WindMouse.
        max_step: Переопределение максимального шага WindMouse.
        target_area: Переопределение радиуса целевой зоны WindMouse.

    Returns:
        Список точек с индивидуальной задержкой после каждой.
    """
    if normalize_algorithm(algorithm) == "windmouse":
        params: dict[str, float] = {}
        if gravity is not None:
            params["gravity"] = gravity
        if wind is not None:
            params["wind"] = wind
        if max_step is not None:
            params["max_step"] = max_step
        if target_area is not None:
            params["target_area"] = target_area
        return [
            (px, py, step_delay)
            for px, py, step_delay in WindMouseGenerator(**params).generate(
                start, end, bounds=bounds
            )
        ]
    return [
        (px, py, delay_between_steps)
        for px, py in BezierCurveGenerator().generate(start, end, steps=steps, bounds=bounds)
    ]
