"""Песочница и изолированный виртуальный буфер обмена для браузерных сессий."""

from __future__ import annotations

import inspect
import json
from typing import Any

from browser_stealth.antidetect._clipboard_scripts import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    ENABLE_SYSTEM_COPY_MENU_JS,
    GET_COPIED_CLIPBOARD_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
    SET_COPIED_CLIPBOARD_JS,
)
from browser_stealth.logging import get_logger

logger = get_logger(__name__)


async def apply_clipboard_isolation(page_or_tab: Any) -> bool:
    """Применяет изолированный буфер обмена к странице/вкладке (Playwright, nodriver, Selenium).

    Предотвращает запись в системный буфер ОС и считывание системного буфера веб-страницами.

    Args:
        page_or_tab: Объект страницы Playwright (Page), вкладки nodriver (Tab) или Selenium WebDriver.

    Returns:
        True, если изоляция успешно установлена, иначе False.
    """
    if page_or_tab is None:
        return False

    success = False

    # 1. nodriver (CDP tab with send)
    if hasattr(page_or_tab, "send") and callable(page_or_tab.send):
        try:
            from nodriver.cdp import page as cdp_page

            res_send = page_or_tab.send(
                cdp_page.add_script_to_evaluate_on_new_document(source=INSTALL_CLIPBOARD_HOOK_JS)
            )
            if inspect.isawaitable(res_send):
                await res_send
            if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
                res_eval = page_or_tab.evaluate(INSTALL_CLIPBOARD_HOOK_JS)
                if inspect.isawaitable(res_eval):
                    await res_eval
            return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в nodriver: %s", exc)

    # 2. Playwright (Page / BrowserContext)
    if hasattr(page_or_tab, "add_init_script") and callable(page_or_tab.add_init_script):
        try:
            res_init = page_or_tab.add_init_script(INSTALL_CLIPBOARD_HOOK_JS)
            if inspect.isawaitable(res_init):
                await res_init
            if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
                res_eval = page_or_tab.evaluate(INSTALL_CLIPBOARD_HOOK_JS)
                if inspect.isawaitable(res_eval):
                    await res_eval
            return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в Playwright: %s", exc)

    # 3. Selenium
    if hasattr(page_or_tab, "execute_cdp_cmd") and callable(page_or_tab.execute_cdp_cmd):
        try:
            page_or_tab.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": INSTALL_CLIPBOARD_HOOK_JS},
            )
            if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
                page_or_tab.execute_script(INSTALL_CLIPBOARD_HOOK_JS)
            return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в Selenium CDP: %s", exc)

    # Fallback evaluate/execute_script
    if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
        try:
            res_eval = page_or_tab.evaluate(INSTALL_CLIPBOARD_HOOK_JS)
            if inspect.isawaitable(res_eval):
                await res_eval
            success = True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена через evaluate: %s", exc)

    return success


async def get_isolated_clipboard_text(page_or_tab: Any) -> str | None:
    """Извлекает скопированный в песочнице текст без обращения к системному буферу ОС.

    Args:
        page_or_tab: Объект страницы или вкладки.

    Returns:
        Текст последнего скопированного фрагмента или None.
    """
    if page_or_tab is None:
        return None

    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(GET_COPIED_CLIPBOARD_JS)
            if inspect.isawaitable(res):
                res = await res
            return str(res) if res is not None else None
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            res = page_or_tab.execute_script(GET_COPIED_CLIPBOARD_JS)
            return str(res) if res is not None else None
    except Exception as exc:
        logger.debug("Не удалось получить текст из изолированного буфера: %s", exc)

    return None


async def set_isolated_clipboard_text(page_or_tab: Any, text: str) -> bool:
    """Устанавливает текст в изолированный виртуальный буфер обмена страницы/вкладки.

    Args:
        page_or_tab: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.
        text: Текст для сохранения в изолированном буфере.

    Returns:
        True, если текст успешно установлен, иначе False.
    """
    if page_or_tab is None:
        return False

    script = f"({SET_COPIED_CLIPBOARD_JS})({json.dumps(text)})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            res = page_or_tab.execute_script(script)
            return bool(res)
    except Exception as exc:
        logger.debug("Не удалось установить текст в изолированный буфер: %s", exc)

    return False


async def copy_to_system_clipboard(page_or_tab: Any, text: str) -> bool:
    """Явно копирует текст в системный буфер обмена ОС в обход изоляции.

    Args:
        page_or_tab: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.
        text: Текст для копирования в системный буфер.

    Returns:
        True, если копирование выполнено, иначе False.
    """
    if page_or_tab is None:
        return False

    script = f"({COPY_TO_SYSTEM_CLIPBOARD_JS})({json.dumps(text, ensure_ascii=False)})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_async_script") and callable(
            page_or_tab.execute_async_script
        ):
            wrapper = (
                "const cb = arguments[arguments.length - 1];"
                f"Promise.resolve({script}).then((v) => cb(!!v), () => cb(false));"
            )
            return bool(page_or_tab.execute_async_script(wrapper))
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            res = page_or_tab.execute_script(script)
            return bool(res)
    except Exception as exc:
        logger.debug("Не удалось скопировать текст в системный буфер: %s", exc)

    return False


async def enable_system_copy_menu(
    page_or_tab: Any,
    *,
    label: str = "Копировать в системный буфер",
    isolated_label: str = "Копировать в изолированный буфер",
) -> bool:
    """Включает собственное контекстное меню копирования при выделенном тексте.

    Меню открывается по ПКМ только при наличии выделения и заменяет нативное
    меню на этой странице; без выделения нативное меню ПКМ остаётся прежним.
    Требует предварительно установленной изоляции буфера обмена.

    Args:
        page_or_tab: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.
        label: Текст пункта для копирования в системный буфер.
        isolated_label: Текст пункта для копирования в изолированный буфер.

    Returns:
        True, если меню включено, иначе False.
    """
    if page_or_tab is None:
        return False

    options = json.dumps({"label": label, "isolatedLabel": isolated_label}, ensure_ascii=False)
    script = f"({ENABLE_SYSTEM_COPY_MENU_JS})({options})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            return bool(page_or_tab.execute_script(script))
    except Exception as exc:
        logger.debug("Не удалось включить меню копирования буфера обмена: %s", exc)

    return False


__all__ = [
    "COPY_TO_SYSTEM_CLIPBOARD_JS",
    "ENABLE_SYSTEM_COPY_MENU_JS",
    "GET_COPIED_CLIPBOARD_JS",
    "INSTALL_CLIPBOARD_HOOK_JS",
    "SET_COPIED_CLIPBOARD_JS",
    "apply_clipboard_isolation",
    "copy_to_system_clipboard",
    "enable_system_copy_menu",
    "get_isolated_clipboard_text",
    "set_isolated_clipboard_text",
]
