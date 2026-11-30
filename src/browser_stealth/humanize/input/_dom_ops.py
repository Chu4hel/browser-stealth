"""DOM-операции вставки, очистки, проверки и самовосстановления controlled inputs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine
from typing import Any

from browser_stealth.logging import get_logger as setup_logger

from ._dom_scripts import JS_DOM_CLEAR_SCRIPT, JS_DOM_HEAL_SCRIPT, JS_DOM_PASTE_SCRIPT

logger = setup_logger(__name__)


async def _run_bool_with_timeout(
    coroutine: Coroutine[Any, Any, bool],
    timeout: float | None,
    timeout_log: str,
    selector: str,
) -> bool:
    """Выполняет булеву корутину с опциональным таймаутом.

    Args:
        coroutine: Выполняемая корутина.
        timeout: Таймаут в секундах или ``None`` без ограничения.
        timeout_log: Сообщение для отладочного лога при истечении таймаута.
        selector: Селектор элемента для контекста лога.

    Returns:
        Результат корутины либо ``False`` при истечении таймаута.
    """
    if timeout is None:
        return await coroutine
    try:
        return await asyncio.wait_for(coroutine, timeout=timeout)
    except TimeoutError:
        logger.debug(timeout_log, selector)
        return False


async def _dom_safe_paste(page: Any, selector: str, text: str) -> bool:
    """Безопасно вставляет текст через DOM Prototype Setter с диспатчем input/change.

    Args:
        page: Объект страницы Playwright или вкладки nodriver.
        selector: CSS-селектор целевого элемента.
        text: Вставляемый текст.

    Returns:
        True, если вставка через JS выполнена успешно, иначе False.
    """
    if hasattr(page, "evaluate") and callable(page.evaluate):
        try:
            res = await page.evaluate(
                f"({JS_DOM_PASTE_SCRIPT})({json.dumps(selector)}, {json.dumps(text)})"
            )
            return bool(res)
        except Exception:
            return False
    return False


async def safe_dom_insert_text(
    page: Any,
    selector: str,
    text: str,
    *,
    timeout: float | None = None,
) -> bool:
    """Вставляет текст в controlled input React/Vue/Angular через нативный setter.

    Виртуальный DOM React и Vue перехватывает присваивание ``element.value`` и
    может сбросить его при следующей валидации. Функция использует дескриптор
    ``value`` из прототипа элемента, затем отправляет ``beforeinput``,
    ``input`` и ``change``, поэтому фреймворк видит обычное пользовательское
    изменение. Дополнительный HTTP-запрос и клики не выполняются.

    Args:
        page: Объект страницы Playwright или вкладки nodriver с ``evaluate``.
        selector: CSS-селектор поля ввода или contenteditable-элемента.
        text: Вставляемый текст.
        timeout: Максимальное время выполнения JavaScript в секундах.

    Returns:
        True, если текст удалось вставить, иначе False.

    Example:
        >>> from browser_stealth import async_safe_insert_text
        >>> await async_safe_insert_text(tab, "textarea[name='answer']", "Ответ")
    """
    if not isinstance(selector, str) or not selector.strip():
        return False
    if not isinstance(text, str):
        text = str(text)

    return await _run_bool_with_timeout(
        _dom_safe_paste(page, selector, text),
        timeout,
        "Таймаут безопасной DOM-вставки текста в %s",
        selector,
    )


async_safe_insert_text = safe_dom_insert_text
"""Алиас :func:`safe_dom_insert_text` для явного асинхронного вызова."""


async def _dom_safe_clear(page: Any, selector: str) -> bool:
    """Очищает поле через DOM Prototype Setter с диспатчем beforeinput/input/change.

    Args:
        page: Объект страницы Playwright или вкладки nodriver.
        selector: CSS-селектор целевого элемента.

    Returns:
        True, если очистка выполнена успешно, иначе False.
    """
    if hasattr(page, "evaluate") and callable(page.evaluate):
        try:
            res = await page.evaluate(f"({JS_DOM_CLEAR_SCRIPT})({json.dumps(selector)})")
            return bool(res)
        except Exception:
            return False
    return False


async def safe_dom_clear_text(
    page: Any,
    selector: str,
    *,
    timeout: float | None = None,
) -> bool:
    """Очищает controlled input React/Vue/Angular через нативный value setter.

    Сначала отправляет ``beforeinput`` (``deleteContentBackward``), затем
    вызывает дескриптор ``value`` из прототипа элемента с пустой строкой и
    диспатчит ``input`` и ``change``. Для ``contenteditable`` очищает
    ``textContent``.

    Args:
        page: Объект страницы Playwright или вкладки nodriver с ``evaluate``.
        selector: CSS-селектор поля ввода или contenteditable-элемента.
        timeout: Максимальное время выполнения JavaScript в секундах.

    Returns:
        True, если очистка выполнена успешно, иначе False.
    """
    if not isinstance(selector, str) or not selector.strip():
        return False

    return await _run_bool_with_timeout(
        _dom_safe_clear(page, selector),
        timeout,
        "Таймаут безопасной DOM-очистки поля %s",
        selector,
    )


async_safe_clear_text = safe_dom_clear_text
"""Алиас :func:`safe_dom_clear_text` для явного асинхронного вызова."""


async def _dom_verify_value(page: Any, selector: str, expected_text: str) -> bool:
    """Проверяет, что итоговое значение поля ввода совпадает с ожидаемым текстом.

    Args:
        page: Объект страницы Playwright или вкладки nodriver.
        selector: CSS-селектор целевого элемента.
        expected_text: Ожидаемое значение.

    Returns:
        True, если значение элемента совпадает с ``expected_text``.
    """
    if not (hasattr(page, "evaluate") and callable(page.evaluate)):
        return False
    try:
        res = await page.evaluate(
            f"((sel, exp) => {{ var el = document.querySelector(sel); "
            f"if (!el) return false; "
            f"var cur = el.value !== undefined ? el.value : (el.textContent || ''); "
            f"return cur === exp; }})({json.dumps(selector)}, {json.dumps(expected_text)})"
        )
        return bool(res)
    except Exception:
        return False


async def _dom_safe_heal(page: Any, selector: str, expected_text: str) -> None:
    """Выполняет сверку и самовосстановление значения поля ввода через DOM.

    Args:
        page: Объект страницы Playwright или вкладки nodriver.
        selector: CSS-селектор целевого элемента.
        expected_text: Ожидаемый итоговый текст.
    """
    if hasattr(page, "evaluate") and callable(page.evaluate):
        try:
            await page.evaluate(
                f"({JS_DOM_HEAL_SCRIPT})({json.dumps(selector)}, {json.dumps(expected_text)})"
            )
        except Exception:
            pass


__all__ = [
    "_dom_safe_clear",
    "_dom_safe_heal",
    "_dom_safe_paste",
    "_dom_verify_value",
    "async_safe_clear_text",
    "async_safe_insert_text",
    "safe_dom_clear_text",
    "safe_dom_insert_text",
]
