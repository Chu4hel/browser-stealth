"""Модели управляемой браузерной сессии."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.flags import FlagPolicy
from browser_stealth.antidetect.plan import AntidetectApplyReport
from browser_stealth.errors import CapabilityOperation, CapabilityReport, CleanupIssue, SafeCause
from browser_stealth.fingerprint.models import FingerprintProfile
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.profiles._registry_models import ProfileRef
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.redaction import safe_url

BrowserProvider = Literal["nodriver", "playwright", "selenium", "camoufox", "bidi"]
BrowserMode = Literal["launch", "attach", "auto"]
ConnectionMode = Literal["launch", "attach"]
BrowserSessionState = Literal[
    "new", "opening", "ready", "disconnected", "closing", "closed", "failed"
]
WaitUntil = Literal["none", "commit", "domcontentloaded", "load", "network_idle"]
ProxySource = Literal["none", "configured", "inherited", "unknown"]
RouteInterception = Literal["none", "top_level", "request"]


class ProxySummary(BaseModel):
    """Несекретное описание proxy."""

    model_config = ConfigDict(frozen=True)

    protocol: str
    host: str
    port: int
    has_auth: bool = False


class ProxyStatus(BaseModel):
    """Состояние proxy сессии без credentials."""

    model_config = ConfigDict(frozen=True)

    source: ProxySource = "unknown"
    requested: ProxySummary | None = None
    effective: ProxySummary | None = None
    configured_applied: bool | None = None
    inherited: bool = False
    verified: bool = False
    method: str = "unknown"
    warnings: tuple[str, ...] = ()


class ResourceOwnership(BaseModel):
    """Гранулярное владение ресурсами сессии."""

    model_config = ConfigDict(frozen=True)

    browser_process: bool = False
    browser_context: bool = False
    protocol_session: bool = False
    transport: bool = False
    driver_runtime: bool = False
    profile_directory: bool = False
    proxy_resources: bool = False


class ProviderCapabilities(BaseModel):
    """Заявленные возможности провайдера."""

    model_config = ConfigDict(frozen=True)

    launch: bool = False
    attach: bool = False
    cdp: bool = False
    bidi: bool = False
    persistent_profile: bool = False
    launch_proxy: bool = False
    route_interception: RouteInterception = "none"
    native_observer: bool = False
    wait_modes: tuple[WaitUntil, ...] = ("load",)
    waits_exact: bool = False
    new_page: bool = False
    pages: bool = False
    native: bool = False
    native_context: bool = False
    refresh: bool = False
    profile_data: bool = False
    antidetect: bool = False
    rollback: bool = False

    def report(
        self,
        provider: str,
        operation: CapabilityOperation,
        *,
        supported: bool,
        required: tuple[str, ...] = (),
    ) -> CapabilityReport:
        """Строит отчёт без дублирования матрицы возможностей.

        Args:
            provider: Имя провайдера браузера.
            operation: Проверяемая операция.
            supported: Базовый флаг поддержки операции провайдером.
            required: Кортеж обязательных флагов возможностей.

        Returns:
            Отчёт о поддержке операции ``CapabilityReport``.
        """
        missing = tuple(name for name in required if getattr(self, name, False) is not True)
        return CapabilityReport(
            provider=provider,
            operation=operation,
            supported=supported and not missing,
            required=required,
            missing=missing,
        )


class BrowserSessionStatus(BaseModel):
    """Кэшированный снимок состояния сессии."""

    model_config = ConfigDict(frozen=True)

    state: BrowserSessionState = "new"
    provider: BrowserProvider = "nodriver"
    requested_mode: BrowserMode = "auto"
    connection_mode: ConnectionMode | None = None
    ownership: ResourceOwnership | None = None
    connected: bool = False
    health: Literal["connected", "disconnected", "unknown"] = "unknown"
    profile_dir: Path | None = None
    endpoint: CDPEndpoint | None = None
    proxy: ProxyStatus = Field(default_factory=ProxyStatus)
    capabilities: ProviderCapabilities = Field(default_factory=ProviderCapabilities)
    current_url: str | None = Field(default=None, repr=False)
    browser_name: str | None = None
    browser_version: str | None = None
    warnings: tuple[str, ...] = ()
    cleanup_errors: tuple[str, ...] = ()
    cleanup_complete: bool = True
    cleanup_issues: tuple[CleanupIssue, ...] = ()
    possible_resource_leak: bool = False
    profile_report: ProfileApplicationReport | None = None
    antidetect_report: AntidetectApplyReport | None = None
    last_error: SafeCause | None = None
    last_error_type: str | None = None
    last_error_message: str | None = None


class BrowserSessionConfig(BaseModel):
    """Валидированная конфигурация BrowserSession."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        arbitrary_types_allowed=True,
    )

    provider: BrowserProvider = "nodriver"
    mode: BrowserMode = "auto"
    profile_dir: str | Path | None = None
    profile_ref: ProfileRef | None = None
    endpoint: str | CDPEndpoint | None = Field(default=None, repr=False)
    proxy: ProxyConfig | str | dict[str, object] | None = Field(default=None, repr=False)
    headless: bool | None = None
    browser_executable: str | Path | None = None
    browser_args: tuple[str, ...] = ()
    browser_args_policy: FlagPolicy | str = FlagPolicy.SANITIZE
    antidetect: AntidetectConfig | None = None
    fingerprint: FingerprintProfile | None = Field(default=None, repr=False)
    profile_data: BrowserProfile | None = Field(default=None, repr=False)
    temporary_profile: bool = False
    allow_discovery: bool = True
    driver: object | None = Field(default=None, repr=False)
    provider_options: dict[str, object] = Field(default_factory=dict, repr=False)
    open_timeout: float = Field(default=30.0, gt=0)
    close_timeout: float = Field(default=10.0, gt=0)
    navigation_timeout: float = Field(default=30.0, gt=0)
    sanitize_profile: bool = True
    configure_attached: bool = False
    strict_observers: bool = False
    auto_accept_dialogs: bool = True


class NavigationRequest(BaseModel):
    """Запрос навигации для guard и адаптера."""

    model_config = ConfigDict(frozen=True)

    url: str = Field(repr=False)
    wait_until: WaitUntil = "load"
    timeout: float | None = Field(default=None, gt=0)
    method: str = "GET"
    resource_type: str = "document"


class NavigationResult(BaseModel):
    """Нормализованный результат навигации.

    ``final_url`` — фактический адрес вкладки после навигации: провайдер берёт
    его из TargetInfo/Page.url, а при пустом устаревшем значении дочитывает
    ``window.location.href``. Пустая строка не возвращается, при неудаче — ``None``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    requested_url: str = Field(repr=False)
    final_url: str | None = Field(default=None, repr=False)
    http_status: int | None = None
    wait_until: WaitUntil = "load"
    wait_exact: bool = False
    target_id: str | None = None

    @field_validator("requested_url")
    @classmethod
    def _sanitize_requested_url(cls, value: str) -> str:
        return safe_url(value)

    @field_validator("final_url")
    @classmethod
    def _sanitize_final_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return safe_url(value)


__all__ = [
    "BrowserMode",
    "BrowserProvider",
    "BrowserSessionConfig",
    "BrowserSessionState",
    "BrowserSessionStatus",
    "CDPEndpoint",
    "ConnectionMode",
    "NavigationRequest",
    "NavigationResult",
    "ProviderCapabilities",
    "ProxySource",
    "ProxyStatus",
    "ProxySummary",
    "ResourceOwnership",
    "RouteInterception",
    "WaitUntil",
]
