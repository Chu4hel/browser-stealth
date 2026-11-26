"""Управляемая провайдер-независимая сессия браузера."""

from __future__ import annotations

import asyncio
import inspect
from functools import partial
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import ValidationError

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.flags import FlagPolicy
from browser_stealth.exceptions import (
    BrowserSessionClosedError,
    BrowserSessionConfigurationError,
    BrowserSessionError,
    NavigationDeniedError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.logging import get_logger
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.proxy.parser import parse_proxy
from browser_stealth.redaction import safe_message
from browser_stealth.session._providers import get_adapter
from browser_stealth.session._resources import Cleanup, ResourceScope, once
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
    WaitUntil,
)
from browser_stealth.session.protocol import AdapterLease, BrowserAdapter, SessionOpenRequest

logger = get_logger(__name__)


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
        self._route_guards: dict[HookToken, RouteGuard] = {}
        self._observers: dict[HookToken, Observer] = {}
        self._cleanup_hooks: dict[HookToken, CleanupHook] = {}
        self._native_cleanups: dict[HookToken, Cleanup] = {}
        self._hook_counter = 0
        self._event_sequence = 0
        self._startup_error_type: str | None = None

    @classmethod
    def open(
        cls,
        *,
        provider: BrowserProvider = "nodriver",
        mode: BrowserMode = "auto",
        profile_dir: str | Path | None = None,
        endpoint: str | CDPEndpoint | None = None,
        proxy: ProxyConfig | str | dict[str, object] | None = None,
        headless: bool | None = None,
        browser_executable: str | Path | None = None,
        browser_args: tuple[str, ...] | list[str] = (),
        browser_args_policy: FlagPolicy | str = FlagPolicy.SANITIZE,
        antidetect: AntidetectConfig | None = None,
        driver: object | None = None,
        provider_options: dict[str, object] | None = None,
        open_timeout: float = 30.0,
        close_timeout: float = 10.0,
        navigation_timeout: float = 30.0,
        sanitize_profile: bool = True,
        configure_attached: bool = False,
        strict_observers: bool = False,
    ) -> BrowserSession:
        """Создаёт сессию без side effects."""
        try:
            config = BrowserSessionConfig(
                provider=provider,
                mode=mode,
                profile_dir=profile_dir,
                endpoint=endpoint,
                proxy=proxy,
                headless=headless,
                browser_executable=browser_executable,
                browser_args=tuple(browser_args),
                browser_args_policy=browser_args_policy,
                antidetect=antidetect,
                driver=driver,
                provider_options=provider_options or {},
                open_timeout=open_timeout,
                close_timeout=close_timeout,
                navigation_timeout=navigation_timeout,
                sanitize_profile=sanitize_profile,
                configure_attached=configure_attached,
                strict_observers=strict_observers,
            )
        except ValidationError as exc:
            raise BrowserSessionConfigurationError(safe_message(exc)) from exc
        return cls(config)

    @property
    def state(self) -> BrowserSessionState:
        """Возвращает текущее состояние."""
        return self._status.state

    async def start(self) -> Self:
        """Открывает сессию и выполняет rollback при любой ошибке запуска."""
        async with self._lock:
            if self.state == "ready":
                return self
            if self.state in {"closing", "closed", "failed"}:
                raise BrowserSessionClosedError("Сессия терминальна и не может быть запущена")
            if self.state == "opening":
                raise BrowserSessionError("Сессия уже открывается")

            self._update(state="opening", connected=False, health="unknown")
            try:
                await self._emit("opening")
                self._adapter.validate_config(self.config)
                proxy = self._normalize_proxy()
                request = await asyncio.wait_for(
                    self._adapter.prepare(self.config, proxy),
                    timeout=self.config.open_timeout,
                )
                self._validate_request_mode(request)
                if (
                    request.connection_mode == "launch"
                    and proxy is not None
                    and not self._adapter.capabilities().launch_proxy
                ):
                    raise BrowserSessionConfigurationError(
                        f"Провайдер {self.config.provider} не поддерживает proxy при owned launch"
                    )
                lease = await asyncio.wait_for(
                    self._adapter.open(request),
                    timeout=self.config.open_timeout,
                )
                self._lease = lease
                self._resources.defer("provider", lambda: self._adapter.close(lease))
                self._update(
                    connection_mode=request.connection_mode,
                    ownership=lease.ownership,
                    endpoint=lease.endpoint,
                    proxy=lease.proxy_status,
                    profile_dir=lease.provider_state.get("profile_dir"),
                    capabilities=lease.capabilities,
                    warnings=request.warnings,
                )
                await self._install_registered_hooks()
                snapshot = await asyncio.wait_for(
                    self._adapter.describe(lease),
                    timeout=self.config.open_timeout,
                )
                self._update(
                    connected=snapshot.connected,
                    health="connected" if snapshot.connected else "disconnected",
                    current_url=snapshot.current_url,
                    browser_name=snapshot.browser_name,
                    browser_version=snapshot.browser_version,
                    warnings=(*request.warnings, *snapshot.warnings),
                    state="ready",
                )
                await self._emit("ready")
            except BaseException as exc:
                self._startup_error_type = type(exc).__name__
                await self._rollback()
                self._update(
                    state="failed",
                    connected=False,
                    health="disconnected",
                    last_error_type=type(exc).__name__,
                    last_error_message=safe_message(exc),
                    cleanup_errors=tuple(self._cleanup_errors),
                )
                raise
            return self

    async def goto(
        self,
        url: str,
        *,
        wait_until: WaitUntil = "load",
        timeout: float | None = None,
    ) -> NavigationResult:
        """Выполняет навигацию через route guards и адаптер."""
        async with self._lock:
            lease = self._require_lease()
            if wait_until not in lease.capabilities.wait_modes:
                raise UnsupportedProviderCapabilityError(
                    f"Провайдер {self.config.provider} не поддерживает wait_until={wait_until}"
                )
            request = NavigationRequest(
                url=url,
                wait_until=wait_until,
                timeout=timeout or self.config.navigation_timeout,
            )
            await self._emit("navigation_started", url=url)
            for guard in tuple(self._route_guards.values()):
                decision = await guard(request)
                if not isinstance(decision, RouteDecision):
                    raise BrowserSessionError("Route guard вернул некорректное решение")
                if not decision.allowed:
                    await self._emit("navigation_denied", url=url, message=decision.reason)
                    raise NavigationDeniedError(decision.reason or "Навигация запрещена")
            try:
                result = await asyncio.wait_for(
                    self._adapter.goto(lease, request),
                    timeout=request.timeout,
                )
            except BaseException as exc:
                await self._emit("navigation_failed", url=url, message=safe_message(exc))
                raise
            self._update(current_url=result.final_url)
            await self._emit("navigation_succeeded", url=result.final_url)
            return result

    async def status(self) -> BrowserSessionStatus:
        """Возвращает кэшированный снимок без сетевого запроса."""
        return self._status

    async def close(self) -> None:
        """Терминально и идемпотентно закрывает сессию."""
        async with self._lock:
            if self.state in {"closed", "failed"}:
                return
            if self._cleanup_task is None:
                self._update(state="closing")
                self._cleanup_task = asyncio.create_task(self._close_impl())
            task = self._cleanup_task
        await self._wait_for_cleanup(task)

    async def add_route_guard(self, guard: RouteGuard) -> HookToken:
        """Регистрирует async route guard."""
        self._ensure_hook_state()
        token = self._new_token("route_guard")
        self._route_guards[token] = guard
        if self.state == "ready":
            await self._install_route_guard(token)
        return token

    async def add_observer(self, observer: Observer) -> HookToken:
        """Регистрирует async lifecycle observer."""
        self._ensure_hook_state()
        token = self._new_token("observer")
        self._observers[token] = observer
        if self.state == "ready":
            await self._install_observer(token)
        return token

    def add_cleanup_hook(self, hook: CleanupHook) -> HookToken:
        """Регистрирует session-scoped cleanup hook."""
        self._ensure_hook_state()
        token = self._new_token("cleanup")
        self._cleanup_hooks[token] = hook
        return token

    async def remove_hook(self, token: HookToken) -> bool:
        """Удаляет hook и выполняет его native uninstall."""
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

    def _normalize_proxy(self) -> ProxyConfig | None:
        if self.config.proxy is None:
            return None
        try:
            return parse_proxy(self.config.proxy)
        except Exception as exc:
            raise BrowserSessionConfigurationError(safe_message(exc)) from exc

    def _validate_request_mode(self, request: SessionOpenRequest) -> None:
        if self.config.mode == "launch" and request.connection_mode != "launch":
            raise BrowserSessionConfigurationError("Адаптер нарушил семантику mode='launch'")
        if self.config.mode == "attach" and request.connection_mode != "attach":
            raise BrowserSessionConfigurationError("Адаптер нарушил семантику mode='attach'")

    def _require_lease(self) -> AdapterLease:
        if self.state != "ready" or self._lease is None:
            raise BrowserSessionClosedError("Сессия не готова к навигации")
        return self._lease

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

    async def _close_impl(self) -> None:
        await self._emit("closing")
        await self._cleanup_impl("close")
        self._update(
            state="closed",
            connected=False,
            health="disconnected",
            cleanup_errors=tuple(self._cleanup_errors),
        )
        await self._emit("closed")

    async def _cleanup_impl(self, phase: Literal["rollback", "close"]) -> None:
        for cleanup in reversed(tuple(self._native_cleanups.values())):
            await self._run_cleanup("native_hook", cleanup)
        self._native_cleanups.clear()

        context = CleanupContext(
            phase="rollback" if phase == "rollback" else "close",
            provider=self.config.provider,
            ownership=self._status.ownership,
            error_type=self._startup_error_type,
        )
        for hook in reversed(tuple(self._cleanup_hooks.values())):
            await self._run_cleanup("cleanup_hook", partial(hook, context))
        self._cleanup_hooks.clear()
        await self._resources.cleanup(self._cleanup_errors)

    async def _run_cleanup(self, label: str, cleanup: Cleanup) -> None:
        try:
            result = cleanup()
            if inspect.isawaitable(result):
                await result
        except BaseException as exc:
            message = f"{label}: {safe_message(exc)}"
            self._cleanup_errors.append(message)
            logger.warning("Ошибка %s: %s", label, safe_message(exc))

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
            message=message,
            url=url,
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
