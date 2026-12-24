"""Управляемая провайдер-независимая сессия браузера."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, Self, TypeVar
from uuid import uuid4

from pydantic import ValidationError

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.flags import FlagPolicy
from browser_stealth.antidetect.plan import AntidetectPlan, build_antidetect_plan
from browser_stealth.errors import CapabilityOperation, CleanupIssue
from browser_stealth.exceptions import (
    BrowserSessionClosedError,
    BrowserSessionConfigurationError,
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    StaleTargetError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.fingerprint.models import FingerprintProfile
from browser_stealth.fs import create_temp_dir, remove_path
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.profiles._registry_models import ProfileRef
from browser_stealth.profiles.hygiene import is_profile_locked
from browser_stealth.profiles.models import BrowserProfile
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.redaction import safe_message
from browser_stealth.session._apply import apply_session_configuration
from browser_stealth.session._errors import translate_backend_error
from browser_stealth.session._helpers import (
    SessionTargetSnapshot,
    build_safe_cause,
    ensure_profile_lease_active,
    prepare_temporary_profile_dir,
    safe_cdp_endpoint,
    safe_session_url,
    wait_for_cleanup,
)
from browser_stealth.session._hooks_manager import SessionHooksManager
from browser_stealth.session._operations import execute_navigation, refresh_session_status
from browser_stealth.session._preflight import (
    ensure_capability,
    normalize_proxy,
    preflight_session_config,
    validate_lease,
    validate_ownership_intent,
    validate_request_mode,
)
from browser_stealth.session._providers import get_adapter
from browser_stealth.session._resources import CleanupRunner, ResourceScope
from browser_stealth.session.hooks import (
    CleanupContext,
    CleanupHook,
    HookToken,
    Observer,
    RouteGuard,
)
from browser_stealth.session.models import (
    BrowserMode,
    BrowserProvider,
    BrowserSessionConfig,
    BrowserSessionState,
    BrowserSessionStatus,
    NavigationResult,
    WaitUntil,
)
from browser_stealth.session.protocol import AdapterLease, BrowserAdapter

_T = TypeVar("_T")


class BrowserSession:
    """Владеет lifecycle браузера и владеет только своими ресурсами."""

    def __init__(self, config: BrowserSessionConfig) -> None:
        """Создаёт ещё не запущенную сессию.

        Args:
            config: Провайдер-независимая конфигурация сессии.
        """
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
        self._hooks = SessionHooksManager()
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
        ensure_capability(self._status.capabilities, self.config.provider, "native")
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
        ensure_capability(self._status.capabilities, self.config.provider, "native_context")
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
                await self._ensure_profile_lease_valid(
                    close_on_loss=False,
                    operation=self._startup_operation(),
                )
                proxy = normalize_proxy(self.config)
                plan = preflight_session_config(
                    self.config,
                    self._adapter,
                    proxy,
                    self._translate,
                    is_locked_fn=is_profile_locked,
                    build_plan_fn=build_antidetect_plan,
                )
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
                    last_error=build_safe_cause(error, self._startup_operation()),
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
        validate_request_mode(self.config, request)
        validate_ownership_intent(self.config, request)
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
        validate_lease(lease, request)
        self._update(
            connection_mode=request.connection_mode,
            ownership=lease.ownership,
            endpoint=self._safe_endpoint(lease.endpoint),
            proxy=lease.proxy_status,
            profile_dir=self._coerce_profile_dir(lease.provider_state.get("profile_dir")),
            capabilities=lease.capabilities,
            warnings=request.warnings,
        )
        await apply_session_configuration(
            adapter=self._adapter,
            lease=lease,
            plan=plan,
            provider=self.config.provider,
            profile=self.config.profile_data,
            connection_mode=request.connection_mode,
            configure_attached=self.config.configure_attached,
            call_adapter=self._call_adapter,
            translate_error=self._translate,
            safe_cause=build_safe_cause,
            update_status=self._update,
        )
        await self._hooks.install_all(self._adapter, self._lease)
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
            current_url=safe_session_url(snapshot.current_url),
            browser_name=snapshot.browser_name,
            browser_version=snapshot.browser_version,
            warnings=(*request.warnings, *snapshot.warnings),
            state="ready",
        )
        await self._emit("ready")

    async def _ensure_profile_lease_valid(
        self,
        *,
        close_on_loss: bool = True,
        operation: CapabilityOperation = "profile_data",
    ) -> None:
        await ensure_profile_lease_active(
            self.config.profile_ref,
            state=self.state,
            close_on_loss=close_on_loss,
            close_fn=self.close,
            operation=operation,
        )

    async def _action_target_snapshot(self) -> SessionTargetSnapshot:
        """Возвращает атомарный снимок активной цели под lock для locators/actions."""
        await self._ensure_profile_lease_valid(operation="resolve")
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
            return SessionTargetSnapshot(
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
        await self._ensure_profile_lease_valid(operation="new_page")
        async with self._lock:
            lease = self._require_ready_lease()
            ensure_capability(self._status.capabilities, self.config.provider, "new_page")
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
            ensure_capability(self._status.capabilities, self.config.provider, "pages")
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
        await self._ensure_profile_lease_valid(operation="navigation")
        async with self._lock:
            lease = self._require_ready_lease()

            def _set_target_unavailable(unavailable: bool) -> None:
                self._target_unavailable = unavailable
                self._target_generation += 1

            return await execute_navigation(
                adapter=self._adapter,
                lease=lease,
                provider=self.config.provider,
                url=url,
                wait_until=wait_until,
                timeout=timeout or self.config.navigation_timeout,
                hooks=self._hooks,
                target_registry=self._target_registry,
                call_adapter=lambda op, cb, t: self._call_adapter(op, cb, timeout=t),
                emit=self._emit,
                on_target_state=_set_target_unavailable,
                on_url_updated=lambda final_url: self._update(current_url=final_url),
            )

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
            ensure_capability(self._status.capabilities, self.config.provider, "refresh")
            await refresh_session_status(
                adapter=self._adapter,
                lease=lease,
                status=self._status,
                open_timeout=self.config.open_timeout,
                call_adapter=lambda op, cb, t: self._call_adapter(op, cb, timeout=t),
                safe_cause=build_safe_cause,
                update_status=self._update,
            )
            return self._status

    async def detach(self) -> None:
        """Отключает attached-сессию, не завершая внешний браузер."""
        task = await self._begin_terminal("detach")
        if task is not None:
            await wait_for_cleanup(task)

    async def close(self) -> None:
        """Терминально и идемпотентно закрывает сессию."""
        task = await self._begin_terminal("close")
        if task is not None:
            await wait_for_cleanup(task)

    async def add_route_guard(self, guard: RouteGuard) -> HookToken:
        """Регистрирует async route guard.

        Args:
            guard: Асинхронный обработчик проверки навигационных запросов.

        Returns:
            Токен зарегистрированного перехватчика ``HookToken``.
        """
        token = self._hooks.register_route_guard(guard, self.state)
        if self.state == "ready":
            await self._hooks.install_route_guard(self._adapter, self._lease, token)
        return token

    async def add_observer(self, observer: Observer) -> HookToken:
        """Регистрирует async lifecycle observer.

        Args:
            observer: Наблюдатель событий жизненного цикла сессии.

        Returns:
            Токен зарегистрированного наблюдателя ``HookToken``.
        """
        token = self._hooks.register_observer(observer, self.state)
        if self.state == "ready":
            await self._hooks.install_observer(self._adapter, self._lease, token)
        return token

    def add_cleanup_hook(self, hook: CleanupHook) -> HookToken:
        """Регистрирует session-scoped cleanup hook.

        Args:
            hook: Обработчик очистки, вызываемый при завершении сессии.

        Returns:
            Токен зарегистрированного обработчика ``HookToken``.
        """
        return self._hooks.register_cleanup_hook(hook, self.state)

    async def remove_hook(self, token: HookToken) -> bool:
        """Удаляет hook и выполняет его native uninstall.

        Args:
            token: Токен ранее зарегистрированного перехватчика или наблюдателя.

        Returns:
            ``True``, если hook был найден и удалён, иначе ``False``.
        """
        return await self._hooks.remove(token)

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

    def _prepare_temporary_profile(self) -> None:
        if not self.config.temporary_profile:
            return
        path = prepare_temporary_profile_dir(
            self._resources,
            create_dir_fn=create_temp_dir,
            remove_dir_fn=remove_path,
        )
        self._temporary_profile_path = path
        self.config = self.config.model_copy(update={"profile_dir": path, "allow_discovery": False})

    async def _rollback(self) -> None:
        task = asyncio.create_task(self._cleanup_impl("rollback"))
        await wait_for_cleanup(task)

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
            context = CleanupContext(
                phase=phase,
                provider=self.config.provider,
                ownership=self._status.ownership,
                error_type=self._startup_error_type,
            )
            await self._hooks.run_cleanup(runner, context)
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
        await self._hooks.emit(
            kind,
            state=self.state,
            strict_observers=self.config.strict_observers,
            url=url,
            message=message,
        )

    def _require_ready_lease(self) -> AdapterLease:
        if self.state != "ready" or self._lease is None:
            raise BrowserSessionClosedError("Сессия не готова к выполнению операции")
        return self._lease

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

    def _startup_operation(self) -> CapabilityOperation:
        return "attach" if self.config.mode == "attach" else "launch"

    @staticmethod
    def _safe_endpoint(endpoint: CDPEndpoint | None) -> CDPEndpoint | None:
        return safe_cdp_endpoint(endpoint)

    @staticmethod
    def _coerce_profile_dir(value: object) -> Path | None:
        return Path(value) if isinstance(value, (str, Path)) else None

    def _update(self, **changes: Any) -> None:
        self._status = self._status.model_copy(update=changes)


__all__ = ["BrowserSession"]
