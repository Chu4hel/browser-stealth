"""Адаптер nodriver для BrowserSession."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from browser_stealth._tab_url import current_url, static_url
from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.connection import (
    BROWSER_DETACHED_ATTR,
    check_browser_alive,
    ping_browser_tab,
)
from browser_stealth.env import ensure_local_no_proxy
from browser_stealth.exceptions import (
    BrowserSessionConfigurationError,
    BrowserSessionTimeoutError,
)
from browser_stealth.humanize.page.dialogs import async_enable_auto_dialog_handler
from browser_stealth.launchers._nodriver_tabs import (
    _pick_primary_tab,
    refresh_target_url,
    safe_get_or_open_tab,
)
from browser_stealth.launchers.nodriver import (
    _REATTACHED_ATTR,
    _close_browser,
    _get_nodriver_module,
    launch_nodriver,
)
from browser_stealth.profiles.adapters.nodriver import import_nodriver_profile
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.adapters import NodriverProxyResources, acquire_nodriver_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import prepare_cdp_request, profile_path, rollback_open
from browser_stealth.session.hooks import Observer, RouteGuard
from browser_stealth.session.models import (
    BrowserSessionConfig,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ResourceOwnership,
)
from browser_stealth.session.protocol import (
    AdapterLease,
    ProviderSnapshot,
    SessionOpenRequest,
)

_READY_STATE_ACCEPTED: dict[str, frozenset[str]] = {
    "domcontentloaded": frozenset({"interactive", "complete"}),
    "load": frozenset({"complete"}),
}


async def _wait_for_ready_state(tab: Any, wait_until: str, timeout: float) -> bool:
    """Ждёт ``document.readyState`` до уровня ``wait_until`` поллингом ``evaluate``.

    ``tab.get`` в nodriver возвращается сразу после ``Page.navigate``, не дожидаясь
    разбора документа, поэтому состояние проверяется отдельно.

    Args:
        tab: Вкладка nodriver.
        wait_until: Запрошенное условие завершения навигации.
        timeout: Предельное время ожидания в секундах.

    Returns:
        True, если требуемое состояние документа действительно наблюдалось.

    Raises:
        BrowserSessionTimeoutError: Если состояние не наступило за ``timeout``.
    """
    accepted = _READY_STATE_ACCEPTED.get(wait_until)
    if accepted is None:
        return False
    effective_timeout = max(0.0, float(timeout))
    deadline = time.monotonic() + effective_timeout
    delay = 0.05
    last_state = ""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            state = await asyncio.wait_for(
                tab.evaluate("document.readyState"),
                timeout=min(2.0, remaining),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            state = None
        if isinstance(state, dict):
            state = state.get("readyState")
        if isinstance(state, str):
            last_state = state.strip().lower()
            if last_state in accepted:
                return True
        await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(delay * 2.0, 0.25)
    raise BrowserSessionTimeoutError(
        f"Документ не достиг wait_until={wait_until!r} за {effective_timeout:.1f} с "
        f"(readyState={last_state!r})."
    )


class NodriverAdapter:
    """Управляет owned и borrowed nodriver-браузером."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности nodriver.

        Returns:
            Матрица возможностей провайдера ``ProviderCapabilities``.
        """
        return ProviderCapabilities(
            launch=True,
            attach=True,
            cdp=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
            wait_modes=("domcontentloaded", "load"),
            waits_exact=True,
            new_page=True,
            pages=True,
            native=True,
            native_context=False,
            refresh=True,
            profile_data=True,
            antidetect=True,
            rollback=True,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects.

        Args:
            config: Конфигурация браузерной сессии.
        """
        if config.driver is not None:
            raise BrowserSessionConfigurationError("driver несовместим с провайдером nodriver")

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Разрешает режим подключения.

        Args:
            config: Конфигурация браузерной сессии.
            proxy: Конфигурация прокси или ``None``.

        Returns:
            Подготовленный запрос открытия сессии ``SessionOpenRequest``.
        """
        return await prepare_cdp_request(
            config,
            proxy,
            self.capabilities(),
            owned_proxy_resources=True,
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Запускает или подключает браузер.

        Args:
            request: Подготовленный запрос открытия сессии.

        Returns:
            Активный lease ресурсов провайдера ``AdapterLease``.
        """
        ensure_local_no_proxy()
        if request.connection_mode == "attach":
            return await self._open_attached(request)
        return await self._open_owned(request)

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Native route interception для nodriver отсутствует.

        Args:
            lease: Активный lease провайдера.
            guard: Обработчик проверки маршрутов.
        """
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Native observer для nodriver отсутствует.

        Args:
            lease: Активный lease провайдера.
            observer: Наблюдатель событий сессии.
        """
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет безопасную навигацию в выбранной вкладке lease.page.

        Args:
            lease: Активный lease провайдера.
            request: Параметры навигации.

        Returns:
            Результат навигации ``NavigationResult``; ``final_url`` читается
            из TargetInfo, а при пустом значении — через ``window.location.href``.
        """
        timeout = request.timeout or 30.0
        tab = lease.page
        auto_dialogs = bool(lease.provider_state.get("auto_accept_dialogs", True))
        if tab is None:
            tab = await safe_get_or_open_tab(
                lease.native,
                request.url,
                timeout=timeout,
                auto_accept_dialogs=auto_dialogs,
            )
            lease.page = tab
        else:
            if auto_dialogs:
                await async_enable_auto_dialog_handler(tab, browser=lease.native)
            previous_url = static_url(tab)
            await asyncio.wait_for(tab.get(request.url), timeout=timeout)
            await refresh_target_url(lease.native, tab, previous_url=previous_url)
        wait_exact = await _wait_for_ready_state(tab, request.wait_until, timeout)
        final_url = await current_url(tab) or None
        return NavigationResult(
            requested_url=request.url,
            final_url=final_url,
            wait_until=request.wait_until,
            wait_exact=wait_exact,
        )

    async def new_page(self, lease: AdapterLease) -> Any:
        """Открывает новую вкладку about:blank.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Новая вкладка nodriver.
        """
        tab = await lease.native.get("about:blank", new_tab=True)
        if lease.provider_state.get("auto_accept_dialogs", True) and tab is not None:
            await async_enable_auto_dialog_handler(tab, browser=lease.native)
        return tab

    async def pages(self, lease: AdapterLease) -> tuple[Any, ...]:
        """Возвращает текущие вкладки nodriver.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Кортеж открытых вкладок nodriver.
        """
        return tuple(lease.native.tabs)

    async def apply_profile(
        self,
        lease: AdapterLease,
        profile: BrowserProfile,
        *,
        strict: bool,
    ) -> ProfileApplicationReport:
        """Применяет переносимые данные профиля к основной вкладке.

        Args:
            lease: Активный lease провайдера.
            profile: Профиль браузера.
            strict: Прерывать ли применение при неподдерживаемых полях.

        Returns:
            Отчёт о применении профиля ``ProfileApplicationReport``.
        """
        tab = lease.page if lease.page is not None else _pick_primary_tab(lease.native)
        if tab is None:
            raise RuntimeError("nodriver не предоставил вкладку для применения профиля")
        return await import_nodriver_profile(tab, profile, strict=strict)

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
    ) -> AntidetectApplyReport:
        """Применяет post-launch конфигурацию к основной вкладке.

        Args:
            lease: Активный lease провайдера.
            plan: План антидетекта.

        Returns:
            Отчёт о применении антидетекта ``AntidetectApplyReport``.
        """
        tab = lease.page if lease.page is not None else _pick_primary_tab(lease.native)
        if tab is None:
            raise RuntimeError("nodriver не предоставил вкладку для применения antidetect")
        await plan.config.apply_to_nodriver(tab, strict=True)
        return AntidetectApplyReport(
            state="applied",
            applied=("antidetect",),
            warnings=plan.warnings,
        )

    async def check_connection(self, lease: AdapterLease) -> bool:
        """Пассивно проверяет браузер и отвечающую вкладку.

        Args:
            lease: Активный lease провайдера.

        Returns:
            ``True``, если браузер и вкладка активны.
        """
        if getattr(lease.native, BROWSER_DETACHED_ATTR, False) is True:
            return False
        return check_browser_alive(lease.native) and await ping_browser_tab(
            lease.native,
            raise_on_timeout=True,
        )

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает проверенное состояние и URL основной вкладки.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Снимок состояния провайдера ``ProviderSnapshot``; ``current_url``
            равен ``None``, если адрес прочитать не удалось.
        """
        connected = await self.check_connection(lease)
        tab = lease.page if lease.page is not None else _pick_primary_tab(lease.native)
        url = await current_url(tab) or None
        return ProviderSnapshot(connected=connected, current_url=url)

    async def close(self, lease: AdapterLease) -> None:
        """Освобождает ресурсы lease.

        Args:
            lease: Активный lease провайдера.
        """
        await lease.cleanup()

    async def _open_owned(self, request: SessionOpenRequest) -> AdapterLease:
        config = request.config
        proxy_resources: NodriverProxyResources | None = None
        browser: Any = None

        async def cleanup() -> None:
            try:
                if browser is not None:
                    await _close_browser(browser, timeout=config.close_timeout, strict=True)
            finally:
                if proxy_resources is not None:
                    await proxy_resources.close()

        try:
            if request.proxy is not None:
                proxy_resources = await acquire_nodriver_proxy(request.proxy)
            browser = await launch_nodriver(
                config.antidetect,
                user_data_dir=profile_path(config),
                browser_executable_path=config.browser_executable,
                proxy=None,
                headless=config.headless if config.headless is not None else False,
                browser_args=[*proxy_resources.args, *config.browser_args]
                if proxy_resources
                else list(config.browser_args),
                browser_args_policy=config.browser_args_policy,
                apply_config_to_tab=False,
                sanitize_profile_dir=config.sanitize_profile,
                auto_reattach=False,
                patch_tab_find=True,
                auto_accept_dialogs=config.auto_accept_dialogs,
                register_lifecycle_cleanup=False,
                **config.provider_options,
            )
        except BaseException:
            await rollback_open(request, "provider_open", cleanup)
            raise

        proxy_status = request.proxy_status.model_copy(
            update={"method": proxy_resources.method if proxy_resources else "none"}
        )
        return AdapterLease(
            native=browser,
            page=_pick_primary_tab(browser),
            connection=browser,
            ownership=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
                proxy_resources=proxy_resources is not None,
                profile_directory=config.temporary_profile,
            ),
            endpoint=request.endpoint,
            proxy_status=proxy_status,
            capabilities=self.capabilities(),
            provider_state={
                "profile_dir": profile_path(config),
                "auto_accept_dialogs": config.auto_accept_dialogs,
            },
            cleanup=cleanup,
        )

    async def _open_attached(self, request: SessionOpenRequest) -> AdapterLease:
        config = request.config
        endpoint = request.endpoint
        if endpoint is None:
            raise ValueError("Для nodriver attach требуется CDP endpoint")
        uc = _get_nodriver_module()
        kwargs = dict(config.provider_options)
        kwargs.pop("host", None)
        kwargs.pop("port", None)
        try:
            browser = await uc.start(host=endpoint.host, port=endpoint.port, **kwargs)
        except Exception as exc:
            raise RuntimeError(
                f"Не удалось подключиться к Chromium на {endpoint.host}:{endpoint.port}: {exc}"
            ) from exc

        setattr(browser, _REATTACHED_ATTR, True)
        primary_tab = _pick_primary_tab(browser)
        if config.auto_accept_dialogs and primary_tab is not None:
            await async_enable_auto_dialog_handler(primary_tab, browser=browser)

        async def cleanup() -> None:
            await _close_browser(browser, timeout=config.close_timeout, strict=True)

        return AdapterLease(
            native=browser,
            page=primary_tab,
            connection=browser,
            ownership=ResourceOwnership(transport=True, driver_runtime=True),
            endpoint=endpoint,
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={
                "profile_dir": profile_path(config),
                "auto_accept_dialogs": config.auto_accept_dialogs,
            },
            cleanup=cleanup,
        )


__all__ = ["NodriverAdapter"]
