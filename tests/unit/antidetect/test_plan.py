"""Тесты декларативного плана антидетекта."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.plan import (
    AntidetectApplyReport,
    AntidetectPlan,
    build_antidetect_plan,
)
from browser_stealth.exceptions import BrowserSessionConfigurationError
from browser_stealth.fingerprint.models import (
    FingerprintProfile,
    HardwareFingerprint,
    MediaDeviceItem,
    ScreenFingerprint,
    WebGLFingerprint,
)


def test_explicit_config_conversion_is_deterministic() -> None:
    """Явная конфигурация детерминированно превращается в полный план."""
    config = AntidetectConfig(
        webgl_vendor="Intel Inc.",
        webgl_renderer="ANGLE (Intel, Intel UHD Graphics 630)",
        hardware_concurrency=12,
        device_memory=24,
        session_seed="plan-seed",
        user_agent="Mozilla/5.0 plan-agent",
        locale="ru-RU",
        timezone="Europe/Moscow",
        screen_width=1440,
        screen_height=900,
        screen_avail_width=1440,
        screen_avail_height=860,
        screen_avail_top=0,
        screen_avail_left=0,
        device_pixel_ratio=1.25,
        client_hints={"platform": "Windows", "mobile": False, "brands": []},
    )

    plan = build_antidetect_plan(antidetect=config, provider="playwright")
    repeated = build_antidetect_plan(antidetect=config, provider="playwright")

    assert plan.config is config
    assert plan.source == "explicit"
    assert plan.launch_options == {"user_agent": config.user_agent}
    assert plan.context_options == {"locale": "ru-RU", "timezone_id": "Europe/Moscow"}
    assert plan.init_scripts == (config.get_init_script(),)
    assert plan.header_policy == {}
    assert plan.post_launch_checks == (
        "user_agent",
        "webgl",
        "hardware_concurrency",
        "device_memory",
        "locale",
        "timezone",
        "screen",
    )
    assert plan.required_capabilities == ("antidetect",)
    assert plan.warnings == ()
    assert repeated.model_dump() == plan.model_dump()


def test_fingerprint_conversion_uses_profile_values() -> None:
    """Профиль полностью передаётся через существующий to_antidetect_config."""
    fingerprint = FingerprintProfile(
        seed="fingerprint-plan",
        os="linux",
        locale="ru-RU",
        user_agent="Mozilla/5.0 Linux plan-agent",
        webgl=WebGLFingerprint(
            vendor="Intel Inc.",
            renderer="ANGLE (Intel, Mesa Intel HD Graphics 6300)",
        ),
        screen=ScreenFingerprint(
            width=1600,
            height=1000,
            avail_width=1600,
            avail_height=960,
            avail_top=20,
            avail_left=0,
            device_pixel_ratio=1.5,
        ),
        hardware=HardwareFingerprint(concurrency=10, memory_gb=32),
        media_devices=[
            MediaDeviceItem(
                kind="audioinput",
                label="Microphone",
                device_id="mic-id",
                group_id="mic-group",
            )
        ],
        client_hints={"platform": "Linux", "mobile": False, "brands": []},
    )
    expected = fingerprint.to_antidetect_config()

    plan = build_antidetect_plan(fingerprint=fingerprint, provider="nodriver")

    assert plan.config == expected
    assert plan.config.media_devices == [fingerprint.media_devices[0].model_dump()]
    assert plan.source == "fingerprint"
    assert plan.launch_options == {"user_agent": fingerprint.user_agent}
    assert plan.context_options == {"locale": "ru-RU"}
    assert plan.init_scripts == (expected.get_init_script(),)
    assert plan.post_launch_checks == (
        "user_agent",
        "webgl",
        "hardware_concurrency",
        "device_memory",
        "locale",
        "screen",
    )


def test_fingerprint_and_explicit_config_are_ambiguous() -> None:
    """Одновременные источники конфигурации отклоняются до построения плана."""
    with pytest.raises(BrowserSessionConfigurationError, match="fingerprint.*antidetect"):
        build_antidetect_plan(
            fingerprint=FingerprintProfile(),
            antidetect=AntidetectConfig(),
            provider="playwright",
        )


@pytest.mark.parametrize(
    ("provider", "expected_source"),
    [
        ("nodriver", "nodriver"),
        ("playwright", "minimal"),
        ("selenium", "minimal"),
        ("camoufox", "minimal"),
        ("bidi", "minimal"),
        ("unknown", "minimal"),
    ],
)
def test_provider_defaults_are_selected_centrally(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    expected_source: str,
) -> None:
    """Для nodriver выбран stealth-пресет, для остальных провайдеров — minimal."""
    calls: list[str] = []

    def stealth_nodriver(cls: type[AntidetectConfig]) -> AntidetectConfig:
        calls.append("nodriver")
        return cls(session_seed="nodriver-default")

    def minimal(cls: type[AntidetectConfig]) -> AntidetectConfig:
        calls.append("minimal")
        return cls(session_seed="minimal-default")

    monkeypatch.setattr(AntidetectConfig, "preset_stealth_nodriver", classmethod(stealth_nodriver))
    monkeypatch.setattr(AntidetectConfig, "preset_minimal", classmethod(minimal))

    plan = build_antidetect_plan(provider=provider)

    assert calls == [expected_source]
    assert plan.config.session_seed == f"{expected_source}-default"
    assert plan.source == "explicit"


def test_default_options_stay_minimal() -> None:
    """Значения по умолчанию не добавляют лишние опции или проверки."""
    plan = build_antidetect_plan(antidetect=AntidetectConfig(), provider="playwright")

    assert plan.launch_options == {}
    assert plan.context_options == {}
    assert plan.header_policy == {}
    assert plan.post_launch_checks == (
        "webgl",
        "hardware_concurrency",
        "device_memory",
        "locale",
    )


def test_dtos_have_json_safe_round_trips() -> None:
    """План и отчёт сериализуются в JSON и восстанавливаются без потери данных."""
    plan = build_antidetect_plan(
        antidetect=AntidetectConfig(user_agent="plan-agent", locale="de-DE"),
        provider="playwright",
    )
    report = AntidetectApplyReport(
        state="failed",
        applied=("launch.user_agent",),
        skipped=("context.timezone_id",),
        failed=("init_script",),
        warnings=("Предупреждение адаптера",),
        reason="Ошибка применения",
    )

    plan_payload = json.loads(plan.model_dump_json())
    report_payload = json.loads(report.model_dump_json())

    assert AntidetectPlan.model_validate(plan_payload) == plan
    assert AntidetectApplyReport.model_validate(report_payload) == report
    assert json.loads(json.dumps(plan.model_dump(mode="json"))) == plan_payload


def test_dtos_are_frozen_and_forbid_extra_fields() -> None:
    """Изменение полей и неизвестные поля запрещены обеими моделями."""
    plan = build_antidetect_plan(antidetect=AntidetectConfig(), provider="nodriver")
    report = AntidetectApplyReport(state="skipped", reason="Не поддерживается")

    with pytest.raises(ValidationError, match="frozen_instance"):
        setattr(plan, "source", "fingerprint")
    with pytest.raises(ValidationError, match="frozen_instance"):
        setattr(report, "state", "applied")
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AntidetectPlan.model_validate({**plan.model_dump(), "unexpected": True})
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AntidetectApplyReport.model_validate({**report.model_dump(), "unexpected": True})
