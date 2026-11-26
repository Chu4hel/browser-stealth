"""Адаптер nodriver для BrowserSession."""

from __future__ import annotations

from typing import Any

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.connection import BROWSER_DETACHED_ATTR
from browser_stealth.env import ensure_local_no_proxy
from browser_stealth.launchers._nodriver_tabs import _pick_primary_tab, safe_get_or_open_tab
from browser_stealth.launchers.nodriver import (
    _REATTACHED_ATTR,
    _close_browser,
    _configure_browser,
    _get_nodriver_module,
    launch_nodriver,
)
from browser_stealth.proxy.adapters import NodriverProxyResources, acquire_nodriver_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import prepare_cdp_request, profile_path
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


class NodriverAdapter:
    """Управляет owned и borrowed nodriver-браузером."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности nodriver."""
        return ProviderCapabilities(
            launch=True,
            attach=True,
            cdp=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
            wait_modes=("load",),
            waits_exact=False,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects."""
        _ = config

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Разрешает режим подключения."""
        return await prepare_cdp_request(config, proxy, self.capabilities())

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Запускает или подключает браузер."""
        ensure_local_no_proxy()
        if request.connection_mode == "attach":
            return await self._open_attached(request)
        return await self._open_owned(request)

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Native route interception для nodriver отсутствует."""
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Native observer для nodriver отсутствует."""
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет безопасную навигацию в основной tab."""
        timeout = request.timeout or 30.0
        tab = await safe_get_or_open_tab(lease.native, request.url, timeout=timeout)
        lease.page = tab
        target = getattr(tab, "target", None)
        final_url = getattr(target, "url", None)
        if not isinstance(final_url, str):
            candidate = getattr(tab, "url", None)
            final_url = candidate if isinstance(candidate, str) else None
        return NavigationResult(
            requested_url=request.url,
            final_url=final_url,
            wait_until=request.wait_until,
            wait_exact=False,
        )

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает кэшированное состояние tab."""
        tab = lease.page or _pick_primary_tab(lease.native)
        target = getattr(tab, "target", None)
        url = getattr(target, "url", None)
        if not isinstance(url, str):
            candidate = getattr(tab, "url", None)
            url = candidate if isinstance(candidate, str) else None
        detached = getattr(lease.native, BROWSER_DETACHED_ATTR, False) is True
        return ProviderSnapshot(connected=not detached, current_url=url)

    async def close(self, lease: AdapterLease) -> None:
        """Освобождает ресурсы lease."""
        await lease.cleanup()

    async def _open_owned(self, request: SessionOpenRequest) -> AdapterLease:
        config = request.config
        proxy_resources: NodriverProxyResources | None = None
        browser: Any = None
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
                apply_config_to_tab=True,
                sanitize_profile_dir=config.sanitize_profile,
                auto_reattach=False,
                patch_tab_find=True,
                register_lifecycle_cleanup=False,
                **config.provider_options,
            )
        except BaseException:
            if browser is not None:
                await _close_browser(browser, timeout=config.close_timeout)
            if proxy_resources is not None:
                await proxy_resources.close()
            raise

        timeout = config.close_timeout

        async def cleanup() -> None:
            await _close_browser(browser, timeout=timeout)
            if proxy_resources is not None:
                await proxy_resources.close()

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
                proxy_resources=proxy_resources is not None,
            ),
            endpoint=request.endpoint,
            proxy_status=proxy_status,
            capabilities=self.capabilities(),
            provider_state={"profile_dir": profile_path(config)},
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
        try:
            if config.configure_attached:
                antidetect = config.antidetect or AntidetectConfig.preset_stealth_nodriver()
                await _configure_browser(
                    browser,
                    antidetect,
                    apply_config_to_tab=True,
                    patch_tab_find=True,
                    reattached=True,
                    register_lifecycle_cleanup=False,
                    cleanup_duplicate_tabs=False,
                )
        except BaseException:
            await _close_browser(browser, timeout=config.close_timeout)
            raise

        async def cleanup() -> None:
            await _close_browser(browser, timeout=config.close_timeout)

        return AdapterLease(
            native=browser,
            page=_pick_primary_tab(browser),
            connection=browser,
            ownership=ResourceOwnership(transport=True),
            endpoint=endpoint,
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={"profile_dir": profile_path(config)},
            cleanup=cleanup,
        )


__all__ = ["NodriverAdapter"]
