"""Общие helpers провайдерных адаптеров BrowserSession."""

from __future__ import annotations

import asyncio
from pathlib import Path

from browser_stealth.antidetect.flags import FlagPolicy
from browser_stealth.exceptions import BrowserSessionConfigurationError, BrowserSessionError
from browser_stealth.launchers._browser_paths import resolve_profile_dir
from browser_stealth.launchers._cdp_discovery import (
    CDPEndpoint,
    discover_cdp_connection,
    parse_cdp_endpoint,
)
from browser_stealth.profiles.hygiene import is_profile_locked
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._resources import Cleanup, CleanupRunner
from browser_stealth.session.models import (
    BrowserSessionConfig,
    ProviderCapabilities,
    ProxyStatus,
    ProxySummary,
    ResourceOwnership,
)
from browser_stealth.session.protocol import SessionOpenRequest


def proxy_summary(proxy: ProxyConfig) -> ProxySummary:
    """Возвращает несекретное представление proxy.

    Args:
        proxy: Конфигурация прокси с возможными учётными данными.

    Returns:
        Безопасное описание прокси ``ProxySummary`` без секретов.
    """
    return ProxySummary(
        protocol=proxy.protocol,
        host=proxy.host,
        port=proxy.port,
        has_auth=proxy.has_auth,
    )


def configured_proxy_status(proxy: ProxyConfig | None, *, method: str) -> ProxyStatus:
    """Создаёт статус proxy для owned launch.

    Args:
        proxy: Конфигурация прокси или ``None``.
        method: Способ применения прокси при запуске браузера.

    Returns:
        Статус прокси ``ProxyStatus`` для собственной сессии.
    """
    if proxy is None:
        return ProxyStatus(
            source="none",
            configured_applied=False,
            inherited=False,
            verified=False,
            method="none",
        )
    summary = proxy_summary(proxy)
    return ProxyStatus(
        source="configured",
        requested=summary,
        effective=summary,
        configured_applied=True,
        inherited=False,
        verified=False,
        method=method,
    )


def inherited_proxy_status(proxy: ProxyConfig | None) -> ProxyStatus:
    """Создаёт статус proxy для attach без попытки его обнаружить.

    Args:
        proxy: Запрошенная конфигурация прокси или ``None``.

    Returns:
        Статус прокси ``ProxyStatus`` с отметкой о наследовании.
    """
    warning = (
        "Переданный proxy не применён: подключённый браузер использует собственную конфигурацию"
    )
    return ProxyStatus(
        source="inherited",
        requested=proxy_summary(proxy) if proxy is not None else None,
        effective=None,
        configured_applied=False,
        inherited=True,
        verified=False,
        method="external",
        warnings=(warning,) if proxy is not None else (),
    )


def validate_cdp_config(config: BrowserSessionConfig, capabilities: ProviderCapabilities) -> None:
    """Проверяет общие для CDP-провайдеров ограничения.

    Args:
        config: Конфигурация браузерной сессии.
        capabilities: Матрица возможностей провайдера.
    """
    if config.mode == "launch" and not capabilities.launch:
        raise BrowserSessionConfigurationError("Провайдер не поддерживает owned launch")
    if config.mode in {"attach", "auto"} and not capabilities.cdp:
        raise BrowserSessionConfigurationError("Провайдер не поддерживает CDP attach")
    if config.mode == "launch" and config.endpoint is not None:
        raise BrowserSessionConfigurationError("Endpoint несовместим с mode='launch'")
    if config.browser_args_policy not in {FlagPolicy.SANITIZE, FlagPolicy.ERROR, FlagPolicy.IGNORE}:
        raise BrowserSessionConfigurationError("Неизвестная политика browser_args")


