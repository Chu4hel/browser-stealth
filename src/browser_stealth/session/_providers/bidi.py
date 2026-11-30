"""Адаптер WebDriver BiDi для BrowserSession."""

from __future__ import annotations

from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.bidi.endpoint import resolve_bidi_endpoint
from browser_stealth.bidi.session import BiDiSession
from browser_stealth.exceptions import (
    BrowserSessionConfigurationError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import inherited_proxy_status, rollback_open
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
    "none": "none",
    "commit": "none",
    "domcontentloaded": "interactive",
    "load": "complete",
}


class BiDiAdapter:
    """Управляет borrowed WebDriver BiDi session."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности BiDi.

        Returns:
            Матрица возможностей провайдера ``ProviderCapabilities``.
        """
        return ProviderCapabilities(
            launch=False,
            attach=True,
            bidi=True,
            persistent_profile=False,
            launch_proxy=False,
            route_interception="top_level",
            wait_modes=tuple(_WAIT_MAP),
            waits_exact=False,
            new_page=True,
            pages=True,
            native=True,
            native_context=False,
            refresh=True,
            profile_data=False,
            antidetect=False,
            rollback=True,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет attach к pre-associated сессии до side effects.

        Args:
            config: Конфигурация браузерной сессии.
        """
        capabilities = self.capabilities()
        if config.mode == "launch":
            raise UnsupportedProviderCapabilityError(
                "BiDi поддерживает только подключение к существующей сессии",
                operation="launch",
                capabilities=capabilities.report(
                    "bidi",
                    "launch",
                    supported=False,
                    required=("launch",),
                ),
            )
        if config.driver is not None and config.endpoint is not None:
            raise BrowserSessionConfigurationError(
                "Укажите либо BiDi endpoint, либо Selenium driver"
            )
        target: str | object = config.driver if config.driver is not None else config.endpoint
        if target is None:
            raise BrowserSessionConfigurationError(
                "Для BiDi требуется endpoint или Selenium driver"
            )
        try:
            endpoint = resolve_bidi_endpoint(target)
        except ValueError as exc:
            raise BrowserSessionConfigurationError(
                "Некорректный BiDi endpoint или Selenium driver"
            ) from exc
        if not endpoint.is_pre_associated:
            raise BrowserSessionConfigurationError(
                "BiDi attach требует pre-associated endpoint /session/{id} или Selenium driver"
            )

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Готовит borrowed protocol session без запуска браузера.

        Args:
            config: Конфигурация браузерной сессии.
            proxy: Конфигурация прокси или ``None``.

        Returns:
            Подготовленный запрос открытия сессии ``SessionOpenRequest``.
        """
        self.validate_config(config)
        target: str | object = config.driver if config.driver is not None else config.endpoint
        if target is None:
            raise BrowserSessionConfigurationError("BiDi target не указан")
        status = inherited_proxy_status(proxy)
        return SessionOpenRequest(
            config=config,
            connection_mode="attach",
            ownership_intent=ResourceOwnership(transport=True),
            proxy=proxy,
            proxy_status=status,
            warnings=status.warnings,
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Подключает borrowed BiDiSession и выполняет startup rollback.

        Args:
            request: Подготовленный запрос открытия сессии.

        Returns:
            Активный lease ресурсов провайдера ``AdapterLease``.
        """
        self.validate_config(request.config)
        target: str | object = (
            request.config.driver if request.config.driver is not None else request.config.endpoint
        )
        if target is None:
            raise BrowserSessionConfigurationError("BiDi target не указан")
        session = BiDiSession(target, auto_create_session=False)

        async def cleanup() -> None:
            await session.close()

        try:
            await session.start()
        except BaseException:
            await rollback_open(request, "provider_open", cleanup)
            raise

        return AdapterLease(
            native=session,
            connection=session,
            ownership=ResourceOwnership(transport=True),
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={"owns_session": False},
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Native route interception для BiDi отсутствует.

        Args:
            lease: Активный lease провайдера.
            guard: Обработчик проверки маршрутов.
        """
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Core observer покрывает lifecycle BiDi.

        Args:
            lease: Активный lease провайдера.
            observer: Наблюдатель событий сессии.
        """
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет browsingContext.navigate.

        Args:
            lease: Активный lease провайдера.
            request: Параметры навигации.

        Returns:
            Результат навигации ``NavigationResult``.
        """
        session: BiDiSession = lease.native
        owns_session = bool(lease.provider_state.get("owns_session"))
        if not owns_session and session.active_context_id is None:
            raise BrowserSessionConfigurationError(
                "Borrowed BiDi session не имеет top-level context; новая вкладка не создаётся"
            )
        result = await session.navigate(request.url, wait=_WAIT_MAP[request.wait_until])
        final_url = result.get("url")
        return NavigationResult(
            requested_url=request.url,
            final_url=final_url if isinstance(final_url, str) else None,
            wait_until=request.wait_until,
            wait_exact=False,
            target_id=session.active_context_id,
        )

    async def new_page(self, lease: AdapterLease) -> str:
        """Создаёт вкладку и возвращает идентификатор контекста.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Идентификатор созданного контекста верхнего уровня.
        """
        session: BiDiSession = lease.native
        return await session.new_tab()

    async def pages(self, lease: AdapterLease) -> tuple[dict[str, object], ...]:
        """Возвращает контексты верхнего уровня BiDi.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Кортеж описаний контекстов верхнего уровня BiDi.
        """
        session: BiDiSession = lease.native
        return tuple(await session.get_contexts())

    async def apply_profile(
        self,
        lease: AdapterLease,
        profile: BrowserProfile,
        *,
        strict: bool,
    ) -> ProfileApplicationReport:
        """Запрещает импорт профиля до любой мутации браузера.

        Args:
            lease: Активный lease провайдера.
            profile: Профиль браузера.
            strict: Прерывать ли применение при неподдерживаемых полях.

        Returns:
            Отчёт о применении профиля ``ProfileApplicationReport``.
        """
        _ = (lease, profile, strict)
        raise UnsupportedProviderCapabilityError(
            "Провайдер BiDi не поддерживает profile_data",
            operation="profile_data",
            capabilities=self.capabilities().report(
                "bidi",
                "profile_data",
                supported=False,
                required=("profile_data",),
            ),
        )

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
    ) -> AntidetectApplyReport:
        """Возвращает отчёт о неподдерживаемом antidetect без мутации.

        Args:
            lease: Активный lease провайдера.
            plan: План антидетекта.

        Returns:
            Отчёт о пропуске применения антидетекта ``AntidetectApplyReport``.
        """
        _ = (lease, plan)
        return AntidetectApplyReport(
            state="skipped",
            skipped=("antidetect",),
            reason="Провайдер BiDi не поддерживает antidetect",
        )

    async def check_connection(self, lease: AdapterLease) -> bool:
        """Пассивно проверяет состояние WebSocket BiDi.

        Args:
            lease: Активный lease провайдера.

        Returns:
            ``True``, если WebSocket-клиент BiDi подключён.
        """
        session: BiDiSession = lease.native
        return bool(session.client.is_connected)

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает проверенное состояние WebSocket.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Снимок состояния провайдера ``ProviderSnapshot``.
        """
        return ProviderSnapshot(connected=await self.check_connection(lease))

    async def close(self, lease: AdapterLease) -> None:
        """Закрывает только принадлежащий WebSocket borrowed-сессии.

        Args:
            lease: Активный lease провайдера.
        """
        await lease.cleanup()


__all__ = ["BiDiAdapter"]
