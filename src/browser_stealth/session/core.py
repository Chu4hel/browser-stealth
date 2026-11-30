"""Управляемая провайдер-независимая сессия браузера."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Literal, Self, TypeVar
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from pydantic import ValidationError

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.flags import FlagPolicy
from browser_stealth.antidetect.plan import (
    AntidetectApplyReport,
    AntidetectPlan,
    build_antidetect_plan,
)
from browser_stealth.errors import CapabilityOperation, CleanupIssue, SafeCause
from browser_stealth.exceptions import (
    BrowserSessionAntidetectError,
    BrowserSessionClosedError,
    BrowserSessionConfigurationError,
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    BrowserSessionProfileError,
    BrowserSessionTimeoutError,
    BrowserStealthError,
    NavigationDeniedError,
    ProfileLeaseLostError,
    StaleTargetError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.fingerprint.models import FingerprintProfile
from browser_stealth.fs import create_temp_dir, remove_path
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.logging import get_logger
from browser_stealth.profiles._registry_models import ProfileRef
from browser_stealth.profiles.hygiene import is_profile_locked
from browser_stealth.profiles.models import (
    BrowserProfile,
    ProfileApplicationCategory,
    ProfileApplicationItem,
    ProfileApplicationReport,
    _ProfileApplicationError,
    _safe_profile_error,
)
from browser_stealth.profiles.registry import verify_lease_active_sync
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.proxy.parser import parse_proxy
from browser_stealth.redaction import safe_message, safe_url
from browser_stealth.session._common import profile_path
from browser_stealth.session._errors import translate_backend_error
from browser_stealth.session._providers import get_adapter
from browser_stealth.session._resources import Cleanup, CleanupRunner, ResourceScope, once
from browser_stealth.session.hooks import (
    BrowserSessionEvent,
    CleanupContext,
    CleanupHook,
    HookToken,
    Observer,
    RouteDecision,
    RouteGuard,
)
from browser_stealth.session.models import (
    BrowserMode,
    BrowserProvider,
    BrowserSessionConfig,
    BrowserSessionState,
    BrowserSessionStatus,
    NavigationRequest,
    NavigationResult,
    ResourceOwnership,
    WaitUntil,
)
from browser_stealth.session.protocol import (
    AdapterLease,
    BrowserAdapter,
    ProviderSnapshot,
    SessionOpenRequest,
)

logger = get_logger(__name__)

_T = TypeVar("_T")


class BrowserSession:
    """Владеет lifecycle браузера и владеет только своими ресурсами."""

    def __init__(self, config: BrowserSessionConfig) -> None:
        """Создаёт ещё не запущенную сессию."""
        self.config = config
        self._adapter: BrowserAdapter = get_adapter(config.provider)
        self._status = BrowserSessionStatus(
            state="new",
            provider=config.provider,
            requested_mode=config.mode,
            capabilities=self._adapter.capabilities(),
        )
        self._lease: AdapterLease | None = None
        self._lock = asyncio.Lock()
        self._resources = ResourceScope()
        self._cleanup_task: asyncio.Task[None] | None = None
        self._cleanup_errors: list[str] = []
        self._cleanup_issues: list[CleanupIssue] = []
        self._cleanup_timed_out = False
        self._cleanup_complete = True
        self._temporary_profile_path: Path | None = None
        self._antidetect_plan: AntidetectPlan | None = None
        self._route_guards: dict[HookToken, RouteGuard] = {}
        self._observers: dict[HookToken, Observer] = {}
        self._cleanup_hooks: dict[HookToken, CleanupHook] = {}
        self._native_cleanups: dict[HookToken, Cleanup] = {}
        self._hook_counter = 0
        self._event_sequence = 0
        self._startup_error_type: str | None = None
        self._session_id = uuid4().hex
        self._target_registry = SessionTargetRegistry(self._session_id)
        self._target_generation = 0
        self._target_unavailable = False

    @classmethod
    def open(
        cls,
        *,
        provider: BrowserProvider = "nodriver",
        mode: BrowserMode = "auto",
        profile_dir: str | Path | None = None,
        profile_ref: ProfileRef | None = None,
        endpoint: str | CDPEndpoint | None = None,
        proxy: ProxyConfig | str | dict[str, object] | None = None,
        headless: bool | None = None,
        browser_executable: str | Path | None = None,
        browser_args: tuple[str, ...] | list[str] = (),
        browser_args_policy: FlagPolicy | str = FlagPolicy.SANITIZE,
        antidetect: AntidetectConfig | None = None,
        fingerprint: FingerprintProfile | None = None,
        profile_data: BrowserProfile | None = None,
        driver: object | None = None,
        provider_options: dict[str, object] | None = None,
        open_timeout: float = 30.0,
        close_timeout: float = 10.0,
        navigation_timeout: float = 30.0,
        sanitize_profile: bool = True,
        configure_attached: bool = False,
        strict_observers: bool = False,
        temporary_profile: bool = False,
        allow_discovery: bool = True,
    ) -> BrowserSession:
        """Создаёт сессию без side effects.

        Returns:
            Инициализированный экземпляр ``BrowserSession`` до запуска браузера.
        """
        try:
            config = BrowserSessionConfig(
                provider=provider,
                mode=mode,
                profile_dir=profile_dir
                if profile_dir is not None
                else (profile_ref.profile_dir if profile_ref is not None else None),
                profile_ref=profile_ref,
                endpoint=endpoint,
                proxy=proxy,
                headless=headless,
                browser_executable=browser_executable,
                browser_args=tuple(browser_args),
                browser_args_policy=browser_args_policy,
                antidetect=antidetect,
                fingerprint=fingerprint,
                profile_data=profile_data,
                driver=driver,
                provider_options=provider_options or {},
                open_timeout=open_timeout,
                close_timeout=close_timeout,
                navigation_timeout=navigation_timeout,
                sanitize_profile=sanitize_profile,
                configure_attached=configure_attached,
                strict_observers=strict_observers,
                temporary_profile=temporary_profile,
                allow_discovery=allow_discovery,
            )
        except ValidationError as exc:
            raise BrowserSessionConfigurationError(
                "Некорректная конфигурация BrowserSession"
            ) from exc
        return cls(config)

    @property
    def state(self) -> BrowserSessionState:
        """Возвращает текущее состояние."""
        return self._status.state

    @property
    def native(self) -> Any:
        """Возвращает provider-native объект только для ready-сессии."""
        lease = self._require_ready_lease()
        self._ensure_capability("native")
        if lease.native is None:
            raise BrowserSessionError(
                "Провайдер заявил native, но не предоставил объект",
                code="provider_contract_violation",
            )
        return lease.native

    @property
    def context(self) -> Any:
        """Возвращает нативный контекст без создания или закрытия ресурсов."""
        lease = self._require_ready_lease()
        self._ensure_capability("native_context")
        if lease.context is None:
            raise BrowserSessionError(
                "Провайдер заявил native_context, но не предоставил контекст",
                code="provider_contract_violation",
            )
        return lease.context

    async def start(self) -> Self:
        """Открывает сессию и выполняет rollback при любой ошибке запуска.

        Returns:
            Запущенный экземпляр сессии ``self``.
        """
        async with self._lock:
            if self.state == "ready":
                return self
            if self.state in {"closing", "closed", "failed", "disconnected"}:
                raise BrowserSessionClosedError("Сессия терминальна и не может быть запущена")
            if self.state == "opening":
                raise BrowserSessionError("Сессия уже открывается")

            try:
                await self._ensure_profile_lease_valid(close_on_loss=False)
                proxy = self._normalize_proxy()
                plan = self._preflight(proxy)
                self._antidetect_plan = plan
                self._prepare_temporary_profile()
                self._update(state="opening", connected=False, health="unknown")
                await self._emit("opening")
                await asyncio.wait_for(
                    self._start_impl(plan, proxy),
                    timeout=self.config.open_timeout,
                )
            except BaseException as exc:
                error = self._translate(exc, self._startup_operation())
                self._startup_error_type = type(error).__name__
                await self._rollback()
                self._update(
                    state="failed",
                    connected=False,
                    health="disconnected",
                    last_error=self._safe_cause(error, self._startup_operation()),
                    last_error_type=type(error).__name__,
                    last_error_message=safe_message(error),
                    cleanup_errors=tuple(self._cleanup_errors),
                    cleanup_issues=tuple(self._cleanup_issues),
                    cleanup_complete=self._cleanup_complete,
                    possible_resource_leak=not self._cleanup_complete,
                )
                if error is exc:
                    raise
                raise error from exc
            return self

    async def _start_impl(self, plan: AntidetectPlan, proxy: ProxyConfig | None) -> None:
        request = await self._call_adapter(
            "launch" if self.config.mode != "attach" else "attach",
            lambda: self._adapter.prepare(self.config, proxy),
        )
        self._validate_request_mode(request)
        self._validate_ownership_intent(request)
        if (
            request.connection_mode == "launch"
            and proxy is not None
            and not self._adapter.capabilities().launch_proxy
        ):
            raise BrowserSessionConfigurationError(
                f"Провайдер {self.config.provider} не поддерживает proxy при owned launch"
            )
        request = replace(
            request,
            config=request.config.model_copy(update={"antidetect": plan.config}),
            antidetect_plan=plan,
            cleanup_scope=self._resources,
        )
        lease = await self._call_adapter(
            "launch" if request.connection_mode == "launch" else "attach",
            lambda: self._adapter.open(request),
        )
        self._lease = lease
        self._resources.defer("provider", lambda: self._adapter.close(lease))
        self._validate_lease(lease, request)
        self._update(
            connection_mode=request.connection_mode,
            ownership=lease.ownership,
            endpoint=self._safe_endpoint(lease.endpoint),
            proxy=lease.proxy_status,
            profile_dir=self._coerce_profile_dir(lease.provider_state.get("profile_dir")),
            capabilities=lease.capabilities,
            warnings=request.warnings,
        )
        await self._apply_antidetect(lease, plan, request.connection_mode)
        await self._apply_profile(lease, request.connection_mode)
        await self._install_registered_hooks()
        snapshot = await self._call_adapter(
            "refresh",
            lambda: self._adapter.describe(lease),
        )
        if not snapshot.connected:
            raise BrowserSessionDisconnectedError(
                "Провайдер не подтвердил соединение после запуска"
            )
        self._update(
            connected=True,
            health="connected",
            current_url=self._safe_url(snapshot.current_url),
            browser_name=snapshot.browser_name,
            browser_version=snapshot.browser_version,
            warnings=(*request.warnings, *snapshot.warnings),
            state="ready",
        )
        await self._emit("ready")

    async def _ensure_profile_lease_valid(self, *, close_on_loss: bool = True) -> None:
        """Проверяет актуальность аренды profile_ref и закрывает owned-ресурсы при потере."""
        ref = self.config.profile_ref
        if ref is None or ref.registry_db_path is None:
            return
        active = await asyncio.to_thread(
            verify_lease_active_sync,
            ref.registry_db_path,
            profile_id=ref.profile_id,
            lease_token=ref.lease_token,
            fencing_token=ref.fencing_token,
        )
        if not active:
            if close_on_loss and self.state not in {"closing", "closed", "failed"}:
                await self.close()
            raise ProfileLeaseLostError(
                f"Аренда профиля {ref.profile_id!r} утрачена",
                operation="profile_data",
            )

    async def _action_target_snapshot(self) -> Any:
        """Возвращает атомарный снимок активной цели под lock для locators/actions."""
        await self._ensure_profile_lease_valid()

        @dataclass(frozen=True, slots=True)
        class _SessionTargetSnapshot:
            session_id: str
            provider: BrowserProvider
            page: Any
            target_key: str
            generation: int
            registry: SessionTargetRegistry

        async with self._lock:
            if self.state == "disconnected":
                raise BrowserSessionDisconnectedError("Сессия отключена от браузера")
            lease = self._require_ready_lease()
            if self._target_unavailable:
                raise StaleTargetError(
                    "Цель временно недоступна во время навигации", operation="resolve"
                )
            page = lease.page
            if page is None:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не предоставил активную страницу",
                    operation="resolve",
                )
            return _SessionTargetSnapshot(
                session_id=self._session_id,
                provider=self.config.provider,
                page=page,
                target_key=f"{self.config.provider}:{id(page)}",
                generation=self._target_generation,
                registry=self._target_registry,
            )

    async def new_page(self) -> Any:
        """Создаёт новую страницу в готовой сессии.

        Returns:
            Provider-native объект созданной страницы.
        """
        await self._ensure_profile_lease_valid()
        async with self._lock:
            lease = self._require_ready_lease()
            self._ensure_capability("new_page")
            old_page = lease.page
            page = await self._call_adapter("new_page", lambda: self._adapter.new_page(lease))
            lease.page = page
            self._target_generation += 1
            if old_page is not None:
                self._target_registry.invalidate_target(f"{self.config.provider}:{id(old_page)}")
            return page

    async def pages(self) -> tuple[Any, ...]:
        """Возвращает текущие страницы в provider-native представлении.

        Returns:
            Кортеж активных provider-native страниц.
        """
        async with self._lock:
            lease = self._require_ready_lease()
            self._ensure_capability("pages")
            pages = await self._call_adapter("pages", lambda: self._adapter.pages(lease))
            if not isinstance(pages, tuple):
                raise BrowserSessionError(
                    "Адаптер pages() вернул не кортеж",
                    code="provider_contract_violation",
                )
            return pages

    async def goto(
        self,
        url: str,
        *,
        wait_until: WaitUntil = "load",
        timeout: float | None = None,
    ) -> NavigationResult:
        """Выполняет навигацию через route guards и адаптер.

        Args:
            url: Целевой URL для перехода.
            wait_until: Условие завершения ожидания навигации.
            timeout: Таймаут навигации в секундах или ``None`` для значения по умолчанию.

        Returns:
            Результат навигации ``NavigationResult``.
        """
        await self._ensure_profile_lease_valid()
        async with self._lock:
            lease = self._require_ready_lease()
            if wait_until not in lease.capabilities.wait_modes:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не поддерживает wait_until={wait_until}",
                    operation="navigation",
                    capabilities=lease.capabilities.report(
                        self.config.provider,
                        "navigation",
                        supported=False,
                    ),
                )
            request = NavigationRequest(
                url=url,
                wait_until=wait_until,
                timeout=timeout or self.config.navigation_timeout,
            )
            safe_navigation_url = self._safe_url(url)
            await self._emit("navigation_started", url=safe_navigation_url)
            for guard in tuple(self._route_guards.values()):
                decision = await guard(request)
                if not isinstance(decision, RouteDecision):
                    raise BrowserSessionError("Route guard вернул некорректное решение")
                if not decision.allowed:
                    await self._emit(
                        "navigation_denied",
                        url=safe_navigation_url,
                        message=decision.reason,
                    )
                    raise NavigationDeniedError(decision.reason or "Навигация запрещена")
            old_page = lease.page
            self._target_unavailable = True
            self._target_generation += 1
            if old_page is not None:
                self._target_registry.invalidate_target(f"{self.config.provider}:{id(old_page)}")
            try:
                result = await self._call_adapter(
                    "navigation",
                    lambda: self._adapter.goto(lease, request),
                    timeout=request.timeout,
                )
            except BaseException as exc:
                await self._emit(
                    "navigation_failed", url=safe_navigation_url, message=safe_message(exc)
                )
                raise
            finally:
                self._target_unavailable = False
                self._target_generation += 1
            result = result.model_copy(
                update={
                    "requested_url": self._safe_url(result.requested_url),
                    "final_url": self._safe_url(result.final_url),
                }
            )
            self._update(current_url=result.final_url)
            await self._emit("navigation_succeeded", url=result.final_url)
            return result

    async def status(self) -> BrowserSessionStatus:
        """Возвращает кэшированный снимок без сетевого запроса.

        Returns:
            Текущий кэшированный снимок состояния ``BrowserSessionStatus``.
        """
        return self._status

    async def refresh(self) -> BrowserSessionStatus:
        """Явно проверяет соединение и обновляет snapshot без reconnect.

        Returns:
            Обновлённый снимок состояния ``BrowserSessionStatus``.
        """
        async with self._lock:
            if self.state == "disconnected":
                return self._status
            lease = self._require_ready_lease()
            self._ensure_capability("refresh")
            snapshot: ProviderSnapshot | None = None
            try:
                connected = await self._call_adapter(
                    "refresh",
                    lambda: self._adapter.check_connection(lease),
                    timeout=self.config.open_timeout,
                )
                if connected:
                    snapshot = await self._call_adapter(
                        "refresh",
                        lambda: self._adapter.describe(lease),
                        timeout=self.config.open_timeout,
                    )
                    connected = snapshot.connected
            except BrowserSessionTimeoutError as exc:
                self._update(
                    health="unknown",
                    last_error=self._safe_cause(exc, "refresh"),
                    last_error_type=type(exc).__name__,
                    last_error_message=safe_message(exc),
                )
                raise
            except BrowserSessionDisconnectedError as exc:
                self._update(
                    state="disconnected",
                    connected=False,
                    health="disconnected",
                    last_error=self._safe_cause(exc, "refresh"),
                    last_error_type=type(exc).__name__,
                    last_error_message=safe_message(exc),
                )
                raise
            if not connected:
                error = BrowserSessionDisconnectedError("Соединение с браузером потеряно")
                self._update(
                    state="disconnected",
                    connected=False,
                    health="disconnected",
                    last_error=self._safe_cause(error, "refresh"),
                    last_error_type=type(error).__name__,
                    last_error_message=safe_message(error),
                )
            else:
                changes: dict[str, Any] = {
                    "connected": True,
                    "health": "connected",
                    "last_error": None,
                    "last_error_type": None,
                    "last_error_message": None,
                }
                if snapshot is not None:
                    changes.update(
                        current_url=self._safe_url(snapshot.current_url),
                        browser_name=snapshot.browser_name,
                        browser_version=snapshot.browser_version,
                        warnings=tuple(dict.fromkeys((*self._status.warnings, *snapshot.warnings))),
                    )
                self._update(**changes)
            return self._status

    async def detach(self) -> None:
        """Отключает attached-сессию, не завершая внешний браузер."""
        task = await self._begin_terminal("detach")
        if task is not None:
            await self._wait_for_cleanup(task)

    async def close(self) -> None:
        """Терминально и идемпотентно закрывает сессию."""
        task = await self._begin_terminal("close")
        if task is not None:
            await self._wait_for_cleanup(task)

    async def add_route_guard(self, guard: RouteGuard) -> HookToken:
        """Регистрирует async route guard.

        Args:
            guard: Асинхронный обработчик проверки навигационных запросов.

        Returns:
            Токен зарегистрированного перехватчика ``HookToken``.
        """
        self._ensure_hook_state()
        token = self._new_token("route_guard")
        self._route_guards[token] = guard
        if self.state == "ready":
            await self._install_route_guard(token)
        return token

    async def add_observer(self, observer: Observer) -> HookToken:
        """Регистрирует async lifecycle observer.

        Args:
            observer: Наблюдатель событий жизненного цикла сессии.

        Returns:
            Токен зарегистрированного наблюдателя ``HookToken``.
        """
        self._ensure_hook_state()
        token = self._new_token("observer")
        self._observers[token] = observer
        if self.state == "ready":
            await self._install_observer(token)
        return token

    def add_cleanup_hook(self, hook: CleanupHook) -> HookToken:
        """Регистрирует session-scoped cleanup hook.

        Args:
            hook: Обработчик очистки, вызываемый при завершении сессии.

        Returns:
            Токен зарегистрированного обработчика ``HookToken``.
        """
        self._ensure_hook_state()
        token = self._new_token("cleanup")
        self._cleanup_hooks[token] = hook
        return token

    async def remove_hook(self, token: HookToken) -> bool:
        """Удаляет hook и выполняет его native uninstall.

        Args:
            token: Токен ранее зарегистрированного перехватчика или наблюдателя.

        Returns:
            ``True``, если hook был найден и удалён, иначе ``False``.
        """
        removed = False
        if token.kind == "route_guard":
            removed = self._route_guards.pop(token, None) is not None
        elif token.kind == "observer":
            removed = self._observers.pop(token, None) is not None
        else:
            removed = self._cleanup_hooks.pop(token, None) is not None
        cleanup = self._native_cleanups.pop(token, None)
        if cleanup is not None:
            try:
                result = cleanup()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.warning("Ошибка удаления hook: %s", safe_message(exc))
        return removed

    async def __aenter__(self) -> Self:
        """Открывает сессию при входе в контекст."""
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Всегда закрывает сессию, не маскируя исключение контекста."""
        await self.close()

    def _preflight(self, proxy: ProxyConfig | None) -> AntidetectPlan:
        if self.config.profile_ref is not None and self.config.temporary_profile:
            raise BrowserSessionConfigurationError(
                "profile_ref нельзя использовать одновременно с temporary_profile=True"
            )
        if self.config.fingerprint is not None and self.config.antidetect is not None:
            raise BrowserSessionConfigurationError(
                "fingerprint и antidetect нельзя задавать одновременно"
            )
        operation: CapabilityOperation = "attach" if self.config.mode == "attach" else "launch"
        capabilities = self._adapter.capabilities()
        if self.config.mode == "launch":
            report = capabilities.report(
                self.config.provider,
                "launch",
                supported=capabilities.launch,
                required=("launch",),
            )
            if not report.supported:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не поддерживает owned launch",
                    operation="launch",
                    capabilities=report,
                )
        elif self.config.mode == "attach":
            report = capabilities.report(
                self.config.provider,
                "attach",
                supported=capabilities.attach,
                required=("attach",),
            )
            if not report.supported:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не поддерживает attach",
                    operation="attach",
                    capabilities=report,
                )
        if self.config.mode == "launch" and self.config.endpoint is not None:
            raise BrowserSessionConfigurationError("Endpoint несовместим с mode='launch'")
        if self.config.mode == "launch" and self.config.driver is not None:
            raise BrowserSessionConfigurationError("driver несовместим с mode='launch'")
        if self.config.driver is not None and self.config.provider not in {"selenium", "bidi"}:
            raise BrowserSessionConfigurationError(
                "driver поддерживается только провайдерами selenium и bidi"
            )
        if self.config.mode == "launch":
            resolved_profile = profile_path(self.config)
            if (
                resolved_profile is not None
                and resolved_profile.exists()
                and is_profile_locked(resolved_profile)
            ):
                raise BrowserSessionConfigurationError(
                    "Профиль заблокирован; повторный launch запрещён без подтверждённого attach"
                )
        if (
            self.config.provider == "selenium"
            and proxy is not None
            and proxy.has_auth
            and (self.config.mode == "launch" or self.config.driver is None)
        ):
            raise BrowserSessionConfigurationError(
                "Аутентифицированный proxy для owned Selenium требует scoped-механизма"
            )
        try:
            self._adapter.validate_config(self.config)
        except BaseException as exc:
            error = self._translate(exc, operation)
            if error is exc:
                raise
            raise error from exc
        if self.config.profile_data is not None:
            report = capabilities.report(
                self.config.provider,
                "profile_data",
                supported=capabilities.profile_data,
                required=("profile_data",),
            )
            if not report.supported:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не поддерживает profile_data",
                    operation="profile_data",
                    capabilities=report,
                )
        if self.config.fingerprint is not None or self.config.antidetect is not None:
            report = capabilities.report(
                self.config.provider,
                "antidetect",
                supported=capabilities.antidetect,
                required=("antidetect",),
            )
            if not report.supported:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не поддерживает antidetect",
                    operation="antidetect",
                    capabilities=report,
                )
        if self.config.temporary_profile:
            if (
                self.config.mode == "attach"
                or self.config.profile_dir is not None
                or self.config.endpoint is not None
                or self.config.driver is not None
                or not capabilities.launch
                or not capabilities.persistent_profile
            ):
                raise BrowserSessionConfigurationError(
                    "temporary_profile разрешён только для owned launch без пользовательского профиля"
                )
            if proxy is not None and not capabilities.launch_proxy:
                raise UnsupportedProviderCapabilityError(
                    "Провайдер не поддерживает proxy для temporary_profile",
                    operation="launch",
                    capabilities=capabilities.report(
                        self.config.provider,
                        "launch",
                        supported=False,
                        required=("launch_proxy",),
                    ),
                )
        if self.config.mode == "launch" and proxy is not None and not capabilities.launch_proxy:
            raise UnsupportedProviderCapabilityError(
                "Провайдер не поддерживает proxy при owned launch",
                operation="launch",
                capabilities=capabilities.report(
                    self.config.provider,
                    "launch",
                    supported=False,
                    required=("launch_proxy",),
                ),
            )
        plan = build_antidetect_plan(
            fingerprint=self.config.fingerprint,
            antidetect=self.config.antidetect,
            provider=self.config.provider,
        )
        if (
            self.config.profile_data is not None
            and self.config.profile_data.headers.user_agent is not None
            and plan.config.user_agent is not None
            and self.config.profile_data.headers.user_agent != plan.config.user_agent
        ):
            raise BrowserSessionConfigurationError(
                "User-Agent профиля и antidetect/fingerprint конфликтуют"
            )
        return plan

    def _prepare_temporary_profile(self) -> None:
        if not self.config.temporary_profile:
            return
        path = create_temp_dir(prefix="browser-stealth-session-")
        self._temporary_profile_path = path

        async def cleanup() -> None:
            await asyncio.to_thread(remove_path, path, on_locked="raise")

        self._resources.defer("temporary_profile", cleanup)
        self.config = self.config.model_copy(update={"profile_dir": path, "allow_discovery": False})

    async def _apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
        connection_mode: Literal["launch", "attach"],
    ) -> None:
        if connection_mode == "attach" and not self.config.configure_attached:
            report = AntidetectApplyReport(
                state="skipped",
                skipped=("antidetect",),
                reason="Настройки внешнего браузера не изменяются",
                warnings=("Antidetect не применён к attached-сессии",),
            )
        else:
            try:
                report = await self._call_adapter(
                    "antidetect",
                    lambda: self._adapter.apply_antidetect(lease, plan),
                )
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                error = self._translate(exc, "antidetect")
                if isinstance(error, BrowserSessionAntidetectError):
                    raise
                antidetect_error = BrowserSessionAntidetectError(
                    safe_message(error),
                    cause=self._safe_cause(error, "antidetect"),
                    operation="antidetect",
                )
                raise antidetect_error from error
        self._update(antidetect_report=report)
        if report.state == "failed":
            raise BrowserSessionAntidetectError(
                report.reason or "Не удалось применить antidetect",
                operation="antidetect",
            )

    async def _apply_profile(
        self,
        lease: AdapterLease,
        connection_mode: Literal["launch", "attach"],
    ) -> None:
        profile = self.config.profile_data
        if profile is None:
            return
        if connection_mode == "attach" and not self.config.configure_attached:
            categories: tuple[ProfileApplicationCategory, ...] = (
                "cookies",
                "local_storage",
                "session_storage",
                "indexed_db",
                "headers",
                "user_agent",
            )
            report = ProfileApplicationReport(
                provider=self.config.provider,
                items=tuple(
                    ProfileApplicationItem(
                        category=category,
                        status="skipped",
                        reason="Настройки внешнего браузера не изменяются",
                    )
                    for category in categories
                ),
                warnings=("Переносимый профиль не применён к attached-сессии",),
            )
        else:
            try:
                report = await self._call_adapter(
                    "profile_data",
                    lambda: self._adapter.apply_profile(lease, profile, strict=True),
                )
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                error = self._translate(exc, "profile_data")
                if isinstance(error, _ProfileApplicationError):
                    self._update(profile_report=error.report)
                    raise
                if isinstance(error, BrowserSessionProfileError):
                    raise
                profile_error = BrowserSessionProfileError(
                    _safe_profile_error(profile, error),
                    cause=self._safe_cause(error, "profile_data").model_copy(
                        update={"message": _safe_profile_error(profile, error)}
                    ),
                    operation="profile_data",
                )
                raise profile_error from error
        self._update(profile_report=report)
        if any(item.status == "failed" for item in report.items):
            raise BrowserSessionProfileError(
                "Не удалось применить данные профиля",
                operation="profile_data",
            )

    async def _install_registered_hooks(self) -> None:
        for token in tuple(self._route_guards):
            await self._install_route_guard(token)
        for token in tuple(self._observers):
            await self._install_observer(token)

    async def _install_route_guard(self, token: HookToken) -> None:
        if self._lease is None:
            raise BrowserSessionClosedError("Адаптер ещё не создан")
        lease = self._lease
        guard = self._route_guards[token]
        cleanup = await self._adapter.install_route_guard(lease, guard)
        if cleanup is not None:
            self._native_cleanups[token] = once(cleanup)

    async def _install_observer(self, token: HookToken) -> None:
        if self._lease is None:
            raise BrowserSessionClosedError("Адаптер ещё не создан")
        lease = self._lease
        observer = self._observers[token]
        cleanup = await self._adapter.install_observer(lease, observer)
        if cleanup is not None:
            self._native_cleanups[token] = once(cleanup)

    async def _rollback(self) -> None:
        task = asyncio.create_task(self._cleanup_impl("rollback"))
        await self._wait_for_cleanup(task)

    async def _begin_terminal(
        self,
        phase: Literal["close", "detach"],
    ) -> asyncio.Task[None] | None:
        async with self._lock:
            if phase == "detach":
                if self.state == "closed":
                    return None
                if self.state == "failed":
                    raise BrowserSessionClosedError("Сессия завершилась неуспешно")
                if self._status.connection_mode != "attach":
                    raise UnsupportedProviderCapabilityError(
                        "detach доступен только для attached-сессии",
                        operation="detach",
                        capabilities=self._status.capabilities.report(
                            self.config.provider,
                            "detach",
                            supported=False,
                        ),
                    )
            elif self.state in {"closed", "failed"}:
                return None
            if self._cleanup_task is None:
                self._update(state="closing")
                self._cleanup_task = asyncio.create_task(self._close_impl(phase))
            return self._cleanup_task

    async def _close_impl(self, phase: Literal["close", "detach"]) -> None:
        try:
            await self._emit("closing")
        finally:
            try:
                await self._cleanup_impl(phase)
            finally:
                self._update(
                    state="closed",
                    connected=False,
                    health="disconnected",
                    cleanup_errors=tuple(self._cleanup_errors),
                    cleanup_issues=tuple(self._cleanup_issues),
                    cleanup_complete=self._cleanup_complete,
                    possible_resource_leak=not self._cleanup_complete,
                )
                await self._emit("closed")

    async def _cleanup_impl(self, phase: Literal["rollback", "close", "detach"]) -> None:
        runner = CleanupRunner(timeout=self.config.close_timeout)
        self._cleanup_timed_out = False
        self._target_registry.clear()
        try:
            for cleanup in reversed(tuple(self._native_cleanups.values())):
                await runner.run("native_hook", cleanup)
            self._native_cleanups.clear()

            context = CleanupContext(
                phase=phase,
                provider=self.config.provider,
                ownership=self._status.ownership,
                error_type=self._startup_error_type,
            )
            for hook in reversed(tuple(self._cleanup_hooks.values())):
                await runner.run("cleanup_hook", partial(hook, context))
            self._cleanup_hooks.clear()
            await self._resources.cleanup([], runner=runner)
        finally:
            self._cleanup_issues.extend(runner.issues)
            self._cleanup_errors.extend(runner.errors)
            self._cleanup_timed_out = runner.timed_out
            self._cleanup_complete = runner.cleanup_complete
            if not runner.cleanup_complete:
                warning = "Cleanup не завершён полностью; возможна утечка ресурсов"
                self._update(warnings=(*self._status.warnings, warning))

    async def _emit(
        self,
        kind: str,
        *,
        url: str | None = None,
        message: str | None = None,
    ) -> None:
        self._event_sequence += 1
        event = BrowserSessionEvent(
            kind=kind,
            sequence=self._event_sequence,
            state=self.state,
            message=safe_message(message) if message is not None else None,
            url=self._safe_url(url),
        )
        blocking = {"opening", "ready", "navigation_started", "navigation_succeeded"}
        for observer in tuple(self._observers.values()):
            try:
                await observer(event)
            except Exception as exc:
                if self.config.strict_observers and kind in blocking:
                    raise BrowserSessionError(safe_message(exc)) from exc
                logger.warning("Ошибка observer (%s): %s", kind, safe_message(exc))

    def _ensure_hook_state(self) -> None:
        if self.state not in {"new", "ready"}:
            raise BrowserSessionClosedError(
                "Регистрация hooks разрешена только до запуска или в ready"
            )

    def _new_token(
        self,
        kind: Literal["route_guard", "observer", "cleanup"],
    ) -> HookToken:
        self._hook_counter += 1
        return HookToken(value=self._hook_counter, kind=kind)

    def _require_ready_lease(self) -> AdapterLease:
        if self.state != "ready" or self._lease is None:
            raise BrowserSessionClosedError("Сессия не готова к выполнению операции")
        return self._lease

    def _ensure_capability(self, operation: CapabilityOperation) -> None:
        capabilities = self._status.capabilities
        if getattr(capabilities, operation, False) is not True:
            report = capabilities.report(
                self.config.provider,
                operation,
                supported=False,
                required=(operation,),
            )
            raise UnsupportedProviderCapabilityError(
                f"Провайдер {self.config.provider} не поддерживает {operation}",
                operation=operation,
                capabilities=report,
            )

    def _validate_request_mode(self, request: SessionOpenRequest) -> None:
        if self.config.mode == "launch" and request.connection_mode != "launch":
            raise BrowserSessionConfigurationError("Адаптер нарушил семантику mode='launch'")
        if self.config.mode == "attach" and request.connection_mode != "attach":
            raise BrowserSessionConfigurationError("Адаптер нарушил семантику mode='attach'")
        if self.config.temporary_profile and request.connection_mode != "launch":
            raise BrowserSessionConfigurationError("temporary_profile несовместим с attach")

    def _validate_ownership_intent(self, request: SessionOpenRequest) -> None:
        if self.config.temporary_profile and not request.ownership_intent.profile_directory:
            raise BrowserSessionError(
                "Адаптер потерял владение временным профилем",
                code="provider_contract_violation",
            )

    def _validate_lease(self, lease: AdapterLease, request: SessionOpenRequest) -> None:
        for field_name in ResourceOwnership.model_fields:
            intended = getattr(request.ownership_intent, field_name)
            actual = getattr(lease.ownership, field_name)
            if intended != actual:
                raise BrowserSessionError(
                    f"Адаптер нарушил ownership-контракт: {field_name}",
                    code="provider_contract_violation",
                )

    async def _call_adapter(
        self,
        operation: CapabilityOperation,
        callback: Callable[[], Awaitable[_T]],
        *,
        timeout: float | None = None,
    ) -> _T:
        try:
            if timeout is None:
                return await callback()
            return await asyncio.wait_for(callback(), timeout=timeout)
        except BaseException as exc:
            error = self._translate(exc, operation)
            if error is exc:
                raise
            raise error from exc

    def _translate(
        self,
        exc: BaseException,
        operation: CapabilityOperation,
    ) -> BaseException:
        if isinstance(exc, asyncio.CancelledError):
            return exc
        return translate_backend_error(
            exc,
            provider=self.config.provider,
            operation=operation,
        )

    def _safe_cause(
        self,
        exc: BaseException,
        operation: CapabilityOperation,
    ) -> SafeCause:
        if isinstance(exc, BrowserStealthError) and exc.cause is not None:
            return exc.cause
        if isinstance(exc, BrowserStealthError):
            return SafeCause(
                code=exc.code,
                kind=exc.kind,
                retryable=exc.retryable,
                message=exc.message,
                operation=operation,
                error_type=type(exc).__name__,
            )
        return SafeCause(
            code="browser_session_error",
            kind="unknown",
            retryable=False,
            message=f"{type(exc).__name__}: ошибка операции {operation}",
            operation=operation,
            error_type=type(exc).__name__,
        )

    def _normalize_proxy(self) -> ProxyConfig | None:
        if self.config.proxy is None:
            return None
        try:
            return parse_proxy(self.config.proxy)
        except Exception as exc:
            raise BrowserSessionConfigurationError(safe_message(exc)) from exc

    def _startup_operation(self) -> CapabilityOperation:
        return "attach" if self.config.mode == "attach" else "launch"

    @staticmethod
    def _safe_url(url: str | None) -> str | None:
        if url is None:
            return None
        sanitized = safe_url(url)
        try:
            parsed = urlsplit(sanitized)
        except ValueError:
            return sanitized
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))

    @staticmethod
    def _safe_endpoint(endpoint: CDPEndpoint | None) -> CDPEndpoint | None:
        if endpoint is None:
            return None
        return replace(
            endpoint,
            websocket_url=BrowserSession._safe_url(endpoint.websocket_url),
        )

    @staticmethod
    def _coerce_profile_dir(value: object) -> Path | None:
        return Path(value) if isinstance(value, (str, Path)) else None

    def _update(self, **changes: Any) -> None:
        self._status = self._status.model_copy(update=changes)

    @staticmethod
    async def _wait_for_cleanup(task: asyncio.Task[None]) -> None:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        await task


__all__ = ["BrowserSession"]
