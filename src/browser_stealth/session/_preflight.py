"""Preflight-валидация конфигурации и контракта адаптера ``BrowserSession``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from browser_stealth.antidetect.plan import AntidetectPlan, build_antidetect_plan
from browser_stealth.errors import CapabilityOperation
from browser_stealth.exceptions import (
    BrowserSessionConfigurationError,
    BrowserSessionError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.profiles.hygiene import is_profile_locked
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.proxy.parser import parse_proxy
from browser_stealth.redaction import safe_message
from browser_stealth.session._common import profile_path
from browser_stealth.session.models import (
    BrowserSessionConfig,
    ProviderCapabilities,
    ResourceOwnership,
)
from browser_stealth.session.protocol import (
    AdapterLease,
    BrowserAdapter,
    SessionOpenRequest,
)


def _require_capability(
    capabilities: ProviderCapabilities,
    provider: str,
    operation: CapabilityOperation,
    *,
    supported: bool,
    required: tuple[str, ...],
    message: str,
) -> None:
    """Проверяет поддержку возможности провайдером и бросает ошибку с отчётом."""
    report = capabilities.report(
        provider,
        operation,
        supported=supported,
        required=required,
    )
    if not report.supported:
        raise UnsupportedProviderCapabilityError(
            message,
            operation=operation,
            capabilities=report,
        )


def normalize_proxy(config: BrowserSessionConfig) -> ProxyConfig | None:
    """Нормализует прокси из конфигурации сессии.

    Args:
        config: Конфигурация сессии.

    Returns:
        Экземпляр ``ProxyConfig`` или ``None``.

    Raises:
        BrowserSessionConfigurationError: Если строка или словарь прокси некорректны.
    """
    if config.proxy is None:
        return None
    try:
        return parse_proxy(config.proxy)
    except Exception as exc:
        raise BrowserSessionConfigurationError(safe_message(exc)) from exc


def preflight_session_config(
    config: BrowserSessionConfig,
    adapter: BrowserAdapter,
    proxy: ProxyConfig | None,
    translate_error: Callable[[BaseException, CapabilityOperation], BaseException],
    *,
    is_locked_fn: Callable[[Path], bool] | None = None,
    build_plan_fn: Callable[..., AntidetectPlan] | None = None,
) -> AntidetectPlan:
    """Выполняет полную preflight-проверку конфигурации и строит ``AntidetectPlan``.

    Args:
        config: Конфигурация ``BrowserSession``.
        adapter: Адаптер выбранного провайдера.
        proxy: Нормализованный конфиг прокси.
        translate_error: Функция перевода ошибок адаптера.

    Returns:
        Готовый план применения antidetect.

    Raises:
        BrowserSessionConfigurationError: При несовместимой комбинации параметров.
        UnsupportedProviderCapabilityError: При отсутствии нужной возможности у провайдера.
    """
    if config.profile_ref is not None and config.temporary_profile:
        raise BrowserSessionConfigurationError(
            "profile_ref нельзя использовать одновременно с temporary_profile=True"
        )
    if config.fingerprint is not None and config.antidetect is not None:
        raise BrowserSessionConfigurationError(
            "fingerprint и antidetect нельзя задавать одновременно"
        )

    operation: CapabilityOperation = "attach" if config.mode == "attach" else "launch"
    capabilities = adapter.capabilities()
    if config.mode == "launch":
        _require_capability(
            capabilities,
            config.provider,
            "launch",
            supported=capabilities.launch,
            required=("launch",),
            message=f"Провайдер {config.provider} не поддерживает owned launch",
        )
    elif config.mode == "attach":
        _require_capability(
            capabilities,
            config.provider,
            "attach",
            supported=capabilities.attach,
            required=("attach",),
            message=f"Провайдер {config.provider} не поддерживает attach",
        )

    if config.mode == "launch" and config.endpoint is not None:
        raise BrowserSessionConfigurationError("Endpoint несовместим с mode='launch'")
    if config.mode == "launch" and config.driver is not None:
        raise BrowserSessionConfigurationError("driver несовместим с mode='launch'")
    if config.driver is not None and config.provider not in {"selenium", "bidi"}:
        raise BrowserSessionConfigurationError(
            "driver поддерживается только провайдерами selenium и bidi"
        )
    if config.mode == "launch":
        resolved_profile = profile_path(config)
        check_locked = is_locked_fn or is_profile_locked
        if (
            resolved_profile is not None
            and resolved_profile.exists()
            and check_locked(resolved_profile)
        ):
            raise BrowserSessionConfigurationError(
                "Профиль заблокирован; повторный launch запрещён без подтверждённого attach"
            )
    if (
        config.provider == "selenium"
        and proxy is not None
        and proxy.has_auth
        and (config.mode == "launch" or config.driver is None)
    ):
        raise BrowserSessionConfigurationError(
            "Аутентифицированный proxy для owned Selenium требует scoped-механизма"
        )

    try:
        adapter.validate_config(config)
    except BaseException as exc:
        error = translate_error(exc, operation)
        if error is exc:
            raise
        raise error from exc

    if config.profile_data is not None:
        _require_capability(
            capabilities,
            config.provider,
            "profile_data",
            supported=capabilities.profile_data,
            required=("profile_data",),
            message=f"Провайдер {config.provider} не поддерживает profile_data",
        )
    if config.fingerprint is not None or config.antidetect is not None:
        _require_capability(
            capabilities,
            config.provider,
            "antidetect",
            supported=capabilities.antidetect,
            required=("antidetect",),
            message=f"Провайдер {config.provider} не поддерживает antidetect",
        )
    if config.temporary_profile:
        if (
            config.mode == "attach"
            or config.profile_dir is not None
            or config.endpoint is not None
            or config.driver is not None
            or not capabilities.launch
            or not capabilities.persistent_profile
        ):
            raise BrowserSessionConfigurationError(
                "temporary_profile разрешён только для owned launch без пользовательского профиля"
            )
        if proxy is not None and not capabilities.launch_proxy:
            _require_capability(
                capabilities,
                config.provider,
                "launch",
                supported=False,
                required=("launch_proxy",),
                message="Провайдер не поддерживает proxy для temporary_profile",
            )
    if config.mode == "launch" and proxy is not None and not capabilities.launch_proxy:
        _require_capability(
            capabilities,
            config.provider,
            "launch",
            supported=False,
            required=("launch_proxy",),
            message="Провайдер не поддерживает proxy при owned launch",
        )

    plan_builder = build_plan_fn or build_antidetect_plan
    plan = plan_builder(
        fingerprint=config.fingerprint,
        antidetect=config.antidetect,
        provider=config.provider,
    )
    if (
        config.profile_data is not None
        and config.profile_data.headers.user_agent is not None
        and plan.config.user_agent is not None
        and config.profile_data.headers.user_agent != plan.config.user_agent
    ):
        raise BrowserSessionConfigurationError(
            "User-Agent профиля и antidetect/fingerprint конфликтуют"
        )
    return plan


def ensure_capability(
    capabilities: ProviderCapabilities,
    provider: str,
    operation: CapabilityOperation,
) -> None:
    """Проверяет наличие базовой возможности операции у провайдера.

    Args:
        capabilities: Матрица возможностей провайдера.
        provider: Имя провайдера.
        operation: Проверяемая операция.
    """
    _require_capability(
        capabilities,
        provider,
        operation,
        supported=getattr(capabilities, operation, False) is True,
        required=(operation,),
        message=f"Провайдер {provider} не поддерживает {operation}",
    )


def validate_request_mode(config: BrowserSessionConfig, request: SessionOpenRequest) -> None:
    """Проверяет, что режим запуска адаптера соответствует ``config.mode``.

    Args:
        config: Конфигурация сессии.
        request: Подготовленный запрос открытия адаптера.

    Raises:
        BrowserSessionConfigurationError: При нарушении семантики режима.
    """
    if config.mode == "launch" and request.connection_mode != "launch":
        raise BrowserSessionConfigurationError("Адаптер нарушил семантику mode='launch'")
    if config.mode == "attach" and request.connection_mode != "attach":
        raise BrowserSessionConfigurationError("Адаптер нарушил семантику mode='attach'")
    if config.temporary_profile and request.connection_mode != "launch":
        raise BrowserSessionConfigurationError("temporary_profile несовместим с attach")


def validate_ownership_intent(config: BrowserSessionConfig, request: SessionOpenRequest) -> None:
    """Проверяет сохранение владения временным профилем в ``SessionOpenRequest``.

    Args:
        config: Конфигурация сессии.
        request: Запрос открытия адаптера.

    Raises:
        BrowserSessionError: Если адаптер потерял владение временной директорией.
    """
    if config.temporary_profile and not request.ownership_intent.profile_directory:
        raise BrowserSessionError(
            "Адаптер потерял владение временным профилем",
            code="provider_contract_violation",
        )


def validate_lease(lease: AdapterLease, request: SessionOpenRequest) -> None:
    """Проверяет соответствие фактического ownership-контракта ``AdapterLease``.

    Args:
        lease: Выданный адаптером ``AdapterLease``.
        request: Исходный ``SessionOpenRequest``.

    Raises:
        BrowserSessionError: Если адаптер нарушил ownership-контракт.
    """
    for field_name in ResourceOwnership.model_fields:
        intended = getattr(request.ownership_intent, field_name)
        actual = getattr(lease.ownership, field_name)
        if intended != actual:
            raise BrowserSessionError(
                f"Адаптер нарушил ownership-контракт: {field_name}",
                code="provider_contract_violation",
            )


__all__ = [
    "ensure_capability",
    "normalize_proxy",
    "preflight_session_config",
    "validate_lease",
    "validate_ownership_intent",
    "validate_request_mode",
]
