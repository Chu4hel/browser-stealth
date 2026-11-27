"""Контракты провайдерных адаптеров BrowserSession."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._resources import Cleanup, ResourceScope
from browser_stealth.session.hooks import Observer, RouteGuard
from browser_stealth.session.models import (
    BrowserSessionConfig,
    ConnectionMode,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ProxyStatus,
    ResourceOwnership,
)


async def _noop_cleanup() -> None:
    return None


@dataclass(frozen=True, slots=True)
class SessionOpenRequest:
    """Подготовленный запрос на открытие сессии."""

    config: BrowserSessionConfig
    connection_mode: ConnectionMode
    ownership_intent: ResourceOwnership
    endpoint: CDPEndpoint | None = None
    proxy: ProxyConfig | None = None
    proxy_status: ProxyStatus = field(default_factory=ProxyStatus)
    antidetect_plan: AntidetectPlan | None = None
    warnings: tuple[str, ...] = ()
    cleanup_scope: ResourceScope | None = field(default=None, repr=False, compare=False)


@dataclass(slots=True)
class AdapterLease:
    """Ресурсы, приобретённые провайдерным адаптером."""

    native: Any
    page: Any = None
    context: Any = None
    connection: Any = None
    ownership: ResourceOwnership = field(default_factory=ResourceOwnership)
    endpoint: CDPEndpoint | None = None
    proxy_status: ProxyStatus = field(default_factory=ProxyStatus)
    capabilities: ProviderCapabilities = field(default_factory=ProviderCapabilities)
    provider_state: dict[str, Any] = field(default_factory=dict)
    cleanup: Callable[[], Awaitable[None]] = field(default=_noop_cleanup)


@dataclass(frozen=True, slots=True)
class ProviderSnapshot:
    """Наблюдаемое состояние провайдера."""

    connected: bool = True
    current_url: str | None = None
    browser_name: str | None = None
    browser_version: str | None = None
    warnings: tuple[str, ...] = ()


class BrowserAdapter(Protocol):
    """Провайдер-независимый контракт браузерного адаптера."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает заявленные возможности."""
        ...

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию без side effects."""
        ...

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Разрешает режим и endpoint перед приобретением ресурсов."""
        ...

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Приобретает ресурсы или полностью откатывает неуспешный запуск."""
        ...

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> Cleanup | None:
        """Устанавливает native guard, если провайдер его поддерживает."""
        ...

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> Cleanup | None:
        """Устанавливает native observer, если провайдер его поддерживает."""
        ...

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет навигацию."""
        ...

    async def new_page(self, lease: AdapterLease) -> Any:
        """Создаёт новую страницу или контекст провайдера."""
        ...

    async def pages(self, lease: AdapterLease) -> tuple[Any, ...]:
        """Возвращает текущие provider-native страницы."""
        ...

    async def apply_profile(
        self,
        lease: AdapterLease,
        profile: BrowserProfile,
        *,
        strict: bool,
    ) -> ProfileApplicationReport:
        """Применяет переносимые данные профиля."""
        ...

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
    ) -> AntidetectApplyReport:
        """Применяет post-launch часть плана антидетекта."""
        ...

    async def check_connection(self, lease: AdapterLease) -> bool:
        """Явно проверяет соединение без reconnect."""
        ...

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает snapshot провайдера."""
        ...

    async def close(self, lease: AdapterLease) -> None:
        """Идемпотентно освобождает ресурсы lease."""
        ...


__all__ = [
    "AdapterLease",
    "BrowserAdapter",
    "ProviderSnapshot",
    "SessionOpenRequest",
]
