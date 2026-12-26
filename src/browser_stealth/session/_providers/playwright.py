"""Адаптер Playwright для BrowserSession."""

from __future__ import annotations

from typing import Any

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.core import apply_antidetect_playwright
from browser_stealth.antidetect.flags import sanitize_browser_args
from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.env import ensure_local_no_proxy
from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.fs import ensure_dir
from browser_stealth.humanize.page.dialogs import enable_auto_dialog_handler
from browser_stealth.launchers._browser_paths import discover_browser_executable
from browser_stealth.logging import get_logger
from browser_stealth.profiles.adapters.playwright import import_playwright_profile
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.adapters import get_playwright_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.redaction import safe_message, safe_url
from browser_stealth.session._common import prepare_cdp_request, profile_path, rollback_open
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

# Ключи provider_options, которые могут обойти санитизацию запуска или
# переопределить управляемые библиотекой поля.

_RESERVED_LAUNCH_OPTIONS = frozenset(
    {
        "args",
        "headless",
        "ignore_default_args",
        "executable_path",
        "proxy",
        "user_data_dir",
    }
)

logger = get_logger(__name__)


class PlaywrightAdapter:
    """Управляет owned и CDP-подключённым Playwright-браузером."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности Playwright.

        Returns:
            Матрица возможностей провайдера ``ProviderCapabilities``.
        """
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
            new_page=True,
            pages=True,
            native=True,
            native_context=True,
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
            raise ValueError("Playwright не использует Selenium driver")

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
        return await prepare_cdp_request(config, proxy, self.capabilities())

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Запускает или подключает Playwright.

        Args:
            request: Подготовленный запрос открытия сессии.

        Returns:
            Активный lease ресурсов провайдера ``AdapterLease``.
        """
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
        owned = request.connection_mode == "launch"

        async def cleanup() -> None:
            try:
                if owned and context is not None:
                    try:
                        await context.close()
                    finally:
                        if browser is not None:
                            await browser.close()
                elif browser is not None:
                    await browser.close()
            finally:
                await playwright.stop()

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
                context_options: dict[str, Any] = {}
                antidetect = request.config.antidetect
                if antidetect is not None:
                    context_options["locale"] = antidetect.locale
                    if antidetect.timezone is not None:
                        context_options["timezone_id"] = antidetect.timezone
                safe_options = {
                    key: value
                    for key, value in request.config.provider_options.items()
                    if key not in _RESERVED_LAUNCH_OPTIONS
                }
                launch_options: dict[str, Any] = {
                    **safe_options,
                    "headless": request.config.headless
                    if request.config.headless is not None
                    else True,
                    "args": self._launch_args(request.config),
                    "ignore_default_args": ["--enable-automation"],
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
                        **{**launch_options, **context_options},
                    )
                    browser = context.browser
                else:
                    browser = await playwright.chromium.launch(**launch_options)
                    context = await browser.new_context(**context_options)
                page = context.pages[0] if context.pages else await context.new_page()
                ownership = ResourceOwnership(
                    browser_process=True,
                    browser_context=True,
                    transport=True,
                    driver_runtime=True,
                    profile_directory=request.config.temporary_profile,
                )
        except BaseException:
            await rollback_open(request, "provider_open", cleanup)
            raise

        proxy_status = request.proxy_status
        if request.connection_mode == "launch":
            proxy_status = proxy_status.model_copy(
                update={"method": "native" if request.proxy is not None else "none"}
            )
        if request.config.auto_accept_dialogs:
            if page is not None:
                enable_auto_dialog_handler(page)
            if context is not None:
                for ctx_page in getattr(context, "pages", ()):
                    enable_auto_dialog_handler(ctx_page)

        return AdapterLease(
            native=browser or context,
            page=page,
            context=context,
            connection=browser,
            ownership=ownership,
            endpoint=request.endpoint,
            proxy_status=proxy_status,
            capabilities=self.capabilities(),
            provider_state={
                "profile_dir": profile_path(request.config),
                "auto_accept_dialogs": request.config.auto_accept_dialogs,
            },
            cleanup=cleanup,
        )

    async def new_page(self, lease: AdapterLease) -> Any:
        """Создаёт новую страницу в текущем контексте.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Созданный объект ``Page`` Playwright.
        """
        page = await self._require_context(lease).new_page()
        if lease.provider_state.get("auto_accept_dialogs", True) and page is not None:
            enable_auto_dialog_handler(page)
        return page

    async def pages(self, lease: AdapterLease) -> tuple[Any, ...]:
        """Возвращает текущие страницы контекста.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Кортеж открытых страниц ``Page`` контекста.
        """
        return tuple(self._require_context(lease).pages)

    async def apply_profile(
        self,
        lease: AdapterLease,
        profile: BrowserProfile,
        *,
        strict: bool,
    ) -> ProfileApplicationReport:
        """Применяет переносимые данные профиля к контексту.

        Args:
            lease: Активный lease провайдера.
            profile: Профиль браузера.
            strict: Прерывать ли применение при неподдерживаемых полях.

        Returns:
            Отчёт о применении профиля ``ProfileApplicationReport``.
        """
        return await import_playwright_profile(
            self._require_context(lease),
            profile,
            strict=strict,
            provider="playwright",
        )

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
    ) -> AntidetectApplyReport:
        """Применяет init script из единого плана антидетекта.

        Args:
            lease: Активный lease провайдера.
            plan: План антидетекта.

        Returns:
            Отчёт о применении антидетекта ``AntidetectApplyReport``.
        """
        await apply_antidetect_playwright(self._require_context(lease), config=plan.config)
        return AntidetectApplyReport(
            state="applied",
            applied=("init_script",),
            warnings=plan.warnings,
        )

    async def check_connection(self, lease: AdapterLease) -> bool:
        """Проверяет браузер и контекст без повторного подключения.

        Args:
            lease: Активный lease провайдера.

        Returns:
            ``True``, если контекст и браузер Playwright активны.
        """
        context = lease.context
        if context is None:
            return False
        browser = lease.connection
        if browser is None and lease.native is not context:
            browser = lease.native
        if browser is None:
            browser = getattr(context, "browser", None)
        if context.is_closed():
            return False
        is_connected = getattr(browser, "is_connected", None)
        if callable(is_connected):
            return bool(is_connected())
        return True

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> Any:
        """Устанавливает native Playwright route.

        Args:
            lease: Активный lease провайдера.
            guard: Обработчик проверки маршрутов.

        Returns:
            Функция отключения маршрутизации или ``None``, если контекст отсутствует.
        """
        if lease.context is None:
            return None

        async def handler(route: Any) -> None:
            try:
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
            except Exception as exc:
                logger.warning(
                    "Ошибка route guard: %s; запрос будет прерван",
                    safe_message(exc),
                )
                try:
                    await route.abort()
                except Exception:
                    pass

        await lease.context.route("**/*", handler)
        return lambda: lease.context.unroute("**/*", handler)

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Core observer уже покрывает lifecycle Playwright.

        Args:
            lease: Активный lease провайдера.
            observer: Наблюдатель событий сессии.
        """
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет Page.goto.

        Args:
            lease: Активный lease провайдера.
            request: Параметры навигации.

        Returns:
            Результат навигации ``NavigationResult``.
        """
        if lease.page is None:
            if lease.context is None or not lease.ownership.browser_context:
                raise RuntimeError("У подключённого браузера нет страницы для навигации")
            lease.page = await lease.context.new_page()
            if lease.provider_state.get("auto_accept_dialogs", True):
                enable_auto_dialog_handler(lease.page)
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
        """Возвращает реальное состояние, безопасный URL и версию браузера.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Снимок состояния провайдера ``ProviderSnapshot``.
        """
        version = getattr(lease.connection or lease.native, "version", None)
        return ProviderSnapshot(
            connected=await self.check_connection(lease),
            current_url=self._safe_page_url(lease.page),
            browser_name="Chromium",
            browser_version=version if isinstance(version, str) else None,
        )

    async def close(self, lease: AdapterLease) -> None:
        """Закрывает owned context или отключает borrowed browser.

        Args:
            lease: Активный lease провайдера.
        """
        await lease.cleanup()

    @staticmethod
    def _require_context(lease: AdapterLease) -> Any:
        """Возвращает контекст или сообщает о нарушении контракта."""
        if lease.context is None:
            raise RuntimeError("Playwright не предоставил BrowserContext")
        return lease.context

    @staticmethod
    def _safe_page_url(page: Any) -> str | None:
        """Безопасно читает URL страницы."""
        if page is None:
            return None
        try:
            url = page.url
        except Exception:
            return None
        return safe_url(url) if isinstance(url, str) else None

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
