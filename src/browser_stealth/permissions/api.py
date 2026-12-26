"""Применение политики разрешений к Playwright, nodriver и Selenium.

Разрешения выдаются через CDP (``Browser.setPermission``) до того, как сайт
запросит доступ, поэтому нативная подсказка Chrome («Разрешить, когда я
на сайте», «Разрешить в этот раз», «Запретить») не появляется либо сразу
получает нужный ответ. Работает с Chromium-подобными браузерами.
"""

from __future__ import annotations

import inspect
from typing import Any

from browser_stealth.logging import get_logger

from .models import CDP_NAMES, PREF_KEYS, SETTING_CODES, PermissionPolicy

logger = get_logger(__name__)


def build_permission_commands(policy: PermissionPolicy) -> list[dict[str, Any]]:
    """Формирует параметры команд ``Browser.setPermission`` для политики.

    Args:
        policy: Политика выдачи и запрета разрешений.

    Returns:
        Список параметров CDP-команд в порядке имён разрешений.
    """
    commands: list[dict[str, Any]] = []
    for permission, setting in policy.settings().items():
        command: dict[str, Any] = {
            "permission": {"name": CDP_NAMES[permission]},
            "setting": setting,
        }
        if policy.origin is not None:
            command["origin"] = policy.origin
        commands.append(command)
    return commands


def build_permission_prefs(policy: PermissionPolicy) -> dict[str, Any]:
    """Собирает prefs Chrome для выдачи разрешений на старте браузера.

    Подходит для ``ChromeOptions`` и запуска без CDP-команд: значения
    попадают в ``profile.default_content_setting_values``.

    Args:
        policy: Политика выдачи и запрета разрешений.

    Returns:
        Словарь prefs для ``add_experimental_option("prefs", ...)``;
        пустой словарь, если политика ничего не задаёт.
    """
    values: dict[str, Any] = {}
    for permission, setting in policy.settings().items():
        pref_key = PREF_KEYS[permission]
        code = SETTING_CODES[setting]
        existing = values.get(pref_key)
        if existing is not None and existing != code:
            raise ValueError(
                f"Конфликт настроек для prefs '{pref_key}': "
                f"{existing} и {code} (разрешение {permission.value})"
            )
        values[pref_key] = code
    if not values:
        return {}
    return {"profile.default_content_setting_values": values}


async def async_apply_permissions(target: Any, policy: PermissionPolicy) -> int:
    """Применяет политику разрешений к асинхронному бэкенду.

    Поддерживаются вкладка nodriver (``Tab``), а также ``BrowserContext``,
    ``Page`` и ``Browser`` асинхронного Playwright.

    Args:
        target: Асинхронный объект браузера.
        policy: Политика выдачи и запрета разрешений.

    Returns:
        Количество применённых разрешений.

    Raises:
        TypeError: Если бэкенд синхронный или не поддерживается.
        RuntimeError: Если Playwright не Chromium или нет страниц для CDP.
    """
    commands = build_permission_commands(policy)
    if not commands:
        return 0
    context = _playwright_context(target)
    if context is not None:
        count = await _apply_playwright_async(context, target, commands)
    elif _is_nodriver(target):
        count = await _apply_nodriver(target, policy)
    elif _is_selenium(target):
        raise TypeError(
            "Передан синхронный Selenium; используйте apply_permissions().",
        )
    else:
        raise TypeError(
            "Неподдерживаемый бэкенд: ожидались Playwright, nodriver или Selenium.",
        )
    logger.debug("Применено разрешений: %d", count)
    return count


def apply_permissions(target: Any, policy: PermissionPolicy) -> int:
    """Применяет политику разрешений к синхронному бэкенду.

    Поддерживаются Selenium ``WebDriver`` и ``BrowserContext``/``Page``
    синхронного Playwright.

    Args:
        target: Синхронный объект браузера.
        policy: Политика выдачи и запрета разрешений.

    Returns:
        Количество применённых разрешений.

    Raises:
        TypeError: Если бэкенд асинхронный или не поддерживается.
        RuntimeError: Если Playwright не Chromium или нет страниц для CDP.
    """
    commands = build_permission_commands(policy)
    if not commands:
        return 0
    if _is_selenium(target):
        count = _apply_selenium(target, commands)
    else:
        context = _playwright_context(target)
        if context is None:
            if _is_nodriver(target):
                raise TypeError(
                    "Передан nodriver; используйте async_apply_permissions().",
                )
            raise TypeError(
                "Неподдерживаемый бэкенд: ожидались Selenium или синхронный Playwright.",
            )
        count = _apply_playwright_sync(context, target, commands)
    logger.debug("Применено разрешений: %d", count)
    return count


