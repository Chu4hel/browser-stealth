"""Адаптер Camoufox для BrowserSession."""

from __future__ import annotations

from typing import Any

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.core import apply_antidetect_playwright
from browser_stealth.exceptions import BrowserSessionConfigurationError
from browser_stealth.fs import ensure_dir
from browser_stealth.launchers.camoufox import get_async_camoufox_class
from browser_stealth.proxy.adapters import get_playwright_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import configured_proxy_status, profile_path
from browser_stealth.session.hooks import Observer, RouteGuard
from browser_stealth.session.models import (
    BrowserSessionConfig,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ResourceOwnership,
    WaitUntil,
)
from browser_stealth.session.protocol import (
    AdapterLease,
    ProviderSnapshot,
    SessionOpenRequest,
)

_WAIT_MAP: dict[WaitUntil, str] = {
    "none": "commit",
    "commit": "commit",
    "domcontentloaded": "domcontentloaded",
    "load": "load",
    "network_idle": "networkidle",
}


class CamoufoxAdapter:
    """Управляет owned Camoufox persistent context."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности Camoufox."""
        return ProviderCapabilities(
            launch=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
            wait_modes=tuple(_WAIT_MAP),
            waits_exact=True,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects."""
        if config.mode != "launch":
            raise BrowserSessionConfigurationError("Camoufox поддерживает только mode='launch'")
        if config.endpoint is not None or config.driver is not None:
            raise BrowserSessionConfigurationError(
                "Camoufox не поддерживает attach endpoint/driver"
            )

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Готовит owned launch."""
        self.validate_config(config)
        return SessionOpenRequest(
            config=config,
            connection_mode="launch",
            ownership_intent=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
            ),
            proxy=proxy,
            proxy_status=configured_proxy_status(proxy, method="native"),
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Вводит AsyncCamoufox в managed lifecycle."""
        camoufox_cls = get_async_camoufox_class()
        options = dict(request.config.provider_options)
        options["persistent_context"] = True
        options["headless"] = (
            request.config.headless if request.config.headless is not None else True
        )
        options.setdefault("os", "windows")
        profile = profile_path(request.config)
        if profile is not None:
            ensure_dir(profile)
            options["user_data_dir"] = str(profile)
        if request.proxy is not None:
            options["proxy"] = get_playwright_proxy(request.proxy)

        manager = camoufox_cls(**options)
        try:
            yielded = await manager.__aenter__()
            context = self._resolve_context(yielded)
            page = context.pages[0] if context.pages else await context.new_page()
            antidetect = request.config.antidetect or AntidetectConfig.preset_minimal()
            await apply_antidetect_playwright(context, config=antidetect)
        except BaseException:
            try:
                await manager.__aexit__(None, None, None)
            except Exception:
                pass
            raise

        async def cleanup() -> None:
            await manager.__aexit__(None, None, None)

        return AdapterLease(
            native=yielded,
            page=page,
            context=context,
            ownership=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
            ),
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={"profile_dir": profile},
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Core route guard выполняется до навигации."""
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Core observer покрывает lifecycle Camoufox."""
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет Page.goto."""
        if lease.page is None:
            raise RuntimeError("Camoufox context не предоставил страницу")
        response = await lease.page.goto(
            request.url,
            wait_until=_WAIT_MAP[request.wait_until],
            timeout=int((request.timeout or 30.0) * 1000),
        )
        return NavigationResult(
            requested_url=request.url,
            final_url=lease.page.url,
            http_status=response.status if response is not None else None,
            wait_until=request.wait_until,
            wait_exact=True,
        )

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает текущий URL и версию браузера."""
        browser = getattr(lease.context, "browser", None)
        version = browser.version if browser is not None else None
        return ProviderSnapshot(
            connected=True,
            current_url=lease.page.url if lease.page is not None else None,
            browser_name="Firefox",
            browser_version=version,
        )

    async def close(self, lease: AdapterLease) -> None:
        """Завершает AsyncCamoufox ровно один раз."""
        await lease.cleanup()

    @staticmethod
    def _resolve_context(yielded: Any) -> Any:
        """Определяет BrowserContext независимо от варианта yield Camoufox."""
        if hasattr(yielded, "pages"):
            return yielded
        contexts = getattr(yielded, "contexts", None)
        if isinstance(contexts, list) and contexts:
            return contexts[0]
        raise RuntimeError("Camoufox не предоставил BrowserContext")


__all__ = ["CamoufoxAdapter"]
