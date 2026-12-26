"""Песочница и изолированный виртуальный буфер обмена для браузерных сессий."""

from __future__ import annotations

import inspect
import json
import secrets
import weakref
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

_CLIPBOARD_TOKENS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
_CLIPBOARD_FALLBACK_TOKENS: dict[int, str] = {}
_CLIPBOARD_CONTEXT_TOKENS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
_CLIPBOARD_CONTEXT_FALLBACK_TOKENS: dict[int, str] = {}
_CLIPBOARD_PENDING_TOKENS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
_CLIPBOARD_PENDING_FALLBACK_TOKENS: dict[int, str] = {}
_CLIPBOARD_REGISTERED_TOKENS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
_CLIPBOARD_REGISTERED_FALLBACK_TOKENS: dict[int, str] = {}


def _remember_single_clipboard_token(target: Any, token: str) -> None:
    """Сохраняет разрешённый токен для одного объекта."""
    try:
        _CLIPBOARD_TOKENS[target] = token
    except TypeError:
        _CLIPBOARD_FALLBACK_TOKENS[id(target)] = token


def _get_single_clipboard_token(target: Any) -> str | None:
    """Возвращает разрешённый токен одного объекта."""
    try:
        token = _CLIPBOARD_TOKENS.get(target)
    except TypeError:
        token = None
    if token is None:
        token = _CLIPBOARD_FALLBACK_TOKENS.get(id(target))
    return token


def _remember_context_token(context: Any, token: str) -> None:
    """Запоминает общий для регистраций контекста токен без выдачи разрешения."""
    try:
        _CLIPBOARD_CONTEXT_TOKENS[context] = token
    except TypeError:
        _CLIPBOARD_CONTEXT_FALLBACK_TOKENS[id(context)] = token


def _get_context_token(context: Any) -> str | None:
    """Возвращает общий для регистраций контекста токен."""
    try:
        token = _CLIPBOARD_CONTEXT_TOKENS.get(context)
    except TypeError:
        token = None
    if token is None:
        token = _CLIPBOARD_CONTEXT_FALLBACK_TOKENS.get(id(context))
    return token


def _remember_pending_token(target: Any, token: str) -> None:
    """Запоминает ожидающий токен цели или контекста до завершения установки хука."""
    try:
        _CLIPBOARD_PENDING_TOKENS[target] = token
    except TypeError:
        _CLIPBOARD_PENDING_FALLBACK_TOKENS[id(target)] = token


def _remember_registered_token(target: Any, token: str) -> None:
    """Запоминает токен init-скрипта, зарегистрированного для будущих документов."""
    try:
        _CLIPBOARD_REGISTERED_TOKENS[target] = token
    except TypeError:
        _CLIPBOARD_REGISTERED_FALLBACK_TOKENS[id(target)] = token


def _get_registered_token(target: Any) -> str | None:
    """Возвращает токен зарегистрированного для цели init-скрипта."""
    try:
        token = _CLIPBOARD_REGISTERED_TOKENS.get(target)
    except TypeError:
        token = None
    if token is None:
        token = _CLIPBOARD_REGISTERED_FALLBACK_TOKENS.get(id(target))
    return token


def _get_pending_token(target: Any) -> str | None:
    """Возвращает ожидающий токен цели или контекста."""
    try:
        token = _CLIPBOARD_PENDING_TOKENS.get(target)
    except TypeError:
        token = None
    if token is None:
        token = _CLIPBOARD_PENDING_FALLBACK_TOKENS.get(id(target))
    return token


def _clear_pending_token(target: Any, token: str) -> None:
    """Очищает ожидающий токен, только если он принадлежит этому вызову."""
    try:
        if _CLIPBOARD_PENDING_TOKENS.get(target) == token:
            _CLIPBOARD_PENDING_TOKENS.pop(target, None)
            return
    except TypeError:
        pass
    if _CLIPBOARD_PENDING_FALLBACK_TOKENS.get(id(target)) == token:
        _CLIPBOARD_PENDING_FALLBACK_TOKENS.pop(id(target), None)


def _clipboard_context_of(target: Any) -> Any:
    """Возвращает общий BrowserContext страницы, если он доступен."""
    if target is None:
        return None
    try:
        context = getattr(target, "context", None)
    except Exception:
        return None
    if context is None or context is target:
        return None
    return context


def _clipboard_reservation_key(target: Any) -> Any:
    """Возвращает ключ ожидающего токена: контекст, если он есть, иначе цель."""
    context = _clipboard_context_of(target)
    return context if context is not None else target


def _remember_clipboard_token(target: Any, token: str) -> None:
    """Выдаёт разрешение цели и запоминает общий токен её контекста для регистраций."""
    _clear_pending_token(_clipboard_reservation_key(target), token)
    _remember_single_clipboard_token(target, token)
    context = _clipboard_context_of(target)
    if context is not None:
        _remember_context_token(context, token)


def _reserve_context_token(target: Any, token: str) -> None:
    """Закрепляет ожидающий токен контекста или цели до первого await."""
    _remember_pending_token(_clipboard_reservation_key(target), token)


