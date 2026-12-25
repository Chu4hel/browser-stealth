"""Бэкенды мыши Playwright и nodriver за единым интерфейсом.

Детекция типа объекта страницы и низкоуровневые операции (движение, нажатие,
прокрутка) собраны здесь, чтобы сценарии клика и drag не зависели от деталей
CDP и page.mouse.
"""

from __future__ import annotations

import asyncio
import weakref
from typing import Any, Protocol

from .._actions_helpers import (
    _ensure_nodriver,
    _ensure_playwright,
    _generate_scroll_points,
    _is_nodriver,
    _is_playwright,
)
from ._trajectory import TrajectoryPoint


class MouseBackend(Protocol):
    """Операции мыши, одинаковые для всех поддерживаемых бэкендов."""

    def matches(self, page: Any) -> bool:
        """Определяет, принадлежит ли объект страницы этому бэкенду.

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.

        Returns:
            True, если объект обслуживается этим бэкендом.
        """
        ...

    async def move(self, page: Any, points: list[TrajectoryPoint]) -> None:
        """Проигрывает траекторию точками (x, y, задержка).

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.
            points: Точки траектории с индивидуальной задержкой после каждой.
        """
        ...

    async def press(self, page: Any, x: int, y: int, button: str = "left") -> None:
        """Нажимает кнопку мыши в точке (x, y).

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.
            x: Координата X точки нажатия.
            y: Координата Y точки нажатия.
            button: Кнопка мыши ('left', 'right', 'middle').
        """
        ...

    async def release(self, page: Any, x: int, y: int, button: str = "left") -> None:
        """Отпускает кнопку мыши в точке (x, y).

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.
            x: Координата X точки отпускания.
            y: Координата Y точки отпускания.
            button: Кнопка мыши ('left', 'right', 'middle').
        """
        ...

    async def scroll(
        self,
        page: Any,
        x: int,
        y: int,
        *,
        steps: int,
        delay_between_steps: float,
    ) -> None:
        """Прокручивает окно в позицию (x, y) плавными шагами.

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.
            x: Конечная горизонтальная позиция скролла.
            y: Конечная вертикальная позиция скролла.
            steps: Количество промежуточных шагов.
            delay_between_steps: Задержка между шагами в секундах.
        """
        ...


class NodriverMouse:
    """Мышь nodriver через CDP dispatch_mouse_event."""

    def __init__(self) -> None:
        """Инициализирует бэкенд с отслеживанием зажатых кнопок мыши."""
        self._buttons = 0

    def matches(self, page: Any) -> bool:
        """True для вкладок nodriver Tab.

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.

        Returns:
            True, если объект относится к nodriver.
        """
        return _is_nodriver(page)

    async def move(self, page: Any, points: list[TrajectoryPoint]) -> None:
        """Проигрывает траекторию через CDP события mouseMoved.

        Args:
            page: Вкладка nodriver Tab.
            points: Точки траектории с индивидуальной задержкой после каждой.
        """
        _ensure_nodriver()
        from nodriver.cdp import input_ as cdp_input

        for px, py, step_delay in points:
            move_kwargs: dict[str, Any] = {
                "type_": "mouseMoved",
                "x": px,
                "y": py,
            }
            if self._buttons:
                move_kwargs["buttons"] = self._buttons
            await page.send(cdp_input.dispatch_mouse_event(**move_kwargs))
            if step_delay > 0:
                await asyncio.sleep(step_delay)

    async def press(self, page: Any, x: int, y: int, button: str = "left") -> None:
        """Нажимает кнопку через CDP mousePressed.

        Args:
            page: Вкладка nodriver Tab.
            x: Координата X точки нажатия.
            y: Координата Y точки нажатия.
            button: Кнопка мыши ('left', 'right', 'middle').
        """
        _ensure_nodriver()
        from nodriver.cdp import input_ as cdp_input

        btn = _cdp_button(button)
        self._buttons = _cdp_buttons_mask(btn)
        await page.send(
            cdp_input.dispatch_mouse_event(
                type_="mousePressed",
                x=x,
                y=y,
                button=cdp_input.MouseButton(btn),
                buttons=self._buttons,
                click_count=1,
            )
        )

    async def release(self, page: Any, x: int, y: int, button: str = "left") -> None:
        """Отпускает кнопку через CDP mouseReleased.

        Args:
            page: Вкладка nodriver Tab.
            x: Координата X точки отпускания.
            y: Координата Y точки отпускания.
            button: Кнопка мыши ('left', 'right', 'middle').
        """
        _ensure_nodriver()
        from nodriver.cdp import input_ as cdp_input

        btn = _cdp_button(button)
        await page.send(
            cdp_input.dispatch_mouse_event(
                type_="mouseReleased",
                x=x,
                y=y,
                button=cdp_input.MouseButton(btn),
                buttons=0,
                click_count=1,
            )
        )
        self._buttons = 0

    async def scroll(
        self,
        page: Any,
        x: int,
        y: int,
        *,
        steps: int,
        delay_between_steps: float,
    ) -> None:
        """Прокручивает окно через window.scrollTo по шагам.

        Args:
            page: Вкладка nodriver Tab.
            x: Конечная горизонтальная позиция скролла.
            y: Конечная вертикальная позиция скролла.
            steps: Количество промежуточных шагов.
            delay_between_steps: Задержка между шагами в секундах.
        """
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


