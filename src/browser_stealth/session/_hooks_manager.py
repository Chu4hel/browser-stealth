"""Менеджер хуков жизненного цикла, route guards и наблюдателей ``BrowserSession``."""

from __future__ import annotations

import inspect
from functools import partial
from typing import Literal

from browser_stealth.exceptions import BrowserSessionClosedError, BrowserSessionError
from browser_stealth.logging import get_logger
from browser_stealth.redaction import safe_message
from browser_stealth.session._helpers import safe_session_url
from browser_stealth.session._resources import Cleanup, CleanupRunner, once
from browser_stealth.session.hooks import (
    BrowserSessionEvent,
    CleanupContext,
    CleanupHook,
    HookToken,
    Observer,
    RouteGuard,
)
from browser_stealth.session.models import BrowserSessionState
from browser_stealth.session.protocol import AdapterLease, BrowserAdapter

logger = get_logger(__name__)

_BLOCKING_EVENTS = frozenset({"opening", "ready", "navigation_started", "navigation_succeeded"})


class SessionHooksManager:
    """Инкапсулирует хранение, установку, рассылку и очистку хуков сессии."""

    def __init__(self) -> None:
        """Инициализирует пустые реестры хуков и счётчики токенов/событий."""
        self.route_guards: dict[HookToken, RouteGuard] = {}
        self.observers: dict[HookToken, Observer] = {}
        self.cleanup_hooks: dict[HookToken, CleanupHook] = {}
        self.native_cleanups: dict[HookToken, Cleanup] = {}
        self._hook_counter = 0
        self._event_sequence = 0

    def _new_token(self, kind: Literal["route_guard", "observer", "cleanup"]) -> HookToken:
        self._hook_counter += 1
        return HookToken(value=self._hook_counter, kind=kind)

    @staticmethod
    def ensure_registration_allowed(state: BrowserSessionState) -> None:
        """Проверяет, что сессия допускает регистрацию новых хуков.

        Args:
            state: Текущее состояние сессии.

        Raises:
            BrowserSessionClosedError: Если регистрация запрещена в текущем состоянии.
        """
        if state not in {"new", "ready"}:
            raise BrowserSessionClosedError(
                "Регистрация hooks разрешена только до запуска или в ready"
            )

    def register_route_guard(self, guard: RouteGuard, state: BrowserSessionState) -> HookToken:
        """Регистрирует ``RouteGuard`` в локальном реестре.

        Args:
            guard: Обработчик проверки навигационных запросов.
            state: Текущее состояние сессии.

        Returns:
            Выданный ``HookToken``.
        """
        self.ensure_registration_allowed(state)
        token = self._new_token("route_guard")
        self.route_guards[token] = guard
        return token

    def register_observer(self, observer: Observer, state: BrowserSessionState) -> HookToken:
        """Регистрирует ``Observer`` в локальном реестре.

        Args:
            observer: Наблюдатель событий жизненного цикла.
            state: Текущее состояние сессии.

        Returns:
            Выданный ``HookToken``.
        """
        self.ensure_registration_allowed(state)
        token = self._new_token("observer")
        self.observers[token] = observer
        return token

    def register_cleanup_hook(self, hook: CleanupHook, state: BrowserSessionState) -> HookToken:
        """Регистрирует ``CleanupHook`` в локальном реестре.

        Args:
            hook: Обработчик очистки.
            state: Текущее состояние сессии.

        Returns:
            Выданный ``HookToken``.
        """
        self.ensure_registration_allowed(state)
        token = self._new_token("cleanup")
        self.cleanup_hooks[token] = hook
        return token

    async def install_route_guard(
        self,
        adapter: BrowserAdapter,
        lease: AdapterLease | None,
        token: HookToken,
    ) -> None:
        """Устанавливает зарегистрированный ``RouteGuard`` в адаптере.

        Args:
            adapter: Адаптер провайдера.
            lease: Активный ``AdapterLease``.
            token: Токен ранее зарегистрированного guard.

        Raises:
            BrowserSessionClosedError: Если ``lease`` отсутствует.
        """
        if lease is None:
            raise BrowserSessionClosedError("Адаптер ещё не создан")
        cleanup = await adapter.install_route_guard(lease, self.route_guards[token])
        if cleanup is not None:
            self.native_cleanups[token] = once(cleanup)

    async def install_observer(
        self,
        adapter: BrowserAdapter,
        lease: AdapterLease | None,
        token: HookToken,
    ) -> None:
        """Устанавливает зарегистрированный ``Observer`` в адаптере.

        Args:
            adapter: Адаптер провайдера.
            lease: Активный ``AdapterLease``.
            token: Токен ранее зарегистрированного наблюдателя.

        Raises:
            BrowserSessionClosedError: Если ``lease`` отсутствует.
        """
        if lease is None:
            raise BrowserSessionClosedError("Адаптер ещё не создан")
        cleanup = await adapter.install_observer(lease, self.observers[token])
        if cleanup is not None:
            self.native_cleanups[token] = once(cleanup)

    async def install_all(self, adapter: BrowserAdapter, lease: AdapterLease | None) -> None:
        """Устанавливает все отложенные route guards и observers после старта адаптера.

        Args:
            adapter: Адаптер провайдера.
            lease: Активный ``AdapterLease``.
        """
        for token in tuple(self.route_guards):
            await self.install_route_guard(adapter, lease, token)
        for token in tuple(self.observers):
            await self.install_observer(adapter, lease, token)

    async def remove(self, token: HookToken) -> bool:
        """Удаляет хук по токену и выполняет его native uninstall.

        Args:
            token: Токен удаляемого хука.

        Returns:
            ``True``, если хук был зарегистрирован и удалён.
        """
        if token.kind == "route_guard":
            removed = self.route_guards.pop(token, None) is not None
        elif token.kind == "observer":
            removed = self.observers.pop(token, None) is not None
        else:
            removed = self.cleanup_hooks.pop(token, None) is not None

        cleanup = self.native_cleanups.pop(token, None)
        if cleanup is not None:
            try:
                result = cleanup()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.warning("Ошибка удаления hook: %s", safe_message(exc))
        return removed

    async def emit(
        self,
        kind: str,
        *,
        state: BrowserSessionState,
        strict_observers: bool,
        url: str | None = None,
        message: str | None = None,
    ) -> None:
        """Публикует событие жизненного цикла всем зарегистрированным observers.

        Args:
            kind: Тип события.
            state: Текущее состояние сессии.
            strict_observers: Пробрасывать ли ошибки observers на блокирующих событиях.
            url: Опциональный URL (будет санитизирован).
            message: Опциональное сообщение (будет санитизировано).
        """
        self._event_sequence += 1
        event = BrowserSessionEvent(
            kind=kind,
            sequence=self._event_sequence,
            state=state,
            message=safe_message(message) if message is not None else None,
            url=safe_session_url(url),
        )
        for observer in tuple(self.observers.values()):
            try:
                await observer(event)
            except Exception as exc:
                if strict_observers and kind in _BLOCKING_EVENTS:
                    raise BrowserSessionError(safe_message(exc)) from exc
                logger.warning("Ошибка observer (%s): %s", kind, safe_message(exc))

    async def run_cleanup(self, runner: CleanupRunner, context: CleanupContext) -> None:
        """Запускает native cleanups и session cleanup hooks в обратном порядке.

        Args:
            runner: Исполнитель очистки с учётом таймаута.
            context: Контекст завершения сессии.
        """
        for cleanup in reversed(tuple(self.native_cleanups.values())):
            await runner.run("native_hook", cleanup)
        self.native_cleanups.clear()

        for hook in reversed(tuple(self.cleanup_hooks.values())):
            await runner.run("cleanup_hook", partial(hook, context))
        self.cleanup_hooks.clear()


__all__ = ["SessionHooksManager"]
