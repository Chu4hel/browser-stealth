"""Фабрики и контекстные менеджеры для запуска браузера nodriver с антидетектом."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from chutils.secret_manager.providers import EnvProvider

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.flags import FlagPolicy, sanitize_browser_args
from browser_stealth.concurrency.reaper import (
    IdleBrowserReaper,
    IdleBrowserReaperConfig,
    IdleReaper,
    IdleReaperConfig,
)
from browser_stealth.connection import BROWSER_DETACHED_ATTR
from browser_stealth.env import ensure_local_no_proxy
from browser_stealth.humanize.page.dialogs import async_enable_auto_dialog_handler
from browser_stealth.launchers._browser_paths import (
    discover_browser_executable,
    resolve_profile_dir,
)
from browser_stealth.launchers._cdp_discovery import discover_active_cdp_endpoint
from browser_stealth.launchers._cdp_startup import (
    STARTUP_TIMEOUT,
    await_cdp_ready,
    pick_pending_browser,
    registered_browsers,
)
from browser_stealth.launchers._cdp_values import safe_extract_dict, unpack_cdp_value
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager
from browser_stealth.launchers._nodriver_process import (
    _REATTACHED_ATTR,
    close_nodriver_browser,
)
from browser_stealth.launchers._nodriver_process import (
    force_kill_process as _force_kill_process,
)
from browser_stealth.launchers._nodriver_tabs import (
    _pick_primary_tab,
    cleanup_duplicate_empty_tabs,
    close_tab,
    enable_auto_dialog_handler,
    refresh_target_url,
    safe_get_or_open_tab,
)
from browser_stealth.lifecycle import register_cleanup, unregister_cleanup
from browser_stealth.logging import get_logger as setup_logger
from browser_stealth.profiles.hygiene import (
    is_profile_locked,
    sanitize_profile,
    sanitize_profile_crash_state,
)
from browser_stealth.proxy.adapters import get_nodriver_proxy_args
from browser_stealth.proxy.models import ProxyConfig

logger = setup_logger(__name__)

_CLEANUP_CALLBACK_ATTR = "_browser_stealth_cleanup_callback"
_RESERVED_BROWSER_ARG_NAMES = frozenset(
    {
        "--user-data-dir",
        "--remote-debugging-port",
        "--proxy-server",
        "--user-agent",
    }
)


def _is_reserved_browser_arg(argument: str) -> bool:
    """Проверяет, относится ли аргумент к служебным флагам браузера.

    Args:
        argument: Аргумент командной строки Chromium.

    Returns:
        ``True``, если флаг управляется библиотекой и не должен задаваться пользователем.
    """
    name = argument.split("=", 1)[0].strip()
    return name in _RESERVED_BROWSER_ARG_NAMES


def _unregister_browser_cleanup(browser: Any) -> None:
    """Снимает зарегистрированный lifecycle-cleanup после штатного закрытия.

    Args:
        browser: Экземпляр nodriver.Browser.
    """
    callback = getattr(browser, _CLEANUP_CALLBACK_ATTR, None)
    if callback is not None:
        unregister_cleanup(callback)
    try:
        delattr(browser, _CLEANUP_CALLBACK_ATTR)
    except (AttributeError, TypeError):
        pass


def _get_nodriver_module() -> Any:
    """Безопасно импортирует библиотеку nodriver.

    Returns:
        Модуль nodriver.

    Raises:
        ImportError: Если nodriver не установлен.
    """
    try:
        import nodriver as uc

        return uc
    except ImportError as err:
        raise ImportError(
            "Для использования nodriver необходимо установить библиотеку: "
            'pip install "browser-stealth[nodriver]"'
        ) from err


async def _close_browser(browser: Any, *, timeout: float, strict: bool = False) -> None:
    """Закрывает соединение с браузером, используя ``_force_kill_process`` модуля."""
    try:
        await close_nodriver_browser(
            browser,
            timeout=timeout,
            strict=strict,
            force_kill_fn=_force_kill_process,
        )
    finally:
        _unregister_browser_cleanup(browser)


async def _configure_browser(
    browser: Any,
    config: AntidetectConfig,
    *,
    apply_config_to_tab: bool,
    patch_tab_find: bool,
    reattached: bool,
    register_lifecycle_cleanup: bool = True,
    cleanup_duplicate_tabs: bool = True,
    auto_accept_dialogs: bool = True,
) -> None:
    """Регистрирует очистку и применяет настройки антидетекта к вкладке.

    Args:
        browser: Экземпляр nodriver.Browser.
        config: Конфигурация антидетекта.
        apply_config_to_tab: Применять ли конфигурацию к основной вкладке.
        patch_tab_find: Устанавливать ли безопасную обёртку ``Tab.find``.
        reattached: True, если браузер уже был запущен и не принадлежит сессии.
        register_lifecycle_cleanup: Регистрировать ли процесс-wide cleanup.
        cleanup_duplicate_tabs: Закрывать ли лишние пустые вкладки.
    """
    if register_lifecycle_cleanup:

        def _cleanup_browser() -> Any:
            try:
                if getattr(browser, BROWSER_DETACHED_ATTR, False) is True:
                    return None
                if reattached:
                    close_method = getattr(browser, "aclose", None)
                    if callable(close_method):
                        return close_method()
                    return None

                stop_method = getattr(browser, "stop", None)
                if callable(stop_method):
                    return stop_method()
            except Exception:
                pass
            return None

        register_cleanup(_cleanup_browser)
        try:
            setattr(browser, _CLEANUP_CALLBACK_ATTR, _cleanup_browser)
        except (AttributeError, TypeError):
            pass

    if cleanup_duplicate_tabs:
        await cleanup_duplicate_empty_tabs(browser)
    tab = _pick_primary_tab(browser)
    if tab is None and (apply_config_to_tab or patch_tab_find):
        tab = getattr(browser, "main_tab", None)
        if tab is None:
            tabs = getattr(browser, "tabs", [])
            if tabs:
                tab = tabs[0]

    if patch_tab_find and tab is not None:
        try:
            from browser_stealth.humanize.safe_find import install_safe_find

            install_safe_find(tab)
        except Exception as exc:
            logger.debug(f"Не удалось установить безопасный Tab.find: {exc}")

    if apply_config_to_tab and tab is not None:
        try:
            await config.apply_to_nodriver(tab)
        except Exception as exc:
            logger.debug(f"Не удалось применить AntidetectConfig к вкладке nodriver: {exc}")

    if auto_accept_dialogs:
        if tab is not None:
            await async_enable_auto_dialog_handler(tab, browser=browser)
        tabs = getattr(browser, "tabs", None)
        if isinstance(tabs, (list, tuple)):
            for item in tabs:
                await async_enable_auto_dialog_handler(item, browser=browser)


async def _reattach_browser(
    uc: Any,
    endpoint: tuple[str, int],
    *,
    config: AntidetectConfig,
    apply_config_to_tab: bool,
    patch_tab_find: bool,
    auto_accept_dialogs: bool = True,
    kwargs: dict[str, Any],
) -> Any:
    """Подключается к уже запущенному Chromium по CDP и настраивает вкладку.

    Args:
        uc: Модуль nodriver.
        endpoint: Пара ``(host, port)`` активного CDP-эндпоинта.
        config: Конфигурация антидетекта.
        apply_config_to_tab: Применять ли конфигурацию к основной вкладке.
        patch_tab_find: Устанавливать ли безопасную обёртку ``Tab.find``.
        kwargs: Дополнительные параметры для ``uc.start``.

    Returns:
        Подключённый экземпляр nodriver.Browser.

    Raises:
        RuntimeError: Если подключиться к найденному эндпоинту не удалось.
    """
    host, port = endpoint
    start_kwargs = dict(kwargs)
    start_kwargs.pop("host", None)
    start_kwargs.pop("port", None)
    try:
        browser = await uc.start(host=host, port=port, **start_kwargs)
    except Exception as exc:
        raise RuntimeError(
            f"Не удалось переподключиться к активному Chromium на {host}:{port}: {exc}"
        ) from exc

    setattr(browser, _REATTACHED_ATTR, True)
    logger.info("Подключение к уже запущенному Chromium на %s:%d", host, port)
    await _configure_browser(
        browser,
        config,
        apply_config_to_tab=apply_config_to_tab,
        patch_tab_find=patch_tab_find,
        reattached=True,
        auto_accept_dialogs=auto_accept_dialogs,
    )
    return browser


async def launch_nodriver(
    config: AntidetectConfig | None = None,
    *,
    user_data_dir: Path | str | None = None,
    browser_executable_path: Path | str | None = None,
    proxy: ProxyConfig | str | dict[str, object] | None = None,
    headless: bool = False,
    browser_args: list[str] | None = None,
    browser_args_policy: FlagPolicy | str = FlagPolicy.SANITIZE,
    apply_config_to_tab: bool = True,
    sanitize_profile_dir: bool = True,
    auto_reattach: bool = True,
    patch_tab_find: bool = True,
    auto_accept_dialogs: bool = True,
    sandbox: bool | None = None,
    register_lifecycle_cleanup: bool = True,
    **kwargs: Any,
) -> Any:
    """Запускает браузер nodriver с рекомендуемыми стелс-аргументами и AntidetectConfig.

    Args:
        config: Экземпляр AntidetectConfig. Если None, используется
            ``AntidetectConfig.preset_stealth_nodriver()``.
        user_data_dir: Путь к постоянному каталогу профиля браузера.
        browser_executable_path: Пользовательский путь к бинарному файлу Chromium.
        proxy: Настройки прокси (строка, ProxyConfig или dict).
        headless: Флаг запуска в фоновом (headless) режиме.
        browser_args: Дополнительные аргументы командной строки Chromium.
        browser_args_policy: Политика обработки неподдерживаемых флагов Chromium.
        apply_config_to_tab: Если True, применяет конфигурацию антидетекта к первой вкладке.
        sanitize_profile_dir: Если True, очищает профиль от следов аварийного завершения.
        auto_reattach: Если True, подключается к уже запущенному Chromium с тем же профилем.
        patch_tab_find: Если True, заменяет ``Tab.find`` безопасной обёрткой.
        auto_accept_dialogs: Если True, подключает автообработчик нативных JS-диалогов.
        sandbox: Использовать ли песочницу Chromium (``None`` — автоопределение по аргументам).
        register_lifecycle_cleanup: Регистрировать ли глобальный обработчик завершения процесса.
        **kwargs: Дополнительные параметры для передачи в ``nodriver.start()``.

    Returns:
        Экземпляр nodriver.Browser.

    Raises:
        RuntimeError: Если найденный CDP-эндпоинт не удалось подключить.
    """
    ensure_local_no_proxy()
    uc = _get_nodriver_module()

    if config is None:
        config = AntidetectConfig.preset_stealth_nodriver()

    if user_data_dir is not None:
        user_data_dir = resolve_profile_dir(user_data_dir)

    if auto_reattach and user_data_dir is not None:
        try:
            endpoint = discover_active_cdp_endpoint(user_data_dir)
        except Exception as exc:
            logger.debug(f"Не удалось найти активный CDP-эндпоинт: {exc}")
            endpoint = None
        if endpoint is not None:
            return await _reattach_browser(
                uc,
                endpoint,
                config=config,
                apply_config_to_tab=apply_config_to_tab,
                patch_tab_find=patch_tab_find,
                auto_accept_dialogs=auto_accept_dialogs,
                kwargs=kwargs,
            )

    merged_args: list[str] = list(get_browser_launch_args())
    if proxy is not None:
        for p_arg in get_nodriver_proxy_args(proxy):
            if p_arg not in merged_args:
                merged_args.append(p_arg)
    if browser_args:
        for b_arg in browser_args:
            if _is_reserved_browser_arg(b_arg):
                logger.warning(
                    "Пользовательский аргумент %r запрещён: служебный флаг управляется "
                    "browser-stealth",
                    b_arg,
                )
                continue
            if b_arg not in merged_args:
                merged_args.append(b_arg)
    if config.user_agent and not any(a.startswith("--user-agent=") for a in merged_args):
        merged_args.append(f"--user-agent={config.user_agent}")
    merged_args = sanitize_browser_args(merged_args, policy=browser_args_policy)

    if sanitize_profile_dir and user_data_dir is not None:
        try:
            sanitize_profile(user_data_dir)
        except Exception as exc:
            logger.debug(f"Не удалось выполнить sanitize_profile для {user_data_dir}: {exc}")

    if browser_executable_path is None:
        env_provider = EnvProvider()
        env_path = env_provider.get("BROWSER_EXECUTABLE_PATH", "browser_stealth") or (
            env_provider.get("CHROME_BIN", "browser_stealth")
        )
        browser_executable_path = discover_browser_executable(env_path)

    start_kwargs: dict[str, Any] = dict(kwargs)
    if user_data_dir is not None:
        start_kwargs["user_data_dir"] = str(user_data_dir)
    if browser_executable_path is not None:
        start_kwargs["browser_executable_path"] = str(browser_executable_path)
    if sandbox is None:
        sandbox = not any(
            arg == "--no-sandbox" or arg.startswith("--no-sandbox=") for arg in merged_args
        )
    start_kwargs["sandbox"] = sandbox

    known_browsers = registered_browsers(uc)
    try:
        browser = await uc.start(
            browser_args=merged_args,
            headless=headless,
            **start_kwargs,
        )
    except Exception as exc:
        pending = pick_pending_browser(uc, known_browsers)
        if pending is None:
            raise
        logger.warning(
            "nodriver не дождался порта CDP (%s), продолжаем ожидание до %.0f с",
            exc,
            STARTUP_TIMEOUT,
        )
        try:
            browser = await await_cdp_ready(uc, pending, timeout=STARTUP_TIMEOUT)
        except BaseException:
            try:
                await _close_browser(pending, timeout=5.0)
            except Exception as cleanup_exc:
                logger.debug("Ошибка очистки Chromium после сбоя CDP: %s", cleanup_exc)
            raise

    try:
        await _configure_browser(
            browser,
            config,
            apply_config_to_tab=apply_config_to_tab,
            patch_tab_find=patch_tab_find,
            reattached=False,
            register_lifecycle_cleanup=register_lifecycle_cleanup,
            auto_accept_dialogs=auto_accept_dialogs,
        )
    except BaseException:
        if not register_lifecycle_cleanup:
            await _close_browser(browser, timeout=5.0)
        raise

    return browser


@asynccontextmanager
async def nodriver_session(
    config: AntidetectConfig | None = None,
    *,
    user_data_dir: Path | str | None = None,
    browser_executable_path: Path | str | None = None,
    proxy: ProxyConfig | str | dict[str, object] | None = None,
    headless: bool = False,
    browser_args: list[str] | None = None,
    browser_args_policy: FlagPolicy | str = FlagPolicy.SANITIZE,
    apply_config_to_tab: bool = True,
    sanitize_profile_dir: bool = True,
    auto_reattach: bool = True,
    patch_tab_find: bool = True,
    auto_accept_dialogs: bool = True,
    sandbox: bool | None = None,
    **kwargs: Any,
) -> AsyncIterator[Any]:
    """Асинхронный контекстный менеджер сессии браузера nodriver с гарантированным закрытием.

    Args:
        config: Экземпляр AntidetectConfig. Если None, используется
            ``AntidetectConfig.preset_stealth_nodriver()``.
        user_data_dir: Путь к постоянному каталогу профиля браузера.
        browser_executable_path: Пользовательский путь к бинарному файлу Chromium.
        proxy: Настройки прокси.
        headless: Флаг запуска в headless режиме.
        browser_args: Дополнительные флаги Chromium.
        browser_args_policy: Политика обработки неподдерживаемых флагов Chromium.
        apply_config_to_tab: Автоматически применить AntidetectConfig к вкладке.
        sanitize_profile_dir: Выполнить санитайзинг профиля перед запуском.
        auto_reattach: Подключаться к уже запущенному Chromium, использующему профиль.
        patch_tab_find: Заменить ``Tab.find`` безопасной обёрткой без обхода сторонних iframe.
        auto_accept_dialogs: Подключить автообработчик нативных JS-диалогов на вкладках.
        sandbox: Использовать ли песочницу Chromium.
        **kwargs: Дополнительные параметры ``nodriver.start()``.

    Yields:
        Экземпляр nodriver.Browser.
    """
    browser = await launch_nodriver(
        config=config,
        user_data_dir=user_data_dir,
        browser_executable_path=browser_executable_path,
        proxy=proxy,
        headless=headless,
        browser_args=browser_args,
        browser_args_policy=browser_args_policy,
        apply_config_to_tab=apply_config_to_tab,
        sanitize_profile_dir=sanitize_profile_dir,
        auto_reattach=auto_reattach,
        patch_tab_find=patch_tab_find,
        auto_accept_dialogs=auto_accept_dialogs,
        sandbox=sandbox,
        **kwargs,
    )
    try:
        yield browser
    finally:
        await _close_browser(browser, timeout=5.0)


__all__ = [
    "ChromiumProcessManager",
    "IdleBrowserReaper",
    "IdleBrowserReaperConfig",
    "IdleReaper",
    "IdleReaperConfig",
    "cleanup_duplicate_empty_tabs",
    "close_tab",
    "discover_active_cdp_endpoint",
    "discover_browser_executable",
    "enable_auto_dialog_handler",
    "ensure_local_no_proxy",
    "is_profile_locked",
    "launch_nodriver",
    "nodriver_session",
    "refresh_target_url",
    "resolve_profile_dir",
    "safe_extract_dict",
    "safe_get_or_open_tab",
    "sanitize_profile",
    "sanitize_profile_crash_state",
    "unpack_cdp_value",
]