class PlaywrightMouse:
    """Мышь Playwright через page.mouse и page.evaluate."""

    def matches(self, page: Any) -> bool:
        """True для объектов Playwright Page.

        Args:
            page: Объект страницы Playwright Page или вкладки nodriver Tab.

        Returns:
            True, если объект относится к Playwright.
        """
        return _is_playwright(page)

    async def move(self, page: Any, points: list[TrajectoryPoint]) -> None:
        """Проигрывает траекторию через page.mouse.move.

        Args:
            page: Страница Playwright Page.
            points: Точки траектории с индивидуальной задержкой после каждой.
        """
        _ensure_playwright()

        for px, py, step_delay in points:
            await page.mouse.move(px, py)
            if step_delay > 0:
                await asyncio.sleep(step_delay)

    async def press(self, page: Any, x: int, y: int, button: str = "left") -> None:
        """Нажимает кнопку через page.mouse.down.

        Args:
            page: Страница Playwright Page.
            x: Координата X точки нажатия.
            y: Координата Y точки нажатия.
            button: Кнопка мыши ('left', 'right', 'middle').
        """
        _ensure_playwright()
        await page.mouse.down(button=button)

    async def release(self, page: Any, x: int, y: int, button: str = "left") -> None:
        """Отпускает кнопку через page.mouse.up.

        Args:
            page: Страница Playwright Page.
            x: Координата X точки отпускания.
            y: Координата Y точки отпускания.
            button: Кнопка мыши ('left', 'right', 'middle').
        """
        _ensure_playwright()
        await page.mouse.up(button=button)

    async def scroll(
        self,
        page: Any,
        x: int,
        y: int,
        *,
        steps: int,
        delay_between_steps: float,
    ) -> None:
        """Прокручивает окно через window.scrollTo по шагам.

        Args:
            page: Страница Playwright Page.
            x: Конечная горизонтальная позиция скролла.
            y: Конечная вертикальная позиция скролла.
            steps: Количество промежуточных шагов.
            delay_between_steps: Задержка между шагами в секундах.
        """
        _ensure_playwright()

        scroll_x = await page.evaluate("window.scrollX || window.pageXOffset || 0")
        scroll_y = await page.evaluate("window.scrollY || window.pageYOffset || 0")

        points = _generate_scroll_points(scroll_x, scroll_y, x, y, steps)
        for px, py in points:
            await page.evaluate(f"window.scrollTo({px}, {py})")
            if delay_between_steps > 0:
                await asyncio.sleep(delay_between_steps)


