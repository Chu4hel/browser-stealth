"""Адаптер WebDriver BiDi для BrowserSession."""

from __future__ import annotations

from browser_stealth.bidi.endpoint import resolve_bidi_endpoint
from browser_stealth.bidi.session import BiDiSession
from browser_stealth.exceptions import BrowserSessionConfigurationError
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import inherited_proxy_status
from browser_stealth.session.hooks import Observer, RouteGuard
from browser_stealth.session.models import (
    BrowserSessionConfig,
    ConnectionMode,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ProxyStatus,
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
    """Управляет owned и borrowed WebDriver BiDi session."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности BiDi."""
        return ProviderCapabilities(
            launch=True,
            attach=True,
            bidi=True,
            route_interception="top_level",
            wait_modes=tuple(_WAIT_MAP),
            waits_exact=False,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects."""
        if config.driver is not None and config.endpoint is not None:
            raise BrowserSessionConfigurationError(
                "Укажите либо BiDi endpoint, либо Selenium driver"
            )
        if config.driver is None and config.endpoint is None:
            raise BrowserSessionConfigurationError(
                "Для BiDi требуется endpoint или Selenium driver"
            )

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Разрешает owned/borrowed protocol session."""
        target: str | object = config.driver if config.driver is not None else config.endpoint
        if target is None:
            raise BrowserSessionConfigurationError("BiDi target не указан")
        endpoint = resolve_bidi_endpoint(target)

        connection_mode: ConnectionMode
        if config.driver is not None:
            connection_mode = "attach"
        elif config.mode == "launch":
            if endpoint.is_pre_associated:
                raise BrowserSessionConfigurationError(
                    "BiDi launch требует непривязанный endpoint /session"
                )
            connection_mode = "launch"
        elif config.mode == "attach":
            if not endpoint.is_pre_associated:
                raise BrowserSessionConfigurationError(
                    "BiDi attach требует pre-associated endpoint /session/{id}"
                )
            connection_mode = "attach"
        else:
            connection_mode = "attach" if endpoint.is_pre_associated else "launch"

        owned = connection_mode == "launch"
        return SessionOpenRequest(
            config=config,
            connection_mode=connection_mode,
            ownership_intent=ResourceOwnership(
                protocol_session=owned,
                transport=True,
            ),
            proxy=proxy,
            proxy_status=(
                ProxyStatus(source="none", configured_applied=False, method="none")
                if owned
                else inherited_proxy_status(proxy)
            ),
            warnings=() if owned else inherited_proxy_status(proxy).warnings,
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Подключает BiDiSession и выполняет его startup rollback."""
        target: str | object = request.config.driver or request.config.endpoint
        if target is None:
            raise BrowserSessionConfigurationError("BiDi target не указан")
        owned = request.connection_mode == "launch"
        session = BiDiSession(target, auto_create_session=owned)
        try:
            await session.start()
        except BaseException:
            await session.close()
            raise

        async def cleanup() -> None:
            await session.close()

        return AdapterLease(
            native=session,
            connection=session,
            ownership=ResourceOwnership(protocol_session=owned, transport=True),
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={"owns_session": owned},
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Native route interception для BiDi отсутствует."""
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Core observer покрывает lifecycle BiDi."""
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет browsingContext.navigate."""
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

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает состояние WebSocket."""
        session: BiDiSession = lease.native
        return ProviderSnapshot(connected=session.client.is_connected)

    async def close(self, lease: AdapterLease) -> None:
        """Завершает owned session или закрывает borrowed WebSocket."""
        await lease.cleanup()


__all__ = ["BiDiAdapter"]
