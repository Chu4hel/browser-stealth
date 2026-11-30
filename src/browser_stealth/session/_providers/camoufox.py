"""Адаптер Camoufox для BrowserSession."""

from __future__ import annotations

from typing import Any

from browser_stealth.antidetect.core import apply_antidetect_playwright
from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.exceptions import UnsupportedProviderCapabilityError
from browser_stealth.fs import ensure_dir
from browser_stealth.launchers.camoufox import get_async_camoufox_class
from browser_stealth.profiles.adapters.playwright import import_playwright_profile
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.adapters import get_playwright_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.redaction import safe_url
from browser_stealth.session._common import configured_proxy_status, profile_path, rollback_open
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
        """Возвращает возможности Camoufox.

        Returns:
            Матрица возможностей провайдера ``ProviderCapabilities``.
        """
        return ProviderCapabilities(
            launch=True,
            attach=False,
            cdp=False,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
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
        if config.mode == "attach" or config.endpoint is not None or config.driver is not None:
            capabilities = self.capabilities()
            raise UnsupportedProviderCapabilityError(
                "Camoufox поддерживает только owned launch",
                operation="attach",
                capabilities=capabilities.report(
                    "camoufox",
                    "attach",
                    supported=False,
                    required=("attach",),
                ),
            )

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Готовит owned launch.

        Args:
            config: Конфигурация браузерной сессии.
            proxy: Конфигурация прокси или ``None``.

        Returns:
            Подготовленный запрос открытия сессии ``SessionOpenRequest``.
        """
        self.validate_config(config)
        return SessionOpenRequest(
            config=config,
            connection_mode="launch",
            ownership_intent=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
                profile_directory=config.temporary_profile,
            ),
            proxy=proxy,
            proxy_status=configured_proxy_status(proxy, method="native"),
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Вводит AsyncCamoufox в managed lifecycle.

        Args:
            request: Подготовленный запрос открытия сессии.

        Returns:
            Активный lease ресурсов провайдера ``AdapterLease``.
        """
        camoufox_cls = get_async_camoufox_class()
        options = dict(request.config.provider_options)
        options["persistent_context"] = True
        options["headless"] = (
            request.config.headless if request.config.headless is not None else True
        )
        options.setdefault("os", "windows")
        antidetect = request.config.antidetect
        if antidetect is not None:
            options.setdefault("locale", antidetect.locale)
            if antidetect.timezone is not None:
                options.setdefault("timezone_id", antidetect.timezone)
            if antidetect.user_agent is not None:
                options.setdefault("user_agent", antidetect.user_agent)
        profile = profile_path(request.config)
        if profile is not None:
            ensure_dir(profile)
            options["user_data_dir"] = str(profile)
        if request.proxy is not None:
            options["proxy"] = get_playwright_proxy(request.proxy)

        manager = camoufox_cls(**options)

        async def cleanup() -> None:
            await manager.__aexit__(None, None, None)

        try:
            yielded = await manager.__aenter__()
            context = self._resolve_context(yielded)
            page = context.pages[0] if context.pages else await context.new_page()
        except BaseException:
            await rollback_open(request, "provider_open", cleanup)
            raise

        return AdapterLease(
            native=yielded,
            page=page,
            context=context,
            ownership=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
                profile_directory=request.config.temporary_profile,
            ),
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={"profile_dir": profile},
            cleanup=cleanup,
        )

    async def new_page(self, lease: AdapterLease) -> Any:
        """Создаёт новую страницу в текущем контексте.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Созданная страница Playwright-совместимого контекста Camoufox.
        """
        return await self._require_context(lease).new_page()

    async def pages(self, lease: AdapterLease) -> tuple[Any, ...]:
        """Возвращает текущие страницы контекста.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Кортеж открытых страниц контекста Camoufox.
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
            provider="camoufox",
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
        """Пассивно проверяет состояние без повторного подключения.

        Args:
            lease: Активный lease провайдера.

        Returns:
            ``True``, если контекст и браузер Camoufox активны.
        """
        context = lease.context
        if context is None:
            return False
        if context.is_closed():
            return False
        browser = getattr(context, "browser", None)
        is_connected = getattr(browser, "is_connected", None)
        if callable(is_connected):
            return bool(is_connected())
        page = lease.page
        return page is None or not page.is_closed()

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Core route guard выполняется до навигации.

        Args:
            lease: Активный lease провайдера.
            guard: Обработчик проверки маршрутов.
        """
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Core observer покрывает lifecycle Camoufox.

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
        """Возвращает реальное состояние, безопасный URL и версию браузера.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Снимок состояния провайдера ``ProviderSnapshot``.
        """
        browser = getattr(lease.context, "browser", None)
        version = getattr(browser, "version", None)
        return ProviderSnapshot(
            connected=await self.check_connection(lease),
            current_url=self._safe_page_url(lease.page),
            browser_name="Firefox",
            browser_version=version if isinstance(version, str) else None,
        )

    async def close(self, lease: AdapterLease) -> None:
        """Завершает AsyncCamoufox ровно один раз.

        Args:
            lease: Активный lease провайдера.
        """
        await lease.cleanup()

    @staticmethod
    def _require_context(lease: AdapterLease) -> Any:
        """Возвращает контекст или сообщает о нарушении контракта."""
        if lease.context is None:
            raise RuntimeError("Camoufox не предоставил BrowserContext")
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