def _cdp_button(button: str) -> str:
    """Приводит имя кнопки к допустимому значению CDP.

    Args:
        button: Кнопка мыши ('left', 'right' или иная).

    Returns:
        'left', 'right' или 'middle'.
    """
    return "left" if button == "left" else ("right" if button == "right" else "middle")


def _cdp_buttons_mask(button: str) -> int:
    """Возвращает битовую маску зажатых кнопок для CDP ``buttons``.

    Args:
        button: Кнопка мыши ('left', 'right', 'middle').

    Returns:
        Битовая маска: left=1, right=2, middle=4.
    """
    return {"left": 1, "right": 2, "middle": 4}.get(button, 1)


_ASYNC_BACKENDS: tuple[MouseBackend, ...] = (PlaywrightMouse(),)
_NODRIVER_BACKENDS: weakref.WeakKeyDictionary[Any, NodriverMouse] = weakref.WeakKeyDictionary()
_NODRIVER_FALLBACK_BACKENDS: dict[int, tuple[weakref.ReferenceType[Any], NodriverMouse]] = {}


def _drop_nodriver_fallback_backend(key: int, page_ref: weakref.ReferenceType[Any]) -> None:
    """Удаляет резервную запись бэкенда при освобождении вкладки.

    Args:
        key: Идентификатор ``id(page)``.
        page_ref: Слабая ссылка, под которую была создана запись.
    """
    entry = _NODRIVER_FALLBACK_BACKENDS.get(key)
    if entry is not None and entry[0] is page_ref:
        _NODRIVER_FALLBACK_BACKENDS.pop(key, None)


def _nodriver_backend_for(page: Any) -> NodriverMouse:
    """Возвращает отдельный бэкенд NodriverMouse для конкретной вкладки.

    Состояние зажатых кнопок хранится по вкладке, чтобы действия в разных
    вкладках не смешивали маску кнопок.

    Args:
        page: Вкладка nodriver Tab.

    Returns:
        Экземпляр NodriverMouse, привязанный к этой вкладке.
    """
    try:
        backend = _NODRIVER_BACKENDS.get(page)
        if backend is None:
            backend = NodriverMouse()
            _NODRIVER_BACKENDS[page] = backend
        return backend
    except TypeError:
        pass

    key = id(page)
    entry = _NODRIVER_FALLBACK_BACKENDS.get(key)
    if entry is not None:
        page_ref, backend = entry
        if page_ref() is page:
            return backend
        _NODRIVER_FALLBACK_BACKENDS.pop(key, None)

    backend = NodriverMouse()
    try:
        page_ref = weakref.ref(page)
    except TypeError:
        # Без weakref нельзя проверить identity при повторном id(page):
        # не кэшируем бэкенд, чтобы не переиспользовать его для другой вкладки.
        return backend
    weakref.finalize(page, _drop_nodriver_fallback_backend, key, page_ref)
    _NODRIVER_FALLBACK_BACKENDS[key] = (page_ref, backend)
    return backend


def is_nodriver_page(page: Any) -> bool:
    """Определяет, является ли объект вкладкой nodriver.

    Args:
        page: Объект страницы Playwright, вкладки nodriver или мок.

    Returns:
        True, если объект относится к nodriver.
    """
    return _is_nodriver(page)


def resolve_async_backend(page: Any) -> MouseBackend:
    """Выбирает бэкенд мыши по типу объекта страницы.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.

    Returns:
        Реализация MouseBackend для этого объекта.

    Raises:
        ValueError: Если объект не принадлежит ни одному поддерживаемому бэкенду.
    """
    if _is_nodriver(page):
        return _nodriver_backend_for(page)
    for backend in _ASYNC_BACKENDS:
        if backend.matches(page):
            return backend
    raise ValueError(
        f"Не удалось определить тип переданного объекта: {type(page)}. "
        "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
    )