def _clipboard_token_for_install(target: Any) -> str | None:
    """Возвращает токен для регистрации хука без выдачи разрешения другим страницам."""
    context = _clipboard_context_of(target)
    candidates: list[Any] = []
    if context is not None:
        candidates.append(context)
    candidates.append(target)
    for candidate in candidates:
        token = _get_single_clipboard_token(candidate)
        if token is not None:
            return token
        token = _get_context_token(candidate)
        if token is not None:
            return token
        token = _get_pending_token(candidate)
        if token is not None:
            return token
        token = _get_registered_token(candidate)
        if token is not None:
            return token
    return None


def _get_clipboard_token(target: Any) -> str | None:
    """Возвращает разрешённый токен записи для цели или её контекста."""
    token = _get_single_clipboard_token(target)
    if token is not None:
        return token
    context = _clipboard_context_of(target)
    if context is not None:
        token = _get_single_clipboard_token(context)
    return token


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
    token = _clipboard_token_for_install(page_or_tab)
    if token is None:
        token = secrets.token_hex(16)
    # Закрепляем общий токен контекста до первого await, чтобы параллельная
    # установка на другой странице того же BrowserContext выбрала тот же токен.
    # Разрешение самой цели выдаётся только после успешной установки хука.
    _reserve_context_token(page_or_tab, token)
    hook_js = INSTALL_CLIPBOARD_HOOK_JS.replace("__BS_SYSTEM_COPY_GRANT__", token)

    # 1. nodriver (CDP tab with send)
    if hasattr(page_or_tab, "send") and callable(page_or_tab.send):
        try:
            from nodriver.cdp import page as cdp_page

            res_send = page_or_tab.send(
                cdp_page.add_script_to_evaluate_on_new_document(source=hook_js)
            )
            if inspect.isawaitable(res_send):
                await res_send
            _remember_registered_token(page_or_tab, token)
            installed = True
            if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
                res_eval = page_or_tab.evaluate(hook_js)
                if inspect.isawaitable(res_eval):
                    res_eval = await res_eval
                if res_eval is False:
                    installed = False
            if installed:
                _remember_clipboard_token(page_or_tab, token)
                return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в nodriver: %s", exc)

    # 2. Playwright (Page / BrowserContext)
    if hasattr(page_or_tab, "add_init_script") and callable(page_or_tab.add_init_script):
        try:
            res_init = page_or_tab.add_init_script(hook_js)
            if inspect.isawaitable(res_init):
                await res_init
            _remember_registered_token(page_or_tab, token)
            installed = True
            if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
                res_eval = page_or_tab.evaluate(hook_js)
                if inspect.isawaitable(res_eval):
                    res_eval = await res_eval
                if res_eval is False:
                    installed = False
            if installed:
                _remember_clipboard_token(page_or_tab, token)
                return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в Playwright: %s", exc)

    # 3. Selenium
    if hasattr(page_or_tab, "execute_cdp_cmd") and callable(page_or_tab.execute_cdp_cmd):
        try:
            page_or_tab.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": hook_js},
            )
            _remember_registered_token(page_or_tab, token)
            installed = True
            if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
                hook_body = hook_js.strip().rstrip(";")
                res_script = page_or_tab.execute_script(f"return {hook_body};")
                if res_script is not True:
                    installed = False
            if installed:
                _remember_clipboard_token(page_or_tab, token)
                return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в Selenium CDP: %s", exc)

    # Fallback evaluate/execute_script
    if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
        try:
            res_eval = page_or_tab.evaluate(hook_js)
            if inspect.isawaitable(res_eval):
                res_eval = await res_eval
            if res_eval is not False:
                _remember_clipboard_token(page_or_tab, token)
                success = True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена через evaluate: %s", exc)

    if not success and _get_registered_token(page_or_tab) != token:
        _clear_pending_token(_clipboard_reservation_key(page_or_tab), token)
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
            script_body = GET_COPIED_CLIPBOARD_JS.strip().rstrip(";")
            res = page_or_tab.execute_script(f"return {script_body};")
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
            res = page_or_tab.execute_script(f"return {script};")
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
        True, если копирование выполнено, иначе False, в том числе если изоляция буфера
        обмена для цели не установлена.
    """
    if page_or_tab is None:
        return False

    token = _get_clipboard_token(page_or_tab)
    if token is None:
        logger.debug("Запись в системный буфер отклонена: изоляция буфера обмена не установлена")
        return False
    token_js = json.dumps(token)
    script = f"({COPY_TO_SYSTEM_CLIPBOARD_JS})({token_js}, {json.dumps(text, ensure_ascii=False)})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            if hasattr(page_or_tab, "send") and callable(page_or_tab.send):
                # nodriver Tab.evaluate по умолчанию не ожидает Promise.
                res = page_or_tab.evaluate(script, await_promise=True)
            else:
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
            res = page_or_tab.execute_script(f"return {script};")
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
    token = _get_clipboard_token(page_or_tab)
    token_js = json.dumps(token) if token else "null"
    script = f"({ENABLE_SYSTEM_COPY_MENU_JS})({token_js}, {options})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            return bool(page_or_tab.execute_script(f"return {script};"))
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
