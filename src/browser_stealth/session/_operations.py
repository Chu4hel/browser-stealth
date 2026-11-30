"""Операции навигации и обновления статуса для ``BrowserSession``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from browser_stealth.errors import CapabilityOperation, SafeCause
from browser_stealth.exceptions import (
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    BrowserSessionTimeoutError,
    NavigationDeniedError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.redaction import safe_message
from browser_stealth.session._helpers import safe_session_url
from browser_stealth.session._hooks_manager import SessionHooksManager
from browser_stealth.session.hooks import RouteDecision
from browser_stealth.session.models import (
    BrowserProvider,
    BrowserSessionStatus,
    NavigationRequest,
    NavigationResult,
    WaitUntil,
)
from browser_stealth.session.protocol import AdapterLease, BrowserAdapter, ProviderSnapshot


async def execute_navigation(
    *,
    adapter: BrowserAdapter,
    lease: AdapterLease,
    provider: BrowserProvider,
    url: str,
    wait_until: WaitUntil,
    timeout: float,
    hooks: SessionHooksManager,
    target_registry: SessionTargetRegistry,
    call_adapter: Callable[
        [CapabilityOperation, Callable[[], Awaitable[NavigationResult]], float | None],
        Awaitable[NavigationResult],
    ],
    emit: Callable[..., Awaitable[None]],
    on_target_state: Callable[[bool], None],
    on_url_updated: Callable[[str | None], None],
) -> NavigationResult:
    """Выполняет навигацию с проверкой route guards, инвалидацией целей и событиями.

    Args:
        adapter: Адаптер провайдера.
        lease: Активный ``AdapterLease``.
        provider: Имя провайдера.
        url: Целевой URL.
        wait_until: Режим ожидания загрузки.
        timeout: Таймаут навигации в секундах.
        hooks: Менеджер хуков с ``route_guards``.
        target_registry: Реестр целей для инвалидации старой страницы.
        call_adapter: Обёртка вызова ``adapter.goto``.
        emit: Корутина публикации событий сессии.
        on_target_state: Колбэк переключения флага временной недоступности цели.
        on_url_updated: Колбэк обновления ``current_url`` в статусе.

    Returns:
        Санитизированный ``NavigationResult``.
    """
    if wait_until not in lease.capabilities.wait_modes:
        raise UnsupportedProviderCapabilityError(
            f"Провайдер {provider} не поддерживает wait_until={wait_until}",
            operation="navigation",
            capabilities=lease.capabilities.report(
                provider,
                "navigation",
                supported=False,
            ),
        )
    request = NavigationRequest(url=url, wait_until=wait_until, timeout=timeout)
    safe_navigation_url = safe_session_url(url)
    await emit("navigation_started", url=safe_navigation_url)
    for guard in tuple(hooks.route_guards.values()):
        decision = await guard(request)
        if not isinstance(decision, RouteDecision):
            raise BrowserSessionError("Route guard вернул некорректное решение")
        if not decision.allowed:
            await emit("navigation_denied", url=safe_navigation_url, message=decision.reason)
            raise NavigationDeniedError(decision.reason or "Навигация запрещена")

    old_page = lease.page
    on_target_state(True)
    if old_page is not None:
        target_registry.invalidate_target(f"{provider}:{id(old_page)}")
    try:
        result = await call_adapter(
            "navigation",
            lambda: adapter.goto(lease, request),
            request.timeout,
        )
    except BaseException as exc:
        await emit("navigation_failed", url=safe_navigation_url, message=safe_message(exc))
        raise
    finally:
        on_target_state(False)

    result = result.model_copy(
        update={
            "requested_url": safe_session_url(result.requested_url),
            "final_url": safe_session_url(result.final_url),
        }
    )
    on_url_updated(result.final_url)
    await emit("navigation_succeeded", url=result.final_url)
    return result


async def refresh_session_status(
    *,
    adapter: BrowserAdapter,
    lease: AdapterLease,
    status: BrowserSessionStatus,
    open_timeout: float,
    call_adapter: Callable[
        [CapabilityOperation, Callable[[], Awaitable[Any]], float], Awaitable[Any]
    ],
    safe_cause: Callable[[BaseException, CapabilityOperation], SafeCause],
    update_status: Callable[..., None],
) -> None:
    """Проверяет соединение с браузером и обновляет ``BrowserSessionStatus``.

    Args:
        adapter: Адаптер провайдера.
        lease: Активный ``AdapterLease``.
        status: Текущий снимок состояния сессии.
        open_timeout: Таймаут проверки соединения и описания.
        call_adapter: Обёртка вызова методов адаптера.
        safe_cause: Функция построения ``SafeCause``.
        update_status: Колбэк обновления полей статуса.
    """
    snapshot: ProviderSnapshot | None = None
    try:
        connected = await call_adapter(
            "refresh",
            lambda: adapter.check_connection(lease),
            open_timeout,
        )
        if connected:
            snapshot = await call_adapter(
                "refresh",
                lambda: adapter.describe(lease),
                open_timeout,
            )
            assert snapshot is not None
            connected = snapshot.connected
    except BrowserSessionTimeoutError as exc:
        update_status(
            health="unknown",
            last_error=safe_cause(exc, "refresh"),
            last_error_type=type(exc).__name__,
            last_error_message=safe_message(exc),
        )
        raise
    except BrowserSessionDisconnectedError as exc:
        update_status(
            state="disconnected",
            connected=False,
            health="disconnected",
            last_error=safe_cause(exc, "refresh"),
            last_error_type=type(exc).__name__,
            last_error_message=safe_message(exc),
        )
        raise

    if not connected:
        error = BrowserSessionDisconnectedError("Соединение с браузером потеряно")
        update_status(
            state="disconnected",
            connected=False,
            health="disconnected",
            last_error=safe_cause(error, "refresh"),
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
                current_url=safe_session_url(snapshot.current_url),
                browser_name=snapshot.browser_name,
                browser_version=snapshot.browser_version,
                warnings=tuple(dict.fromkeys((*status.warnings, *snapshot.warnings))),
            )
        update_status(**changes)


__all__ = ["execute_navigation", "refresh_session_status"]
