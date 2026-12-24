from __future__ import annotations

import importlib.util
import inspect
import re
import sys
from typing import Any

from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.fingerprint._chrome_versions import (
    DEFAULT_CHROME_MAJOR,
    DEFAULT_CHROME_VERSION,
)
from browser_stealth.logging import get_logger as setup_logger

from .config import AntidetectConfig
from .scripts import (
    DEFAULT_DEVICE_MEMORY,
    DEFAULT_HARDWARE_CONCURRENCY,
    DEFAULT_WEBGL_RENDERER,
    DEFAULT_WEBGL_VENDOR,
    _get_antidetect_js,
)

logger = setup_logger(__name__)


def get_client_hints(user_agent: str | None = None) -> dict[str, Any]:
    """Генерирует словарь согласованных Client Hints (navigator.userAgentData) на основе User-Agent.

    Args:
        user_agent: Строка User-Agent. Если None, используется стандартный Chrome на Windows.

    Returns:
        Словарь с параметрами Client Hints: platform, mobile, brands.
    """
    ua = user_agent or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{DEFAULT_CHROME_VERSION} Safari/537.36"
    )

    platform = "Windows"
    if "iPhone" in ua or "iPad" in ua:
        platform = "iOS"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        platform = "macOS"
    elif "Android" in ua:
        platform = "Android"
    elif "Linux" in ua:
        platform = "Linux"

    mobile = platform in ("Android", "iOS") or "Mobile" in ua

    # Извлечение версии Chrome
    chrome_match = re.search(r"Chrome/(\d+)", ua)
    chrome_version = chrome_match.group(1) if chrome_match else str(DEFAULT_CHROME_MAJOR)

    brands = [
        {"brand": "Not_A Brand", "version": "8"},
        {"brand": "Chromium", "version": chrome_version},
        {"brand": "Google Chrome", "version": chrome_version},
    ]

    return {
        "platform": platform,
        "mobile": mobile,
        "brands": brands,
    }


_PLATFORM_DEFAULTS: dict[str, tuple[str, str, str]] = {
    # platform -> (cdp_navigator_platform, platform_version, architecture)
    "Windows": ("Win32", "15.0.0", "x86"),
    "macOS": ("MacIntel", "14.5.0", "arm"),
    "Linux": ("Linux x86_64", "6.5.0", "x86"),
    "Android": ("Linux armv8l", "14.0.0", "arm"),
    "iOS": ("iPhone", "17.0.0", "arm"),
}


