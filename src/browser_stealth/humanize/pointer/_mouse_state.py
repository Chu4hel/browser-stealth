"""Память о позиции курсора между действиями мыши."""

from __future__ import annotations

from typing import Any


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


def _remember_mouse_pos(owner: Any, x: int, y: int) -> None:
    """Сохраняет конечную позицию курсора для следующего движения.

    Args:
        owner: Объект страницы, вкладки или драйвера.
        x: Координата X, где остановился курсор.
        y: Координата Y, где остановился курсор.
    """
    try:
        setattr(owner, "_stealth_mouse_pos", (x, y))
    except Exception:
        pass
