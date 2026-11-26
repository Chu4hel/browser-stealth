"""Визуальный курсор, управляемый программой внутри веб-страницы."""

from __future__ import annotations

import asyncio
import math
import secrets
from collections.abc import Awaitable
from types import TracebackType
from typing import Any, Self

from browser_stealth.connection import is_browser_connection_error, is_ws_closed
from browser_stealth.humanize._deps import _ensure_nodriver, _is_nodriver, _is_playwright
from browser_stealth.humanize._scripts_virtual_cursor import (
    CursorAction,
    build_virtual_cursor_script,
)
from browser_stealth.logging import get_logger

logger = get_logger(__name__)


def _coordinate(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} должен быть числом.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} должен быть конечным числом.")
    return result


def _status(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        if raw.get("type") == "string":
            return str(raw.get("value", ""))
        return str(raw.get("status", ""))
    if isinstance(raw, (list, tuple)):
        for key, value in raw:
            if key == "status":
                return _status(value)
        for item in raw:
            status = _status(item)
            if status:
                return status
    return ""


class VirtualCursor:
    """Отображает SVG-стрелку и короткий след непосредственно в документе страницы.

    Args:
        page: Async Playwright Page или nodriver Tab.
        x: Начальная горизонтальная координата в CSS-пикселях viewport.
        y: Начальная вертикальная координата в CSS-пикселях viewport.
        visible: Показывать ли курсор сразу после установки.
        trail_length: Максимальное число точек в следу от 2 до 100.
        timeout: Таймаут одного браузерного вызова в секундах.
    """

    def __init__(
        self,
        page: Any,
        *,
        x: float = 0.0,
        y: float = 0.0,
        visible: bool = True,
        trail_length: int = 12,
        timeout: float = 5.0,
    ) -> None:
        if page is None:
            raise ValueError("Для VirtualCursor требуется страница браузера.")
        if _is_nodriver(page):
            backend = "nodriver"
        elif _is_playwright(page):
            backend = "playwright"
        else:
            raise TypeError("VirtualCursor поддерживает только Playwright Page и nodriver Tab.")
        if not isinstance(visible, bool):
            raise TypeError("visible должен быть булевым значением.")
        if isinstance(trail_length, bool) or not isinstance(trail_length, int):
            raise TypeError("trail_length должен быть целым числом.")
        if not 2 <= trail_length <= 100:
            raise ValueError("trail_length должен находиться в диапазоне от 2 до 100.")
        timeout_value = _coordinate(timeout, "timeout")
        if timeout_value <= 0:
            raise ValueError("timeout должен быть больше нуля.")

        self._page = page
        self._backend = backend
        self._x = _coordinate(x, "x")
        self._y = _coordinate(y, "y")
        self._visible = visible
        self._trail_length = trail_length
        self._timeout = timeout_value
        self._token = secrets.token_urlsafe(18)
        self._script_id: Any = None
        self._script_session_id: Any = None
        self._installed = False
        self._removed = False

    async def __aenter__(self) -> Self:
        """Устанавливает курсор и возвращает этот экземпляр."""
        return await self.install()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Удаляет курсор при выходе из контекста."""
        await self.remove()

    async def install(self) -> Self:
        """Устанавливает курсор в текущем документе и в будущих документах.

        Returns:
            Этот экземпляр VirtualCursor.

        Raises:
            RuntimeError: Если страница закрыта или курсор уже принадлежит другому handle.
        """
        self._ensure_active()
        try:
            if not self._installed:
                script = self._script("install")
                if self._backend == "playwright":
                    await self._with_timeout(self._page.add_init_script(script), "install preload")
                else:
                    await self._install_nodriver_preload(script)
                self._installed = True
            await self._run("install")
        except Exception:
            self._installed = False
            await self._rollback_preload()
            raise
        return self

    async def move_to(self, x: float, y: float) -> None:
        """Перемещает стрелку и добавляет новую точку в след.

        Args:
            x: Координата кончика стрелки по горизонтали в CSS-пикселях viewport.
            y: Координата кончика стрелки по вертикали в CSS-пикселях viewport.

        Raises:
            ValueError: Если координаты не являются конечными числами.
        """
        target_x = _coordinate(x, "x")
        target_y = _coordinate(y, "y")
        await self._ensure_installed()
        previous = (self._x, self._y)
        self._x, self._y = target_x, target_y
        try:
            await self._run("move")
        except Exception:
            self._x, self._y = previous
            raise

    async def show(self) -> None:
        """Показывает курсор в последней позиции и очищает старый след."""
        await self._ensure_installed()
        previous = self._visible
        self._visible = True
        try:
            await self._run("show")
        except Exception:
            self._visible = previous
            raise

    async def hide(self) -> None:
        """Скрывает курсор без изменения последней позиции."""
        await self._ensure_installed()
        previous = self._visible
        self._visible = False
        try:
            await self._run("hide")
        except Exception:
            self._visible = previous
            raise

    async def remove(self) -> None:
        """Удаляет курсор и отключает его создание в будущих документах."""
        if self._removed:
            return
        if not self._installed:
            self._removed = True
            return

        if self._backend == "playwright":
            try:
                await self._with_timeout(
                    self._page.add_init_script(self._script("remove")), "remove preload"
                )
            except Exception as exc:
                logger.debug(
                    "Не удалось отключить Playwright preload виртуального курсора: %s", exc
                )
        else:
            await self._disable_nodriver_preload()

        try:
            await self._run("remove")
        except Exception as exc:
            logger.debug("Не удалось удалить виртуальный курсор из текущего документа: %s", exc)
        self._installed = False
        self._removed = True

    def _script(self, action: CursorAction) -> str:
        return build_virtual_cursor_script(
            token=self._token,
            action=action,
            x=self._x,
            y=self._y,
            visible=self._visible,
            trail_length=self._trail_length,
        )

    async def _ensure_installed(self) -> None:
        if not self._installed:
            await self.install()

    def _ensure_active(self) -> None:
        if self._removed:
            raise RuntimeError("VirtualCursor уже удалён и не может быть использован повторно.")
        closed = getattr(self._page, "closed", None)
        if closed is True:
            raise RuntimeError("Страница браузера закрыта.")
        if self._backend == "playwright":
            is_closed = getattr(self._page, "is_closed", None)
            if callable(is_closed) and is_closed():
                raise RuntimeError("Страница браузера закрыта.")
        else:
            socket = getattr(self._page, "socket", None) or getattr(self._page, "websocket", None)
            if is_ws_closed(socket):
                raise RuntimeError("Соединение с браузером закрыто.")

    async def _with_timeout(self, awaitable: Awaitable[Any], action: str) -> Any:
        try:
            return await asyncio.wait_for(awaitable, self._timeout)
        except TimeoutError as exc:
            raise TimeoutError(f"VirtualCursor: таймаут операции {action}.") from exc
        except Exception as exc:
            if is_browser_connection_error(exc):
                raise RuntimeError(
                    "Соединение с браузером закрыто во время работы VirtualCursor."
                ) from exc
            raise

    async def _run(self, action: CursorAction) -> None:
        self._ensure_active()
        raw = await self._with_timeout(self._page.evaluate(self._script(action)), action)
        if _status(raw) == "conflict":
            raise RuntimeError("На странице уже активен другой VirtualCursor.")

    async def _send_nodriver(self, command: Any) -> Any:
        return await self._with_timeout(self._page.send(command), "CDP")

    async def _rollback_preload(self) -> None:
        if self._backend == "playwright":
            try:
                await self._with_timeout(
                    self._page.add_init_script(self._script("remove")), "remove preload"
                )
            except Exception as exc:
                logger.debug("Не удалось откатить Playwright preload виртуального курсора: %s", exc)
        else:
            await self._disable_nodriver_preload()

    async def _install_nodriver_preload(self, script: str) -> None:
        _ensure_nodriver()
        from nodriver.cdp import page

        await self._send_nodriver(page.enable())
        command = page.add_script_to_evaluate_on_new_document(source=script)
        self._script_id = await self._send_nodriver(command)
        self._script_session_id = getattr(self._page, "session_id", None)

    async def _remove_nodriver_preload(self) -> bool:
        script_id = self._script_id
        session_id = self._script_session_id
        self._script_id = None
        self._script_session_id = None
        if script_id is None:
            return True
        if session_id is not None and getattr(self._page, "session_id", None) != session_id:
            logger.debug(
                "CDP-сессия nodriver изменилась, идентификатор preload больше не действителен."
            )
            return False
        try:
            from nodriver.cdp import page

            await self._send_nodriver(
                page.remove_script_to_evaluate_on_new_document(identifier=script_id)
            )
            return True
        except Exception as exc:
            logger.debug("Не удалось удалить nodriver preload виртуального курсора: %s", exc)
            return False

    async def _disable_nodriver_preload(self) -> None:
        if await self._remove_nodriver_preload():
            return
        try:
            from nodriver.cdp import page

            await self._send_nodriver(page.enable())
            await self._send_nodriver(
                page.add_script_to_evaluate_on_new_document(source=self._script("remove"))
            )
            self._script_id = None
        except Exception as exc:
            logger.debug("Не удалось отключить nodriver preload виртуального курсора: %s", exc)


__all__ = ["VirtualCursor"]
