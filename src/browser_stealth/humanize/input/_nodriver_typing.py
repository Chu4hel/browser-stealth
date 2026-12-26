"""Движок посимвольного ввода и CDP-вставки для nodriver."""

from __future__ import annotations

import asyncio
import random
from typing import TYPE_CHECKING, Any

from browser_stealth.logging import get_logger as setup_logger

from .._deps import _ensure_nodriver
from ._dom_ops import _dom_safe_heal, _dom_safe_paste

if TYPE_CHECKING:
    from ..math_utils import JitterDelayGenerator, KeyboardTypoGenerator

logger = setup_logger(__name__)

_VK_MAP: dict[str, int] = {
    "ArrowLeft": 37,
    "ArrowUp": 38,
    "ArrowRight": 39,
    "ArrowDown": 40,
    "Backspace": 8,
    "Enter": 13,
}


async def _sleep_range(bounds: tuple[float, float] | None) -> None:
    """Выдерживает случайную паузу в заданном диапазоне секунд."""
    if bounds and bounds[1] > 0:
        await asyncio.sleep(random.uniform(*bounds))


async def _async_find_input_element(page: Any, selector: str) -> Any:
    """Находит элемент ввода в nodriver по CSS-селектору или видимому тексту.

    В ``nodriver`` метод ``Tab.find()`` ищет элементы по видимому тексту, а не
    по CSS-селектору, поэтому основным способом поиска является
    ``Tab.select()``. Поиск по тексту остаётся безопасным фоллбеком для
    случаев, когда передан не CSS-селектор.

    Args:
        page: Вкладка nodriver (Tab).
        selector: CSS-селектор целевого элемента.

    Returns:
        Нативный элемент страницы.

    Raises:
        RuntimeError: Если элемент не найден ни по селектору, ни по тексту.
    """
    element: Any | None = None

    select = getattr(page, "select", None)
    if callable(select):
        try:
            element = await select(selector)
        except Exception as exc:
            logger.debug("Поиск элемента по CSS-селектору '%s' не удался: %s", selector, exc)

    if element is None:
        find = getattr(page, "find", None)
        if callable(find):
            try:
                element = await find(selector)
            except Exception as exc:
                logger.debug("Поиск элемента по тексту '%s' не удался: %s", selector, exc)

    if element is None:
        raise RuntimeError(f"Не удалось найти элемент ввода по селектору или тексту: {selector!r}")
    return element


async def _dispatch_cdp_key(
    page: Any,
    cdp_input: Any,
    *,
    key: str,
    code: str,
    vk_code: int,
    modifiers: int | None = None,
    commands: list[str] | None = None,
    hold_time: tuple[float, float] | None = None,
) -> None:
    """Отправляет пару CDP-событий ``rawKeyDown`` и ``keyUp`` для специальной клавиши."""
    down_kwargs: dict[str, Any] = {
        "type_": "rawKeyDown",
        "key": key,
        "code": code,
        "windows_virtual_key_code": vk_code,
        "native_virtual_key_code": vk_code,
    }
    up_kwargs: dict[str, Any] = {
        "type_": "keyUp",
        "key": key,
        "code": code,
        "windows_virtual_key_code": vk_code,
        "native_virtual_key_code": vk_code,
    }
    if modifiers is not None:
        down_kwargs["modifiers"] = modifiers
        up_kwargs["modifiers"] = modifiers
    if commands is not None:
        down_kwargs["commands"] = commands

    await page.send(cdp_input.dispatch_key_event(**down_kwargs))
    try:
        await _sleep_range(hold_time)
    finally:
        await page.send(cdp_input.dispatch_key_event(**up_kwargs))


async def _cdp_native_paste(
    page: Any,
    selector: str,
    text: str,
    *,
    is_mac: bool = False,
) -> bool:
    """Выполняет нативную CDP-вставку через изолированный буфер обмена и Ctrl+V/Cmd+V.

    Args:
        page: Вкладка nodriver (Tab).
        selector: CSS-селектор целевого элемента.
        text: Текст для вставки.
        is_mac: Если True, использует Command (modifiers=8), иначе Control (modifiers=2).

    Returns:
        True, если нативная вставка выполнена успешно, иначе False.
    """
    _ensure_nodriver()
    from nodriver.cdp import input_ as cdp_input

    try:
        from browser_stealth.antidetect.clipboard import set_isolated_clipboard_text

        await set_isolated_clipboard_text(page, text)
        element = await _async_find_input_element(page, selector)
        await element.focus()

        modifiers = 8 if is_mac else 2
        mod_key = "Meta" if is_mac else "Control"
        mod_code = "MetaLeft" if is_mac else "ControlLeft"
        vk_code = 91 if is_mac else 17

        await page.send(
            cdp_input.dispatch_key_event(
                type_="rawKeyDown",
                key=mod_key,
                code=mod_code,
                windows_virtual_key_code=vk_code,
                native_virtual_key_code=vk_code,
                modifiers=modifiers,
            )
        )
        await _dispatch_cdp_key(
            page,
            cdp_input,
            key="v",
            code="KeyV",
            vk_code=86,
            modifiers=modifiers,
            commands=["paste"],
        )
        await page.send(
            cdp_input.dispatch_key_event(
                type_="keyUp",
                key=mod_key,
                code=mod_code,
                windows_virtual_key_code=vk_code,
                native_virtual_key_code=vk_code,
            )
        )
        return True
    except Exception as exc:
        logger.debug("Сбой нативной вставки через CDP paste shortcut: %s", exc)
        return False