async def prepare_cdp_request(
    config: BrowserSessionConfig,
    proxy: ProxyConfig | None,
    capabilities: ProviderCapabilities,
    *,
    owned_proxy_resources: bool = False,
) -> SessionOpenRequest:
    """Разрешает launch/attach/auto для CDP-провайдера.

    Args:
        config: Конфигурация браузерной сессии.
        proxy: Конфигурация прокси или ``None``.
        capabilities: Матрица возможностей провайдера.
        owned_proxy_resources: Создаёт ли провайдер собственные ресурсы прокси.

    Returns:
        Подготовленный запрос открытия сессии ``SessionOpenRequest``.
    """
    validate_cdp_config(config, capabilities)
    profile_dir = (
        resolve_profile_dir(config.profile_dir, create=False)
        if config.profile_dir is not None
        else None
    )
    warnings: tuple[str, ...] = ()

    if config.mode == "launch":
        if profile_dir is not None and profile_dir.exists() and is_profile_locked(profile_dir):
            raise BrowserSessionConfigurationError(
                "Профиль заблокирован; повторный launch запрещён без подтверждённого attach"
            )
        return SessionOpenRequest(
            config=config,
            connection_mode="launch",
            ownership_intent=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
                proxy_resources=owned_proxy_resources and proxy is not None,
                profile_directory=config.temporary_profile,
            ),
            proxy=proxy,
            proxy_status=configured_proxy_status(proxy, method="pending"),
        )

    endpoint: CDPEndpoint | None = None
    if config.endpoint is not None:
        endpoint = await asyncio.to_thread(
            parse_cdp_endpoint,
            config.endpoint,
            profile_dir=profile_dir,
        )
    elif config.mode == "attach":
        if profile_dir is None or not config.allow_discovery:
            raise BrowserSessionConfigurationError(
                "Для attach без endpoint требуется profile_dir и allow_discovery=True"
            )
        discovery = await asyncio.to_thread(discover_cdp_connection, profile_dir)
        if discovery.status == "found":
            endpoint = discovery.endpoint
        elif discovery.status == "uncertain":
            raise BrowserSessionError(
                discovery.reason or "CDP discovery неоднозначен",
                code="cdp_discovery_uncertain",
                kind="connection",
            )
        else:
            raise BrowserSessionConfigurationError(
                discovery.reason or "Активный CDP-эндпоинт не найден"
            )
    elif config.allow_discovery and profile_dir is not None:
        discovery = await asyncio.to_thread(discover_cdp_connection, profile_dir)
        if discovery.status == "found":
            endpoint = discovery.endpoint
        elif discovery.status == "uncertain":
            raise BrowserSessionError(
                discovery.reason or "CDP discovery неоднозначен",
                code="cdp_discovery_uncertain",
                kind="connection",
            )

    if endpoint is None:
        if profile_dir is not None and profile_dir.exists() and is_profile_locked(profile_dir):
            raise BrowserSessionError("Профиль заблокирован, но CDP не подтверждён")
        return SessionOpenRequest(
            config=config,
            connection_mode="launch",
            ownership_intent=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                transport=True,
                driver_runtime=True,
                proxy_resources=owned_proxy_resources and proxy is not None,
                profile_directory=config.temporary_profile,
            ),
            proxy=proxy,
            proxy_status=configured_proxy_status(proxy, method="pending"),
        )

    if endpoint is None:
        raise BrowserSessionError("CDP endpoint не разрешён")
    proxy_status = inherited_proxy_status(proxy)
    warnings = proxy_status.warnings
    return SessionOpenRequest(
        config=config,
        connection_mode="attach",
        ownership_intent=ResourceOwnership(transport=True, driver_runtime=True),
        endpoint=endpoint,
        proxy=proxy,
        proxy_status=proxy_status,
        warnings=warnings,
    )


def profile_path(config: BrowserSessionConfig) -> Path | None:
    """Возвращает разрешённый путь профиля без создания каталога.

    Args:
        config: Конфигурация браузерной сессии.

    Returns:
        Разрешённый путь к каталогу профиля или ``None``.
    """
    if config.profile_dir is None:
        return None
    return resolve_profile_dir(config.profile_dir, create=False)


async def rollback_open(request: SessionOpenRequest, label: str, cleanup: Cleanup) -> None:
    """Передаёт частичный rollback в session scope или выполняет его локально.

    Args:
        request: Запрос открытия сессии с возможным общим ``cleanup_scope``.
        label: Метка ресурса для диагностики.
        cleanup: Функция освобождения ресурса.
    """
    if request.cleanup_scope is not None:
        request.cleanup_scope.defer(label, cleanup)
        return
    runner = CleanupRunner(timeout=request.config.close_timeout)
    await runner.run(label, cleanup)


__all__ = [
    "configured_proxy_status",
    "inherited_proxy_status",
    "prepare_cdp_request",
    "profile_path",
    "proxy_summary",
    "rollback_open",
    "validate_cdp_config",
]
