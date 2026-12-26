"""Вспомогательные функции санитизации, ошибок и ожидания для ``BrowserSession``."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from browser_stealth.errors import CapabilityOperation, SafeCause
from browser_stealth.exceptions import (
    BrowserSessionProfileError,
    BrowserStealthError,
    ProfileLeaseLostError,
)
from browser_stealth.fs import create_temp_dir, remove_path
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.profiles._registry_models import ProfileRef
from browser_stealth.profiles.registry import verify_lease_active_sync
from browser_stealth.redaction import safe_url
from browser_stealth.session._resources import ResourceScope
from browser_stealth.session.models import BrowserProvider, BrowserSessionState


@dataclass(frozen=True, slots=True)
class SessionTargetSnapshot:
    """Атомарный снимок активной страницы сессии для резолвера локаторов."""

    session_id: str
    provider: BrowserProvider
    page: Any
    target_key: str
    generation: int
    registry: SessionTargetRegistry


def safe_session_url(url: str | None) -> str | None:
    """Удаляет query/fragment и чувствительные части из URL.

    Args:
        url: Исходный URL или ``None``.

    Returns:
        Безопасный URL без query и fragment либо ``None``.
    """
    if url is None:
        return None
    sanitized = safe_url(url)
    try:
        parsed = urlsplit(sanitized)
    except ValueError:
        return sanitized
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def safe_cdp_endpoint(endpoint: CDPEndpoint | None) -> CDPEndpoint | None:
    """Санитизирует ``websocket_url`` внутри ``CDPEndpoint``.

    Args:
        endpoint: Исходный ``CDPEndpoint`` или ``None``.

    Returns:
        Копия ``CDPEndpoint`` с очищенным URL либо ``None``.
    """
    if endpoint is None:
        return None
    return replace(endpoint, websocket_url=safe_session_url(endpoint.websocket_url))


def build_safe_cause(exc: BaseException, operation: CapabilityOperation) -> SafeCause:
    """Преобразует исключение в безопасную сериализуемую модель ``SafeCause``.

    Args:
        exc: Исходное исключение.
        operation: Операция сессии, во время которой произошёл сбой.

    Returns:
        Безопасный объект ``SafeCause``.
    """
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


async def wait_for_cleanup(task: asyncio.Task[None]) -> None:
    """Ожидает завершения задачи cleanup даже при отмене вызывающей корутины.

    Args:
        task: Фоновая задача очистки ресурсов.
    """
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    await task


async def ensure_profile_lease_active(
    ref: ProfileRef | None,
    *,
    state: BrowserSessionState,
    close_on_loss: bool,
    close_fn: Callable[[], Awaitable[None]],
    operation: CapabilityOperation = "profile_data",
) -> None:
    """Проверяет актуальность аренды ``profile_ref`` и закрывает ресурсы при потере.

    Args:
        ref: Ссылка на профиль из конфигурации.
        state: Текущее состояние сессии.
        close_on_loss: Закрывать ли сессию при потере аренды.
        close_fn: Корутина закрытия сессии.
        operation: Операция сессии, во время которой проверяется аренда.

    Raises:
        ProfileLeaseLostError: Если аренда профиля утрачена.
        BrowserSessionProfileError: Если проверку аренды выполнить не удалось.
    """
    if ref is None or ref.registry_db_path is None:
        return
    try:
        active = await asyncio.to_thread(
            verify_lease_active_sync,
            ref.registry_db_path,
            profile_id=ref.profile_id,
            lease_token=ref.lease_token,
            fencing_token=ref.fencing_token,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise BrowserSessionProfileError(
            f"Не удалось проверить аренду профиля {ref.profile_id!r}",
            operation=operation,
            cause=build_safe_cause(exc, operation),
        ) from exc
    if not active:
        if close_on_loss and state not in {"closing", "closed", "failed"}:
            await close_fn()
        raise ProfileLeaseLostError(
            f"Аренда профиля {ref.profile_id!r} утрачена",
            operation=operation,
        )


def prepare_temporary_profile_dir(
    resources: ResourceScope,
    *,
    create_dir_fn: Callable[..., Path] | None = None,
    remove_dir_fn: Callable[..., object] | None = None,
) -> Path:
    """Создаёт временную директорию профиля и регистрирует её очистку.

    Args:
        resources: Область ресурсов ``BrowserSession``.
        create_dir_fn: Фабрика создания временной директории.
        remove_dir_fn: Функция удаления временной директории.

    Returns:
        Путь к созданной временной директории.
    """
    mk_dir = create_dir_fn or create_temp_dir
    rm_dir = remove_dir_fn or remove_path
    path = mk_dir(prefix="browser-stealth-session-")

    async def cleanup() -> None:
        await asyncio.to_thread(rm_dir, path, on_locked="raise")

    resources.defer("temporary_profile", cleanup)
    return path


def coerce_profile_dir(value: object) -> Path | None:
    """Приводит значение из provider_state к ``Path``.

    Args:
        value: Значение поля ``profile_dir`` из состояния провайдера.

    Returns:
        Путь к директории профиля или ``None``, если значение не является путём.
    """
    return Path(value) if isinstance(value, (str, Path)) else None


__all__ = [
    "SessionTargetSnapshot",
    "build_safe_cause",
    "coerce_profile_dir",
    "ensure_profile_lease_active",
    "prepare_temporary_profile_dir",
    "safe_cdp_endpoint",
    "safe_session_url",
    "wait_for_cleanup",
]
