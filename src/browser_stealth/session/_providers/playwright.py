"""Адаптер Playwright для BrowserSession."""

from __future__ import annotations

from typing import Any

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.core import apply_antidetect_playwright
from browser_stealth.antidetect.flags import sanitize_browser_args
from browser_stealth.env import ensure_local_no_proxy
from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.fs import ensure_dir
from browser_stealth.launchers._browser_paths import discover_browser_executable
from browser_stealth.proxy.adapters import get_playwright_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import prepare_cdp_request, profile_path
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


class PlaywrightAdapter:
    """Управляет owned и CDP-подключённым Playwright-браузером."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности Playwright."""
        return ProviderCapabilities(
            launch=True,
            attach=True,
            cdp=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="request",
            native_observer=False,
            wait_modes=tuple(_WAIT_MAP),
            waits_exact=True,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects."""
        if config.driver is not None:
            raise ValueError("Playwright не использует Selenium driver")

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Разрешает режим подключения."""
        return await prepare_cdp_request(config, proxy, self.capabilities())

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Запускает или подключает Playwright."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise OptionalDependencyError(
                "Для Playwright установите browser-stealth[playwright]",
                dependency="playwright",
                hint='pip install "browser-stealth[playwright]"',
            ) from exc

        ensure_local_no_proxy()
        playwright = await async_playwright().start()
        context: Any = None
        browser: Any = None
        ownership = ResourceOwnership()
        try:
            if request.connection_mode == "attach":
                endpoint = request.endpoint
                if endpoint is None:
                    raise ValueError("Для Playwright attach требуется CDP endpoint")
                browser = await playwright.chromium.connect_over_cdp(
                    endpoint.url,
                    no_defaults=True,
                )
                if not browser.contexts:
                    raise RuntimeError("CDP-браузер не предоставил контекст вкладок")
                context = browser.contexts[0]
                pages = list(context.pages)
                page = pages[0] if pages else None
                if page is None and request.config.configure_attached:
                    page = await context.new_page()
                ownership = ResourceOwnership(transport=True, driver_runtime=True)
            else:
                profile = profile_path(request.config)
                launch_options: dict[str, Any] = {
                    "headless": request.config.headless
                    if request.config.headless is not None
                    else True,
                    "args": self._launch_args(request.config),
                    "ignore_default_args": ["--enable-automation"],
                    **request.config.provider_options,
                }
                if request.proxy is not None:
                    launch_options["proxy"] = get_playwright_proxy(request.proxy)
                executable = request.config.browser_executable or discover_browser_executable()
                if executable is not None:
                    launch_options["executable_path"] = str(executable)
                if profile is not None:
                    ensure_dir(profile)
                    context = await playwright.chromium.launch_persistent_context(
                        user_data_dir=str(profile),
                        **launch_options,
                    )
                    browser = context.browser
                else:
                    browser = await playwright.chromium.launch(**launch_options)
                    context = await browser.new_context()
                page = context.pages[0] if context.pages else await context.new_page()
                ownership = ResourceOwnership(
                    browser_process=True,
                    browser_context=True,
                    transport=True,
                    driver_runtime=True,
                )

            if request.connection_mode == "launch" or request.config.configure_attached:
                antidetect = request.config.antidetect or AntidetectConfig.preset_minimal()
                await apply_antidetect_playwright(context, config=antidetect)
        except BaseException:
            try:
                if context is not None and ownership.browser_context:
                    await context.close()
                elif browser is not None:
                    await browser.close()
            finally:
                await playwright.stop()
            raise

        async def cleanup() -> None:
            try:
                if context is not None and ownership.browser_context:
                    await context.close()
                elif browser is not None:
                    await browser.close()
            finally:
                await playwright.stop()

        proxy_status = request.proxy_status
        if request.connection_mode == "launch":
            proxy_status = proxy_status.model_copy(
                update={"method": "native" if request.proxy is not None else "none"}
            )
        return AdapterLease(
            native=browser or context,
            page=page,
            context=context,
            connection=browser,
            ownership=ownership,
            endpoint=request.endpoint,
            proxy_status=proxy_status,
            capabilities=self.capabilities(),
            provider_state={"profile_dir": profile_path(request.config)},
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> Any:
        """Устанавливает native Playwright route."""
        if lease.context is None:
            return None

        async def handler(route: Any) -> None:
            request = NavigationRequest(
                url=route.request.url,
                method=route.request.method,
                resource_type=route.request.resource_type,
            )
            decision = await guard(request)
            if decision.allowed:
                await route.continue_()
            else:
                await route.abort()

        await lease.context.route("**/*", handler)
        return lambda: lease.context.unroute("**/*", handler)

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Core observer уже покрывает lifecycle Playwright."""
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет Page.goto."""
        if lease.page is None:
            if lease.context is None or not lease.ownership.browser_context:
                raise RuntimeError("У подключённого браузера нет страницы для навигации")
            lease.page = await lease.context.new_page()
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
        version = lease.native.version if lease.native is not None else None
        return ProviderSnapshot(
            connected=True,
            current_url=lease.page.url if lease.page is not None else None,
            browser_name="Chromium",
            browser_version=version,
        )

    async def close(self, lease: AdapterLease) -> None:
        """Закрывает owned context или отключает borrowed browser."""
        await lease.cleanup()

    def _launch_args(self, config: BrowserSessionConfig) -> list[str]:
        """Собирает и санитизирует аргументы Chromium."""
        args = [*get_browser_launch_args(), *config.browser_args]
        if (
            config.antidetect is not None
            and config.antidetect.user_agent
            and not any(arg.startswith("--user-agent=") for arg in args)
        ):
            args.append(f"--user-agent={config.antidetect.user_agent}")
        return sanitize_browser_args(args, policy=config.browser_args_policy)


__all__ = ["PlaywrightAdapter"]