async def _async_type_nodriver(
    page: Any,
    selector: str,
    text: str,
    *,
    error_rate: float,
    speed_wpm: float,
    key_hold_time: tuple[float, float],
    layout_error_rate: float,
    delayed_fix_rate: float,
    paste_threshold: int | None,
    paste_delay_before: tuple[float, float],
    paste_delay_after: tuple[float, float],
    delay_gen: JitterDelayGenerator,
    typo_gen: KeyboardTypoGenerator,
    paste_mode: str = "cdp_insert",
    react_fallback: bool = True,
) -> None:
    """Выполняет посимвольный ввод или paste для nodriver."""
    _ensure_nodriver()
    from nodriver.cdp import input_ as cdp_input

    element = await _async_find_input_element(page, selector)
    await element.focus()

    if paste_threshold is not None and len(text) >= paste_threshold:
        await _sleep_range(paste_delay_before)
        if paste_mode == "cdp_paste":
            if not await _cdp_native_paste(page, selector, text):
                await page.send(cdp_input.insert_text(text=text))
        elif paste_mode == "dom":
            if not await _dom_safe_paste(page, selector, text):
                await page.send(cdp_input.insert_text(text=text))
        else:
            try:
                await page.send(cdp_input.insert_text(text=text))
            except Exception:
                await _dom_safe_paste(page, selector, text)
        await _sleep_range(paste_delay_after)
        return

    char_delay = 60.0 / (speed_wpm * 5)
    sequence = typo_gen.generate_sequence(
        text,
        error_rate=error_rate,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
    )

    for action in sequence:
        if action.action == "type":
            c = action.char
            await page.send(
                cdp_input.dispatch_key_event(type_="keyDown", text=c, unmodified_text=c, key=c)
            )
            await _sleep_range(key_hold_time)
            await page.send(
                cdp_input.dispatch_key_event(type_="keyUp", text=c, unmodified_text=c, key=c)
            )
        elif action.action == "backspace":
            await _dispatch_cdp_key(
                page,
                cdp_input,
                key="Backspace",
                code="Backspace",
                vk_code=8,
                commands=["deleteContentBackward"],
                hold_time=key_hold_time,
            )
        elif action.action == "key":
            k = action.char
            await _dispatch_cdp_key(
                page,
                cdp_input,
                key=k,
                code=k,
                vk_code=_VK_MAP.get(k, 0),
                commands=["deleteContentBackward"] if k == "Backspace" else None,
                hold_time=key_hold_time,
            )

        delay = delay_gen.generate(char_delay)
        if delay > 0:
            await asyncio.sleep(delay)

    if react_fallback:
        await _dom_safe_heal(page, selector, text)


async def _async_type_nodriver_focused(
    page: Any,
    text: str,
    *,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
) -> None:
    """Выполняет ввод текста в уже сфокусированный элемент nodriver без повторного поиска."""
    from ..math_utils import JitterDelayGenerator, KeyboardTypoGenerator

    _ensure_nodriver()
    from nodriver.cdp import input_ as cdp_input

    if paste_threshold is not None and len(text) >= paste_threshold:
        await _sleep_range(paste_delay_before)
        await page.send(cdp_input.insert_text(text=text))
        await _sleep_range(paste_delay_after)
        return

    delay_gen = JitterDelayGenerator(strategy="lognormal", jitter=0.25)
    typo_gen = KeyboardTypoGenerator()
    char_delay = 60.0 / (speed_wpm * 5)
    sequence = typo_gen.generate_sequence(
        text,
        error_rate=error_rate,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
    )
    for action in sequence:
        if action.action == "type":
            await page.send(cdp_input.insert_text(text=action.char))
        elif action.action == "key":
            k = action.char
            await _dispatch_cdp_key(
                page,
                cdp_input,
                key=k,
                code=k,
                vk_code=_VK_MAP.get(k, 0),
                commands=["deleteContentBackward"] if k == "Backspace" else None,
                hold_time=key_hold_time,
            )
        elif action.action == "backspace":
            await _dispatch_cdp_key(
                page,
                cdp_input,
                key="Backspace",
                code="Backspace",
                vk_code=8,
                commands=["deleteContentBackward"],
            )
        delay = delay_gen.generate(char_delay)
        if delay > 0:
            await asyncio.sleep(delay)


__all__ = [
    "_async_find_input_element",
    "_async_type_nodriver",
    "_async_type_nodriver_focused",
    "_cdp_native_paste",
]
