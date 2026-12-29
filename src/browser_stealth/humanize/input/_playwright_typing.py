"""Движок посимвольного ввода и вставки текста для Playwright."""

from __future__ import annotations

import asyncio
import random
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from .._deps import _ensure_playwright
from ._dom_ops import _dom_safe_heal, _dom_safe_paste
from ._dom_scripts import JS_DOM_HEAL_ELEMENT_SCRIPT, JS_DOM_PASTE_ELEMENT_SCRIPT

if TYPE_CHECKING:
    from ..math_utils import JitterDelayGenerator, KeyboardTypoGenerator


async def _sleep_range(bounds: tuple[float, float] | None) -> None:
    """Выдерживает случайную паузу в заданном диапазоне секунд."""
    if bounds and bounds[1] > 0:
        await asyncio.sleep(random.uniform(*bounds))


async def _playwright_paste(
    page: Any,
    text: str,
    *,
    paste_mode: str,
    paste_delay_before: tuple[float, float],
    paste_delay_after: tuple[float, float],
    dom_paste_fn: Callable[[], Awaitable[bool]],
) -> None:
    """Выполняет вставку длинного текста в Playwright выбранным способом."""
    await _sleep_range(paste_delay_before)
    if paste_mode == "cdp_paste":
        try:
            from browser_stealth.antidetect.clipboard import set_isolated_clipboard_text

            await set_isolated_clipboard_text(page, text)
            mod = "Meta" if sys.platform == "darwin" else "Control"
            await page.keyboard.press(f"{mod}+KeyV")
        except Exception:
            await page.keyboard.insert_text(text)
    elif paste_mode == "dom":
        if not await dom_paste_fn():
            await page.keyboard.insert_text(text)
    else:
        await page.keyboard.insert_text(text)
    await _sleep_range(paste_delay_after)


async def _playwright_type_sequence(
    page: Any,
    text: str,
    *,
    error_rate: float,
    speed_wpm: float,
    layout_error_rate: float,
    delayed_fix_rate: float,
    delay_gen: JitterDelayGenerator,
    typo_gen: KeyboardTypoGenerator,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
) -> None:
    """Набирает последовательность символов и опечаток через ``page.keyboard``."""
    char_delay = 60.0 / (speed_wpm * 5)
    sequence = typo_gen.generate_sequence(
        text,
        error_rate=error_rate,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
    )
    for action in sequence:
        if action.action == "type":
            if len(action.char) == 1 and action.char.isascii() and action.char.isprintable():
                await page.keyboard.down(action.char)
                try:
                    await _sleep_range(key_hold_time)
                finally:
                    await page.keyboard.up(action.char)
            else:
                # Playwright keyboard.down отклоняет символы вне таблицы клавиш
                # (кириллица, эмодзи и т.п.) с ошибкой Unknown key.
                await page.keyboard.insert_text(action.char)
        elif action.action == "backspace":
            await page.keyboard.press("Backspace")
        elif action.action == "key":
            await page.keyboard.press(action.char)
        delay = delay_gen.generate(char_delay)
        if delay > 0:
            await asyncio.sleep(delay)


async def _async_type_playwright(
    page: Any,
    selector: str,
    text: str,
    *,
    error_rate: float,
    speed_wpm: float,
    layout_error_rate: float,
    delayed_fix_rate: float,
    paste_threshold: int | None,
    paste_delay_before: tuple[float, float],
    paste_delay_after: tuple[float, float],
    delay_gen: JitterDelayGenerator,
    typo_gen: KeyboardTypoGenerator,
    paste_mode: str = "cdp_insert",
    react_fallback: bool = True,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
) -> None:
    """Выполняет посимвольный ввод или paste для Playwright по селектору."""
    _ensure_playwright()
    await page.focus(selector)

    if paste_threshold is not None and len(text) >= paste_threshold:
        await _playwright_paste(
            page,
            text,
            paste_mode=paste_mode,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
            dom_paste_fn=lambda: _dom_safe_paste(page, selector, text),
        )
        return

    await _playwright_type_sequence(
        page,
        text,
        error_rate=error_rate,
        speed_wpm=speed_wpm,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
        delay_gen=delay_gen,
        typo_gen=typo_gen,
        key_hold_time=key_hold_time,
    )
    if react_fallback:
        await _dom_safe_heal(page, selector, text)


async def _async_type_playwright_handle(
    page: Any,
    handle: Any,
    text: str,
    *,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
    react_fallback: bool = True,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
) -> None:
    """Выполняет ввод текста в уже разрешённый ElementHandle Playwright."""
    from ..math_utils import JitterDelayGenerator, KeyboardTypoGenerator

    _ensure_playwright()
    await handle.focus()

    if paste_threshold is not None and len(text) >= paste_threshold:
        await _playwright_paste(
            page,
            text,
            paste_mode=paste_mode,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
            dom_paste_fn=lambda: handle.evaluate(JS_DOM_PASTE_ELEMENT_SCRIPT, text),
        )
        return

    await _playwright_type_sequence(
        page,
        text,
        error_rate=error_rate,
        speed_wpm=speed_wpm,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
        delay_gen=JitterDelayGenerator(strategy="lognormal", jitter=0.25),
        typo_gen=KeyboardTypoGenerator(),
        key_hold_time=key_hold_time,
    )
    if react_fallback:
        await handle.evaluate(JS_DOM_HEAL_ELEMENT_SCRIPT, text)


__all__ = ["_async_type_playwright", "_async_type_playwright_handle"]