def _build_user_agent_metadata_payload(
    user_agent: str,
    client_hints: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Формирует платформу и CDP UserAgentMetadata, согласованные с User-Agent.

    Передача userAgentMetadata обязательна для того, чтобы Chromium не отключал
    HTTP-заголовки Client Hints (Sec-Ch-Ua*) при вызове setUserAgentOverride.

    Args:
        user_agent: Строка User-Agent.
        client_hints: Опциональные переопределения Client Hints.

    Returns:
        Кортеж `(cdp_platform, metadata_dict)` в camelCase-формате CDP.
    """
    hints = get_client_hints(user_agent)
    if client_hints:
        for key in ("platform", "mobile", "brands"):
            if key in client_hints and client_hints[key] is not None:
                hints[key] = client_hints[key]

    platform = str(hints.get("platform", "Windows"))
    mobile = bool(hints.get("mobile", False))
    brands = list(hints.get("brands") or [])

    full_match = re.search(r"Chrome/(\d+\.\d+\.\d+\.\d+)", user_agent)
    if full_match:
        full_version = full_match.group(1)
    else:
        major_match = re.search(r"Chrome/(\d+)", user_agent)
        major = major_match.group(1) if major_match else "120"
        full_version = f"{major}.0.0.0"

    full_version_list = [
        {
            "brand": str(item["brand"]),
            "version": (
                full_version
                if "chrom" in str(item["brand"]).lower()
                else (
                    str(item["version"])
                    if "." in str(item["version"])
                    else f"{item['version']}.0.0.0"
                )
            ),
        }
        for item in brands
        if isinstance(item, dict) and "brand" in item and "version" in item
    ]
    normalized_brands = [
        {"brand": str(item["brand"]), "version": str(item["version"])}
        for item in brands
        if isinstance(item, dict) and "brand" in item and "version" in item
    ]

    cdp_platform, platform_version, architecture = _PLATFORM_DEFAULTS.get(
        platform, ("Win32", "15.0.0", "x86")
    )
    metadata: dict[str, Any] = {
        "platform": platform,
        "platformVersion": platform_version,
        "architecture": architecture,
        "model": "",
        "mobile": mobile,
        "brands": normalized_brands,
        "fullVersionList": full_version_list,
        "fullVersion": full_version,
        "bitness": "64",
        "wow64": False,
        "formFactors": ["Mobile"] if mobile else ["Desktop"],
    }
    return cdp_platform, metadata


ANTIDETECT_JS_SCRIPT = _get_antidetect_js(
    DEFAULT_WEBGL_VENDOR,
    DEFAULT_WEBGL_RENDERER,
    DEFAULT_HARDWARE_CONCURRENCY,
    DEFAULT_DEVICE_MEMORY,
)
"""JavaScript-инъекция для скрытия признаков автоматизации браузера (webdriver, Canvas WebGL и др.) с настройками по умолчанию."""


def _ensure_playwright() -> None:
    if "playwright" in sys.modules:
        return
    try:
        if importlib.util.find_spec("playwright") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Для использования Playwright-функций требуется библиотека 'playwright'.\n"
            'Установите её: pip install "browser-stealth[playwright]"',
            dependency="playwright",
            hint='Выполните pip install "browser-stealth[playwright]"',
        )


def _ensure_selenium() -> None:
    if "selenium" in sys.modules:
        return
    try:
        if importlib.util.find_spec("selenium") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Для использования Selenium-функций требуется библиотека 'selenium'.\n"
            'Установите её: pip install "browser-stealth[selenium]"',
            dependency="selenium",
            hint='Выполните pip install "browser-stealth[selenium]"',
        )


def _ensure_nodriver() -> None:
    if "nodriver" in sys.modules:
        return
    try:
        if importlib.util.find_spec("nodriver") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Для использования nodriver-функций требуется библиотека 'nodriver'.\n"
            'Установите её: pip install "browser-stealth[nodriver]"',
            dependency="nodriver",
            hint='Выполните pip install "browser-stealth[nodriver]"',
        )


async def apply_antidetect_playwright(
    context: Any,
    *,
    config: AntidetectConfig | None = None,
    webgl_vendor: str = DEFAULT_WEBGL_VENDOR,
    webgl_renderer: str = DEFAULT_WEBGL_RENDERER,
    hardware_concurrency: int = DEFAULT_HARDWARE_CONCURRENCY,
    device_memory: int = DEFAULT_DEVICE_MEMORY,
    stealth_minimal: bool = False,
    session_seed: str | int = 1337,
    client_hints: dict[str, Any] | None = None,
    user_agent: str | None = None,
) -> None:
    """Применяет JS-инъекции анти-детекта к контексту Playwright.

    Args:
        context: Объект контекста Playwright BrowserContext.
        config: Экземпляр AntidetectConfig (если указан, параметры берутся из него).
        webgl_vendor: Подменяемый производитель WebGL.
        webgl_renderer: Подменяемая видеокарта WebGL.
        hardware_concurrency: Эмулируемое количество ядер процессора.
        device_memory: Эмулируемый объем оперативной памяти в ГБ.
        stealth_minimal: Если True, не накладывать синтетический шум на Canvas и не подменять WebGL.
        session_seed: Сид для детерминированного шума Canvas.
        client_hints: Дополнительные параметры Client Hints (navigator.userAgentData).
        user_agent: Пользовательская строка User-Agent.
    """
    _ensure_playwright()
    if config is not None:
        webgl_vendor = config.webgl_vendor
        webgl_renderer = config.webgl_renderer
        hardware_concurrency = config.hardware_concurrency
        device_memory = config.device_memory
        stealth_minimal = config.stealth_minimal
        session_seed = config.session_seed
        client_hints = config.client_hints
        if config.user_agent is not None:
            user_agent = config.user_agent

    script = (
        config.get_init_script()
        if config is not None
        else _get_antidetect_js(
            webgl_vendor=webgl_vendor,
            webgl_renderer=webgl_renderer,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            stealth_minimal=stealth_minimal,
            session_seed=session_seed,
            client_hints=client_hints,
            user_agent=user_agent,
        )
    )
    await context.add_init_script(script)
    if config is not None and config.timezone:
        try:
            pages_attr = getattr(context, "pages", None)
            pages = list(pages_attr()) if callable(pages_attr) else []
            for page in pages:
                cdp_session = await context.new_cdp_session(page)
                await cdp_session.send(
                    "Emulation.setTimezoneOverride", {"timezoneId": config.timezone}
                )
        except Exception as exc:
            logger.debug("Не удалось применить Emulation.setTimezoneOverride: %s", exc)


def apply_antidetect_selenium(
    driver: Any,
    *,
    config: AntidetectConfig | None = None,
    webgl_vendor: str = DEFAULT_WEBGL_VENDOR,
    webgl_renderer: str = DEFAULT_WEBGL_RENDERER,
    hardware_concurrency: int = DEFAULT_HARDWARE_CONCURRENCY,
    device_memory: int = DEFAULT_DEVICE_MEMORY,
    stealth_minimal: bool = False,
    session_seed: str | int = 1337,
    client_hints: dict[str, Any] | None = None,
    user_agent: str | None = None,
    strict: bool = False,
) -> None:
    """Применяет JS-инъекции анти-детекта к сессии Selenium.

    Args:
        driver: Экземпляр Selenium WebDriver.
        config: Экземпляр AntidetectConfig (если указан, параметры берутся из него).
        webgl_vendor: Подменяемый производитель WebGL.
        webgl_renderer: Подменяемая видеокарта WebGL.
        hardware_concurrency: Эмулируемое количество ядер процессора.
        device_memory: Эмулируемый объем оперативной памяти в ГБ.
        stealth_minimal: Если True, не накладывать синтетический шум на Canvas и не подменять WebGL.
        session_seed: Сид для детерминированного шума Canvas.
        client_hints: Дополнительные параметры Client Hints (navigator.userAgentData).
        user_agent: Пользовательская строка User-Agent.
        strict: Пробрасывать ошибки обязательных CDP-команд вместо подавления.
    """
    _ensure_selenium()
    if config is not None:
        webgl_vendor = config.webgl_vendor
        webgl_renderer = config.webgl_renderer
        hardware_concurrency = config.hardware_concurrency
        device_memory = config.device_memory
        stealth_minimal = config.stealth_minimal
        session_seed = config.session_seed
        client_hints = config.client_hints
        if config.user_agent is not None:
            user_agent = config.user_agent

    script = (
        config.get_init_script()
        if config is not None
        else _get_antidetect_js(
            webgl_vendor=webgl_vendor,
            webgl_renderer=webgl_renderer,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            stealth_minimal=stealth_minimal,
            session_seed=session_seed,
            client_hints=client_hints,
            user_agent=user_agent,
        )
    )
    if hasattr(driver, "execute_cdp_cmd"):
        try:
            driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": script})
            if user_agent:
                cdp_platform, ua_meta_dict = _build_user_agent_metadata_payload(
                    user_agent, client_hints
                )
                driver.execute_cdp_cmd(
                    "Emulation.setUserAgentOverride",
                    {
                        "userAgent": user_agent,
                        "platform": cdp_platform,
                        "userAgentMetadata": ua_meta_dict,
                    },
                )
            if config is not None and config.timezone:
                driver.execute_cdp_cmd(
                    "Emulation.setTimezoneOverride", {"timezoneId": config.timezone}
                )
        except Exception:
            if strict:
                raise
        if config is not None and config.screen_width and config.screen_height:
            try:
                driver.execute_cdp_cmd(
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "width": config.screen_width,
                        "height": config.screen_height,
                        "deviceScaleFactor": config.device_pixel_ratio or 1.0,
                        "mobile": bool(config.is_mobile),
                    },
                )
            except Exception:
                if strict:
                    raise
        if config is not None and (config.has_touch or config.is_mobile):
            try:
                driver.execute_cdp_cmd(
                    "Emulation.setTouchEmulationEnabled",
                    {
                        "enabled": True,
                        "maxTouchPoints": config.max_touch_points or 5,
                    },
                )
            except Exception:
                if strict:
                    raise
    else:
        driver.execute_script(script)


async def apply_antidetect_nodriver(
    tab: Any,
    *,
    config: AntidetectConfig | None = None,
    webgl_vendor: str = DEFAULT_WEBGL_VENDOR,
    webgl_renderer: str = DEFAULT_WEBGL_RENDERER,
    hardware_concurrency: int = DEFAULT_HARDWARE_CONCURRENCY,
    device_memory: int = DEFAULT_DEVICE_MEMORY,
    stealth_minimal: bool = True,
    session_seed: str | int = 1337,
    client_hints: dict[str, Any] | None = None,
    user_agent: str | None = None,
    strict: bool = False,
) -> None:
    """Применяет JS-инъекции анти-детекта к вкладке (Tab) nodriver.

    По умолчанию stealth_minimal=True для сохранения естественного отпечатка
    реального Chromium и предотвращения детекта искусственного шума Canvas/WebGL.

    Args:
        tab: Объект вкладки nodriver Tab.
        config: Экземпляр AntidetectConfig (если указан, параметры берутся из него).
        webgl_vendor: Подменяемый производитель WebGL.
        webgl_renderer: Подменяемая видеокарта WebGL.
        hardware_concurrency: Эмулируемое количество ядер процессора.
        device_memory: Эмулируемый объем оперативной памяти в ГБ.
        stealth_minimal: Если True, не накладывать синтетический шум на Canvas и не подменять WebGL,
            сохраняя естественный отпечаток установленного браузера Google Chrome (True по умолчанию).
        session_seed: Сид для детерминированного шума Canvas.
        client_hints: Дополнительные параметры Client Hints (navigator.userAgentData).
        user_agent: Пользовательская строка User-Agent для переопределения через CDP.
        strict: Пробрасывать ошибки обязательных CDP-команд вместо подавления.
    """
    _ensure_nodriver()
    from nodriver.cdp import emulation, page

    if config is not None:
        webgl_vendor = config.webgl_vendor
        webgl_renderer = config.webgl_renderer
        hardware_concurrency = config.hardware_concurrency
        device_memory = config.device_memory
        stealth_minimal = config.stealth_minimal
        session_seed = config.session_seed
        client_hints = config.client_hints
        if config.user_agent is not None:
            user_agent = config.user_agent

    # 1. Переопределение User-Agent через CDP Emulation для синхронизации с Client Hints и HTTP заголовками
    if user_agent:
        try:
            cdp_platform, ua_meta_dict = _build_user_agent_metadata_payload(
                user_agent, client_hints
            )
            ua_metadata = emulation.UserAgentMetadata(
                platform=ua_meta_dict["platform"],
                platform_version=ua_meta_dict["platformVersion"],
                architecture=ua_meta_dict["architecture"],
                model=ua_meta_dict["model"],
                mobile=ua_meta_dict["mobile"],
                brands=[
                    emulation.UserAgentBrandVersion(brand=b["brand"], version=b["version"])
                    for b in ua_meta_dict["brands"]
                ],
                full_version_list=[
                    emulation.UserAgentBrandVersion(brand=b["brand"], version=b["version"])
                    for b in ua_meta_dict["fullVersionList"]
                ],
                full_version=ua_meta_dict["fullVersion"],
                bitness=ua_meta_dict["bitness"],
                wow64=ua_meta_dict["wow64"],
                form_factors=ua_meta_dict["formFactors"],
            )
            await tab.send(
                emulation.set_user_agent_override(
                    user_agent=user_agent,
                    platform=cdp_platform,
                    user_agent_metadata=ua_metadata,
                )
            )
        except Exception as exc:
            logger.debug("Не удалось применить Emulation.setUserAgentOverride: %s", exc)
            if strict:
                raise

    # 2. Эмуляция реальных метрик экрана и viewport через CDP Emulation (предотвращает детекцию CSS Media Queries)
    if config is not None and config.screen_width and config.screen_height:
        try:
            await tab.send(
                emulation.set_device_metrics_override(
                    width=config.screen_width,
                    height=config.screen_height,
                    device_scale_factor=config.device_pixel_ratio or 1.0,
                    mobile=bool(config.is_mobile),
                )
            )
        except Exception:
            if strict:
                raise

    # 2.1. Эмуляция сенсорного экрана при наличии has_touch или is_mobile
    if config is not None and (config.has_touch or config.is_mobile):
        try:
            await tab.send(
                emulation.set_touch_emulation_enabled(
                    enabled=True,
                    max_touch_points=config.max_touch_points or 5,
                )
            )
        except Exception:
            if strict:
                raise

    # 2.2. Эмуляция часового пояса через CDP Emulation при наличии timezone
    if config is not None and config.timezone:
        try:
            await tab.send(emulation.set_timezone_override(timezone_id=config.timezone))
        except Exception:
            if strict:
                raise

    script = (
        config.get_init_script()
        if config is not None
        else _get_antidetect_js(
            webgl_vendor=webgl_vendor,
            webgl_renderer=webgl_renderer,
            hardware_concurrency=hardware_concurrency,
            device_memory=device_memory,
            stealth_minimal=stealth_minimal,
            session_seed=session_seed,
            client_hints=client_hints,
        )
    )
    # Двойная инъекция:
    # 3. Включение домена Page и регистрация на новые документы (будущие навигации, редиректы, перезагрузки)
    try:
        await tab.send(page.enable())
    except Exception:
        if strict:
            raise
    await tab.send(page.add_script_to_evaluate_on_new_document(source=script))

    # 4. Мгновенное применение к уже открытой текущей странице (если вкладка активна)
    if hasattr(tab, "evaluate") and callable(tab.evaluate):
        try:
            await tab.evaluate(script)
        except Exception:
            if strict:
                raise


def get_browser_launch_args(*, no_sandbox: bool = False) -> list[str]:
    """Возвращает расширенный набор аргументов запуска браузера для скрытия автоматизации.

    Предотвращает появление инфобаров, системных всплывающих окон Chromium о падениях
    и некорректном завершении сессий.

    Note:
        Флаг ``--no-sandbox`` по умолчанию отключен (False), так как отключение песочницы
        является первичным триггером для многих систем антифрода (Cloudflare, Google Cloud Armor)
        и снижает безопасность. Если запуск производится внутри изолированного Docker-контейнера
        без прав root/SYS_ADMIN, передайте ``no_sandbox=True``.

        Флаги ``--disable-blink-features=AutomationControlled``, ``--use-fake-ui-for-media-stream``
        и подобные намеренно исключены, так как в современных версиях Chromium они
        вызывают системный инфобар о неподдерживаемых флагах или детектируются
        антибот-системами. Скрытие ``navigator.webdriver`` выполняется через
        CDP-инъекцию скрипта антидетекта.

        Пользовательские аргументы запуска проверяются и очищаются функцией
        :func:`browser_stealth.antidetect.flags.sanitize_browser_args`.

    Args:
        no_sandbox: Если True, добавляет флаг ``--no-sandbox`` (рекомендуется только для root Docker-контейнеров).

    Returns:
        Список аргументов командной строки запуска браузера.
    """
    args = [
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        "--password-store=basic",
        "--lang=en-US,en;q=0.9",
        "--mute-audio",
        "--disable-background-timer-throttling",
        "--disable-component-update",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--restore-last-session=false",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--enforce-webrtc-ip-permission-check",
    ]
    if no_sandbox:
        args.insert(0, "--no-sandbox")
    return args


async def _extract_clearance_cookies_async(target: Any) -> dict[str, Any]:
    """Асинхронное извлечение кук и user-agent из Playwright / Nodriver."""
    cookies_dict: dict[str, str] = {}
    ua: str = ""

    send_method = getattr(target, "send", None)
    is_nodriver = callable(send_method) and inspect.iscoroutinefunction(send_method)

    if is_nodriver:
        # Nodriver Tab
        try:
            from nodriver.cdp import network

            cmd_res = await target.send(network.get_cookies())
            raw_cookies = getattr(cmd_res, "cookies", [])
            for c in raw_cookies:
                if isinstance(c, dict):
                    c_name = c.get("name")
                    c_val = c.get("value")
                else:
                    c_name = getattr(c, "name", None)
                    c_val = getattr(c, "value", None)
                if c_name and c_val:
                    cookies_dict[str(c_name)] = str(c_val)
        except Exception:
            pass

        evaluate_method = getattr(target, "evaluate", None)
        if callable(evaluate_method):
            try:
                res = evaluate_method("navigator.userAgent")
                ua = await res if inspect.isawaitable(res) else str(res)
            except Exception:
                ua = ""
    else:
        # Playwright Page / BrowserContext
        cookies_method = None
        context_attr = getattr(target, "context", None)
        if context_attr is not None and hasattr(context_attr, "cookies"):
            cookies_method = getattr(context_attr, "cookies", None)
        elif hasattr(target, "cookies"):
            cookies_method = getattr(target, "cookies", None)

        if callable(cookies_method):
            raw_cookies = cookies_method()
            if inspect.isawaitable(raw_cookies):
                raw_cookies = await raw_cookies
            for c in raw_cookies:
                if isinstance(c, dict) and "name" in c and "value" in c:
                    cookies_dict[c["name"]] = c["value"]

        evaluate_method = getattr(target, "evaluate", None)
        if callable(evaluate_method):
            try:
                res = evaluate_method("navigator.userAgent")
                ua = await res if inspect.isawaitable(res) else str(res)
            except Exception:
                ua = ""

    return {"cookies": cookies_dict, "user_agent": ua}


def _extract_clearance_cookies_sync(target: Any) -> dict[str, Any]:
    """Синхронное извлечение кук и user-agent из Selenium WebDriver."""
    cookies_dict: dict[str, str] = {}
    ua: str = ""

    if hasattr(target, "get_cookies") and callable(target.get_cookies):
        raw_cookies = target.get_cookies()
        for c in raw_cookies:
            if isinstance(c, dict) and "name" in c and "value" in c:
                cookies_dict[c["name"]] = c["value"]

    if hasattr(target, "execute_script") and callable(target.execute_script):
        try:
            ua = str(target.execute_script("return navigator.userAgent;"))
        except Exception:
            ua = ""

    return {"cookies": cookies_dict, "user_agent": ua}


def extract_clearance_cookies(target: Any) -> Any:
    """Извлекает cookies (включая cf_clearance) и User-Agent из сессии браузера.

    Поддерживает Playwright Page/BrowserContext (асинхронно), Nodriver Tab (асинхронно)
    и Selenium WebDriver (синхронно).

    Args:
        target: Экземпляр Playwright (Page, Context), Selenium WebDriver или Nodriver Tab.

    Returns:
        Словарь вида {'cookies': {'cf_clearance': '...', ...}, 'user_agent': '...'},
        либо корутина, возвращающая данный словарь.
    """
    send_method = getattr(target, "send", None)
    context_attr = getattr(target, "context", None)
    cookies_method = (
        getattr(context_attr, "cookies", None) if context_attr else getattr(target, "cookies", None)
    )

    is_async = (callable(send_method) and inspect.iscoroutinefunction(send_method)) or (
        callable(cookies_method) and inspect.iscoroutinefunction(cookies_method)
    )

    if not is_async and hasattr(target, "get_cookies"):
        return _extract_clearance_cookies_sync(target)

    # Для асинхронных драйверов (Playwright, Nodriver)
    return _extract_clearance_cookies_async(target)


__all__ = [
    "ANTIDETECT_JS_SCRIPT",
    "DEFAULT_DEVICE_MEMORY",
    "DEFAULT_HARDWARE_CONCURRENCY",
    "DEFAULT_WEBGL_RENDERER",
    "DEFAULT_WEBGL_VENDOR",
    "_get_antidetect_js",
    "apply_antidetect_nodriver",
    "apply_antidetect_playwright",
    "apply_antidetect_selenium",
    "extract_clearance_cookies",
    "get_browser_launch_args",
    "get_client_hints",
]