def _has(target: Any, name: str) -> bool:
    """Проверяет наличие вызываемого атрибута у объекта."""
    return callable(getattr(target, name, None))


def _is_selenium(target: Any) -> bool:
    """Определяет Selenium WebDriver по поддержке CDP-команд."""
    return _has(target, "execute_cdp_cmd")


def _is_nodriver(target: Any) -> bool:
    """Определяет вкладку nodriver по отправке команд и обработчикам событий."""
    return _has(target, "send") and _has(target, "add_handler")


def _playwright_context(target: Any) -> Any | None:
    """Возвращает ``BrowserContext`` для цели Playwright или ``None``."""
    if _has(target, "grant_permissions"):
        return target
    context = getattr(target, "context", None)
    if context is not None and _has(context, "grant_permissions"):
        return context
    return None


def _playwright_page(context: Any, target: Any) -> Any | None:
    """Возвращает страницу Playwright, если цель — сама страница."""
    if target is context:
        pages = list(getattr(context, "pages", ()) or ())
        return pages[0] if pages else None
    return target


def _open_cdp_session(context: Any, page: Any | None) -> Any:
    """Открывает браузерную CDP-сессию, откатываясь к странице.

    Args:
        context: Контекст Playwright.
        page: Страница Playwright, если она известна.

    Returns:
        Синхронная или асинхронная CDP-сессия.

    Raises:
        RuntimeError: Если у контекста нет страниц и браузерной сессии.
    """
    browser = getattr(context, "browser", None)
    factory = getattr(browser, "new_browser_cdp_session", None)
    if callable(factory):
        return factory()
    if page is None:
        raise RuntimeError("Не удалось открыть CDP-сессию: у контекста нет страниц.")
    return context.new_cdp_session(page)


async def _apply_playwright_async(
    context: Any,
    target: Any,
    commands: list[dict[str, Any]],
) -> int:
    """Выполняет CDP-команды разрешений в асинхронном Playwright."""
    page = _playwright_page(context, target)
    session = _open_cdp_session(context, page)
    if inspect.isawaitable(session):
        session = await session
    try:
        for command in commands:
            result = session.send("Browser.setPermission", command)
            if inspect.isawaitable(result):
                await result
    finally:
        detach = getattr(session, "detach", None)
        if callable(detach):
            result = detach()
            if inspect.isawaitable(result):
                await result
    return len(commands)


def _apply_playwright_sync(
    context: Any,
    target: Any,
    commands: list[dict[str, Any]],
) -> int:
    """Выполняет CDP-команды разрешений в синхронном Playwright."""
    browser = getattr(context, "browser", None)
    factories = (
        getattr(browser, "new_browser_cdp_session", None),
        getattr(context, "new_cdp_session", None),
    )
    if any(callable(factory) and inspect.iscoroutinefunction(factory) for factory in factories):
        raise TypeError(
            "Передан асинхронный Playwright; используйте async_apply_permissions().",
        )
    page = _playwright_page(context, target)
    session = _open_cdp_session(context, page)
    try:
        for command in commands:
            session.send("Browser.setPermission", command)
    finally:
        detach = getattr(session, "detach", None)
        if callable(detach):
            detach()
    return len(commands)


def _apply_selenium(driver: Any, commands: list[dict[str, Any]]) -> int:
    """Выполняет CDP-команды разрешений в Selenium."""
    for command in commands:
        driver.execute_cdp_cmd("Browser.setPermission", command)
    return len(commands)


async def _apply_nodriver(tab: Any, policy: PermissionPolicy) -> int:
    """Выполняет CDP-команды разрешений через вкладку nodriver."""
    try:
        from nodriver import cdp
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError("Для nodriver установите пакет nodriver.") from exc
    count = 0
    for permission, setting in policy.settings().items():
        await tab.send(
            cdp.browser.set_permission(
                permission=cdp.browser.PermissionDescriptor(name=CDP_NAMES[permission]),
                setting=cdp.browser.PermissionSetting(setting),
                origin=policy.origin,
            ),
        )
        count += 1
    return count
