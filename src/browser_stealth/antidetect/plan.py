"""Декларативный план применения антидетекта в управляемой сессии."""

from __future__ import annotations

from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import TypeAliasType

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.errors import JSONValue as _JSONValue
from browser_stealth.exceptions import BrowserSessionConfigurationError
from browser_stealth.fingerprint.models import FingerprintProfile

JSONValue: TypeAlias = TypeAliasType("JSONValue", _JSONValue)

_DEFAULT_LOCALE = "en-US"


class AntidetectPlan(BaseModel):
    """Провайдер-независимый план запуска и post-launch применения антидетекта."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config: AntidetectConfig
    source: Literal["fingerprint", "explicit"]
    launch_options: dict[str, JSONValue] = Field(default_factory=dict)
    context_options: dict[str, JSONValue] = Field(default_factory=dict)
    init_scripts: tuple[str, ...] = ()
    header_policy: dict[str, JSONValue] = Field(default_factory=dict)
    post_launch_checks: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class AntidetectApplyReport(BaseModel):
    """Результат применения post-launch части плана антидетекта."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Literal["applied", "skipped", "failed"]
    applied: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    reason: str | None = None


def build_antidetect_plan(
    *,
    fingerprint: FingerprintProfile | None = None,
    antidetect: AntidetectConfig | None = None,
    provider: str,
) -> AntidetectPlan:
    """Строит детерминированный план без обращения к запущенному браузеру.

    Args:
        fingerprint: Профиль цифрового отпечатка для конвертации в AntidetectConfig.
        antidetect: Явно заданная конфигурация антидетекта.
        provider: Имя провайдера, используемое только для выбора пресета по умолчанию.

    Returns:
        План с опциями запуска, контекста, init script и декларативными проверками.

    Raises:
        BrowserSessionConfigurationError: Если одновременно переданы fingerprint и antidetect.
    """
    if fingerprint is not None and antidetect is not None:
        raise BrowserSessionConfigurationError(
            "Укажите либо fingerprint, либо antidetect, но не оба одновременно"
        )

    source: Literal["fingerprint", "explicit"]
    if fingerprint is not None:
        config = fingerprint.to_antidetect_config()
        source = "fingerprint"
    elif antidetect is not None:
        config = antidetect
        source = "explicit"
    elif provider == "nodriver":
        config = AntidetectConfig.preset_stealth_nodriver()
        source = "explicit"
    else:
        config = AntidetectConfig.preset_minimal()
        source = "explicit"

    launch_options: dict[str, JSONValue] = {}
    if config.user_agent:
        launch_options["user_agent"] = config.user_agent

    context_options: dict[str, JSONValue] = {}
    if config.locale != _DEFAULT_LOCALE:
        context_options["locale"] = config.locale
    if config.timezone:
        context_options["timezone_id"] = config.timezone

    checks: list[str] = []
    if config.user_agent:
        checks.append("user_agent")
    checks.extend(("webgl", "hardware_concurrency", "device_memory", "locale"))
    if config.timezone:
        checks.append("timezone")
    screen_values = (
        config.screen_width,
        config.screen_height,
        config.screen_avail_width,
        config.screen_avail_height,
        config.screen_avail_top,
        config.screen_avail_left,
        config.device_pixel_ratio,
    )
    if any(value is not None for value in screen_values):
        checks.append("screen")

    return AntidetectPlan(
        config=config,
        source=source,
        launch_options=launch_options,
        context_options=context_options,
        init_scripts=(config.get_init_script(),),
        header_policy={},
        post_launch_checks=tuple(checks),
        required_capabilities=("antidetect",),
        warnings=(),
    )


__all__ = ["AntidetectApplyReport", "AntidetectPlan", "build_antidetect_plan"]
