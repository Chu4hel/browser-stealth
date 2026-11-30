"""Применение плана antidetect и переносимого профиля для ``BrowserSession``."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypeVar

from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.errors import CapabilityOperation, SafeCause
from browser_stealth.exceptions import (
    BrowserSessionAntidetectError,
    BrowserSessionProfileError,
)
from browser_stealth.profiles.models import (
    BrowserProfile,
    ProfileApplicationCategory,
    ProfileApplicationItem,
    ProfileApplicationReport,
    _ProfileApplicationError,
    _safe_profile_error,
)
from browser_stealth.redaction import safe_message
from browser_stealth.session.models import BrowserProvider
from browser_stealth.session.protocol import AdapterLease, BrowserAdapter

_T = TypeVar("_T")
_CallAdapterFn = Callable[[CapabilityOperation, Callable[[], Awaitable[_T]]], Awaitable[_T]]


async def apply_antidetect_plan(
    *,
    adapter: BrowserAdapter,
    lease: AdapterLease,
    plan: AntidetectPlan,
    connection_mode: Literal["launch", "attach"],
    configure_attached: bool,
    call_adapter: Callable[
        [CapabilityOperation, Callable[[], Awaitable[AntidetectApplyReport]]],
        Awaitable[AntidetectApplyReport],
    ],
    translate_error: Callable[[BaseException, CapabilityOperation], BaseException],
    safe_cause: Callable[[BaseException, CapabilityOperation], SafeCause],
    on_report: Callable[[AntidetectApplyReport], None],
) -> None:
    """Применяет ``AntidetectPlan`` к сессии или формирует отчёт о пропуске для attach.

    Args:
        adapter: Адаптер провайдера.
        lease: Активный ``AdapterLease``.
        plan: Сформированный ``AntidetectPlan``.
        connection_mode: Режим подключения (``launch`` или ``attach``).
        configure_attached: Разрешено ли изменять настройки при ``attach``.
        call_adapter: Обёртка вызова адаптера с таймаутом и переводом ошибок.
        translate_error: Функция трансляции ошибок адаптера.
        safe_cause: Функция построения ``SafeCause``.
        on_report: Колбэк сохранения отчёта в статус сессии.

    Raises:
        BrowserSessionAntidetectError: При сбое применения antidetect.
    """
    if connection_mode == "attach" and not configure_attached:
        report = AntidetectApplyReport(
            state="skipped",
            skipped=("antidetect",),
            reason="Настройки внешнего браузера не изменяются",
            warnings=("Antidetect не применён к attached-сессии",),
        )
    else:
        try:
            report = await call_adapter(
                "antidetect",
                lambda: adapter.apply_antidetect(lease, plan),
            )
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            error = translate_error(exc, "antidetect")
            if isinstance(error, BrowserSessionAntidetectError):
                raise
            antidetect_error = BrowserSessionAntidetectError(
                safe_message(error),
                cause=safe_cause(error, "antidetect"),
                operation="antidetect",
            )
            raise antidetect_error from error
    on_report(report)
    if report.state == "failed":
        raise BrowserSessionAntidetectError(
            report.reason or "Не удалось применить antidetect",
            operation="antidetect",
        )


async def apply_profile_data(
    *,
    adapter: BrowserAdapter,
    lease: AdapterLease,
    provider: BrowserProvider,
    profile: BrowserProfile | None,
    connection_mode: Literal["launch", "attach"],
    configure_attached: bool,
    call_adapter: Callable[
        [CapabilityOperation, Callable[[], Awaitable[ProfileApplicationReport]]],
        Awaitable[ProfileApplicationReport],
    ],
    translate_error: Callable[[BaseException, CapabilityOperation], BaseException],
    safe_cause: Callable[[BaseException, CapabilityOperation], SafeCause],
    on_report: Callable[[ProfileApplicationReport], None],
) -> None:
    """Применяет переносимый ``BrowserProfile`` к сессии или фиксирует пропуск при attach.

    Args:
        adapter: Адаптер провайдера.
        lease: Активный ``AdapterLease``.
        provider: Имя провайдера.
        profile: Данные профиля или ``None``.
        connection_mode: Режим подключения (``launch`` или ``attach``).
        configure_attached: Разрешено ли изменять настройки при ``attach``.
        call_adapter: Обёртка вызова адаптера.
        translate_error: Функция трансляции ошибок.
        safe_cause: Функция построения ``SafeCause``.
        on_report: Колбэк сохранения ``ProfileApplicationReport`` в статус сессии.

    Raises:
        BrowserSessionProfileError: Если применение данных профиля завершилось ошибкой.
    """
    if profile is None:
        return
    if connection_mode == "attach" and not configure_attached:
        categories: tuple[ProfileApplicationCategory, ...] = (
            "cookies",
            "local_storage",
            "session_storage",
            "indexed_db",
            "headers",
            "user_agent",
        )
        report = ProfileApplicationReport(
            provider=provider,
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
            report = await call_adapter(
                "profile_data",
                lambda: adapter.apply_profile(lease, profile, strict=True),
            )
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            error = translate_error(exc, "profile_data")
            if isinstance(error, _ProfileApplicationError):
                on_report(error.report)
                raise
            if isinstance(error, BrowserSessionProfileError):
                raise
            profile_error = BrowserSessionProfileError(
                _safe_profile_error(profile, error),
                cause=safe_cause(error, "profile_data").model_copy(
                    update={"message": _safe_profile_error(profile, error)}
                ),
                operation="profile_data",
            )
            raise profile_error from error
    on_report(report)
    if any(item.status == "failed" for item in report.items):
        raise BrowserSessionProfileError(
            "Не удалось применить данные профиля",
            operation="profile_data",
        )


async def apply_session_configuration(
    *,
    adapter: BrowserAdapter,
    lease: AdapterLease,
    plan: AntidetectPlan,
    provider: BrowserProvider,
    profile: BrowserProfile | None,
    connection_mode: Literal["launch", "attach"],
    configure_attached: bool,
    call_adapter: Callable[[CapabilityOperation, Callable[[], Awaitable[Any]]], Awaitable[Any]],
    translate_error: Callable[[BaseException, CapabilityOperation], BaseException],
    safe_cause: Callable[[BaseException, CapabilityOperation], SafeCause],
    update_status: Callable[..., None],
) -> None:
    """Последовательно применяет ``AntidetectPlan`` и ``BrowserProfile`` к сессии.

    Args:
        adapter: Адаптер провайдера.
        lease: Активный ``AdapterLease``.
        plan: Сформированный ``AntidetectPlan``.
        provider: Имя провайдера.
        profile: Данные профиля или ``None``.
        connection_mode: Режим подключения (``launch`` или ``attach``).
        configure_attached: Разрешено ли изменять настройки при ``attach``.
        call_adapter: Обёртка вызова адаптера.
        translate_error: Функция трансляции ошибок.
        safe_cause: Функция построения ``SafeCause``.
        update_status: Колбэк обновления статуса сессии.
    """
    await apply_antidetect_plan(
        adapter=adapter,
        lease=lease,
        plan=plan,
        connection_mode=connection_mode,
        configure_attached=configure_attached,
        call_adapter=call_adapter,
        translate_error=translate_error,
        safe_cause=safe_cause,
        on_report=lambda report: update_status(antidetect_report=report),
    )
    await apply_profile_data(
        adapter=adapter,
        lease=lease,
        provider=provider,
        profile=profile,
        connection_mode=connection_mode,
        configure_attached=configure_attached,
        call_adapter=call_adapter,
        translate_error=translate_error,
        safe_cause=safe_cause,
        on_report=lambda report: update_status(profile_report=report),
    )


__all__ = ["apply_antidetect_plan", "apply_profile_data", "apply_session_configuration"]
