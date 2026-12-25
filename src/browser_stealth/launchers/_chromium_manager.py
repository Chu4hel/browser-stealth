"""Менеджер процессов Chromium поверх nodriver для пула браузерных процессов."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.flags import FlagPolicy, sanitize_browser_args
from browser_stealth.launchers._browser_paths import resolve_profile_dir
from browser_stealth.launchers._cdp_startup import pick_pending_browser, registered_browsers
from browser_stealth.launchers._nodriver_process import (
    close_nodriver_browser,
    force_kill_process,
)
from browser_stealth.launchers._nodriver_tabs import close_tab
from browser_stealth.logging import get_logger as setup_logger
from browser_stealth.profiles.hygiene import (
    is_profile_locked,
    sanitize_profile,
    sanitize_profile_crash_state,
)

logger = setup_logger(__name__)


def _sanitize_profile_state(profile_path: Path, *, preserve_session_tabs: bool) -> None:
    """Сбрасывает флаги краша профиля с сохранением или очисткой сессионных вкладок."""
    if preserve_session_tabs:
        sanitize_profile(
            profile_path,
            reset_crash_flags=True,
            clear_sessions=False,
            restore_on_startup=1,
        )
        return
    sanitize_profile_crash_state(profile_path)


class ChromiumProcessManager:
    """Управляет жизненным циклом процесса Chromium через nodriver, сетевым окружением и сессиями."""

    def __init__(self) -> None:
        """Инициализирует менеджер процессов."""
        self._preserved_profiles: set[Path] = set()
        self._preserved_browsers: set[int] = set()

    async def launch(
        self,
        profile_path: Path | str,
        headless: bool = False,
        proxy_server: str | None = None,
        profile_name: str | None = None,
        tunnel_cls: type | None = None,
        extra_args: list[str] | None = None,
        browser_executable_path: Path | str | None = None,
        sandbox: bool = True,
        flag_policy: FlagPolicy | str = FlagPolicy.SANITIZE,
        preserve_session_tabs: bool = False,
    ) -> tuple[Any, Any | None]:
        """Запускает процесс Chromium через nodriver с изоляцией профиля и поддержкой прокси.

        Args:
            profile_path: Путь к директории пользовательских данных Chromium (user-data-dir).
            headless: Флаг запуска браузера в фоновом (headless) режиме.
            proxy_server: Строка подключения к прокси (URL или host:port[:user:pass]).
            profile_name: Человекочитаемое имя профиля для информационного логирования.
            tunnel_cls: Опциональный класс создания прокси-туннеля (по умолчанию AsyncProxyTunnel).
            extra_args: Дополнительные флаги командной строки браузера.
            browser_executable_path: Пользовательский путь к бинарнику Chromium.
            sandbox: Использовать ли песочницу Chrome (по умолчанию True).
            flag_policy: Политика обработки неподдерживаемых флагов Chromium.
                По умолчанию опасные флаги удаляются с предупреждением в лог.
            preserve_session_tabs: Не удалять сохранённые вкладки прошлой сессии и не
                закрывать дополнительные вкладки при запуске (для ручного режима).

        Returns:
            Кортеж из (nodriver.Browser, AsyncProxyTunnel | None).
        """
        from browser_stealth.launchers import nodriver as _nd

        _nd.ensure_local_no_proxy()
        p_path = resolve_profile_dir(profile_path)
        if preserve_session_tabs:
            self._preserved_profiles.add(p_path)
        else:
            self._preserved_profiles.discard(p_path)
        user_data_str = str(p_path)
        if browser_executable_path is None:
            browser_executable_path = _nd.discover_browser_executable()

        recommended_args = get_browser_launch_args()
        excluded_args = {"--disable-blink-features=AutomationControlled", "--no-sandbox"}
        if preserve_session_tabs:
            excluded_args.add("--restore-last-session=false")
        browser_args: list[str] = [arg for arg in recommended_args if arg not in excluded_args]

        startup_flags = [
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if not preserve_session_tabs:
            startup_flags.append("--restore-last-session=false")
        for flag in startup_flags:
            if flag not in browser_args:
                browser_args.append(flag)

        if not headless and "--start-maximized" not in browser_args:
            browser_args.append("--start-maximized")

        if extra_args:
            for e_arg in extra_args:
                if e_arg not in browser_args:
                    browser_args.append(e_arg)

        browser_args = sanitize_browser_args(browser_args, policy=flag_policy)

        proxy_tunnel = None
        if proxy_server:
            from browser_stealth.proxy.tunnel import setup_browser_proxy

            proxy_tunnel = await setup_browser_proxy(
                proxy=proxy_server,
                browser_args=browser_args,
                purpose=profile_name or p_path.name,
                fail_on_dead=False,
                tunnel_cls=tunnel_cls,
            )

        if is_profile_locked(p_path):
            if proxy_tunnel is not None:
                try:
                    await proxy_tunnel.stop()
                except Exception:
                    pass
            raise RuntimeError(
                f"Каталог профиля '{p_path}' заблокирован существующим процессом Chromium; "
                "повторный запуск запрещён"
            )
        _sanitize_profile_state(p_path, preserve_session_tabs=preserve_session_tabs)

        logger.info(
            "Запуск Chromium через nodriver (профиль: %s, headless=%s)...",
            profile_name or p_path.name,
            headless,
        )
        uc = _nd._get_nodriver_module()
        known_browsers = registered_browsers(uc)
        browser: Any | None = None
        try:
            start_kwargs: dict[str, Any] = {
                "user_data_dir": user_data_str,
                "headless": headless,
                "browser_args": browser_args,
                "sandbox": sandbox,
            }
            if browser_executable_path is not None:
                start_kwargs["browser_executable_path"] = str(browser_executable_path)

            browser = await uc.start(**start_kwargs)

            for _ in range(15):
                try:
                    if hasattr(browser, "update_targets") and callable(browser.update_targets):
                        await browser.update_targets()
                    tabs = getattr(browser, "tabs", None)
                    if isinstance(tabs, list) and len(tabs) > 0:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.1)

            if not preserve_session_tabs:
                current_tabs = [t for t in getattr(browser, "tabs", []) if hasattr(t, "close")]
                if len(current_tabs) > 1:
                    logger.info(
                        "Обнаружено %d открытых вкладок при запуске. Очистка старых сессионных вкладок...",
                        len(current_tabs),
                    )
                    for extra_tab in current_tabs[1:]:
                        await close_tab(extra_tab, timeout=3.0)

            if preserve_session_tabs:
                self._preserved_browsers.add(id(browser))
            return browser, proxy_tunnel
        except BaseException:
            pending = browser
            if pending is None:
                pending = pick_pending_browser(uc, known_browsers)
            if pending is not None:
                try:
                    await close_nodriver_browser(
                        pending,
                        timeout=5.0,
                        force_kill_fn=force_kill_process,
                    )
                except Exception as exc:
                    logger.debug("Ошибка очистки незавершённого запуска Chromium: %s", exc)
            _sanitize_profile_state(p_path, preserve_session_tabs=preserve_session_tabs)
            if proxy_tunnel is not None:
                try:
                    await proxy_tunnel.stop()
                except Exception:
                    pass
            raise

    async def stop(
        self,
        browser: Any | None,
        proxy_tunnel: Any | None = None,
        profile_path: Path | str | None = None,
        *,
        preserve_session_tabs: bool = False,
    ) -> None:
        """Корректно завершает работу процесса Chromium и сопутствующего прокси-туннеля.

        Args:
            browser: Активный экземпляр nodriver Browser.
            proxy_tunnel: Активный туннель прокси (если использовался).
            profile_path: Директория профиля для пост-санитизации состояния краша.
            preserve_session_tabs: Не удалять сохранённые вкладки сессии при остановке.
        """
        p_path = Path(profile_path).resolve() if profile_path is not None else None
        preserve_sessions = (
            preserve_session_tabs
            or (p_path is not None and p_path in self._preserved_profiles)
            or (browser is not None and id(browser) in self._preserved_browsers)
        )
        if browser is not None:
            logger.info("Закрытие сеанса Chromium...")
            try:
                if hasattr(browser, "aclose") and callable(browser.aclose):
                    try:
                        await asyncio.wait_for(browser.aclose(), timeout=2.0)
                    except Exception:
                        pass

                proc = getattr(browser, "_process", None)
                if proc is not None:
                    for pipe in (
                        getattr(proc, "stdin", None),
                        getattr(proc, "stdout", None),
                        getattr(proc, "stderr", None),
                    ):
                        if pipe is not None and hasattr(pipe, "close"):
                            try:
                                pipe.close()
                            except Exception:
                                pass
                    transport = getattr(proc, "_transport", None)
                    if transport is not None and hasattr(transport, "close"):
                        try:
                            transport.close()
                        except Exception:
                            pass

                await close_nodriver_browser(
                    browser,
                    timeout=2.0,
                    force_kill_fn=force_kill_process,
                )
            except Exception as exc:
                logger.debug("Ошибка при закрытии браузера: %s", exc)
                proc = getattr(browser, "_process", None)
                pid = getattr(proc, "pid", None)
                if isinstance(pid, int) and not isinstance(pid, bool):
                    await force_kill_process(proc, pid)
            finally:
                if p_path is not None:
                    _sanitize_profile_state(
                        p_path,
                        preserve_session_tabs=preserve_sessions,
                    )
                await asyncio.sleep(0.1)

        if proxy_tunnel is not None:
            logger.info("Остановка туннеля аутентификации прокси...")
            try:
                await proxy_tunnel.stop()
            except Exception as exc:
                logger.debug("Ошибка остановки прокси-туннеля: %s", exc)


__all__ = ["ChromiumProcessManager"]
