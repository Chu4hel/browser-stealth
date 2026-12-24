"""Регрессионные тесты исправлений antidetect: iOS-гейтинг, локаль, таймзона, Client Hints."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.core import (
    apply_antidetect_playwright,
    apply_antidetect_selenium,
)
from browser_stealth.antidetect.scripts import _get_antidetect_js
from browser_stealth.fingerprint.procedural import ProceduralSynthesizer


def test_ios_preset_gates_chromium_only_apis() -> None:
    """iOS-пресет не внедряет Chrome-only API: window.chrome, deviceMemory, connection, hints."""
    ios_js = _get_antidetect_js(is_ios=True)

    assert "if (!true && typeof window !== 'undefined')" in ios_js
    assert "const clientHintsData = null;" in ios_js
    assert "clientHintsData && !true" in ios_js
    assert "!true && !navigator.connection" in ios_js
    assert "!true && !navigator.getBattery" in ios_js
    assert "Object.defineProperty(navigator, 'deviceMemory'" in ios_js
    assert "if (!true) {" in ios_js

    chromium_js = _get_antidetect_js(is_ios=False)
    assert "if (!false && typeof window !== 'undefined')" in chromium_js


def test_locale_synchronizes_navigator_language() -> None:
    """Локаль профиля переопределяет navigator.language и languages."""
    js = _get_antidetect_js(locale="ru-RU")

    assert 'const __localeValue = "ru-RU"' in js
    assert "'get language'" in js
    assert "'get languages'" in js


def test_timezone_patches_intl_and_date_offset() -> None:
    """Таймзона патчит и resolvedOptions, и Date.prototype.getTimezoneOffset."""
    js = _get_antidetect_js(timezone="America/New_York")

    assert 'const targetTimezone = "America/New_York"' in js
    assert "getTimezoneOffset" in js
    assert "resolvedOptions" in js


def test_client_hints_high_entropy_values_use_brand_and_platform_defaults() -> None:
    """getHighEntropyValues берёт версию из Chrome-бренда и дефолты платформы."""
    hints = {
        "brands": [{"brand": "Google Chrome", "version": "124"}],
        "platform": "macOS",
        "mobile": False,
    }
    js = _get_antidetect_js(client_hints=hints)

    assert "chFullVersion" in js
    assert "uaFullVersion: chFullVersion" in js
    assert "architecture: chArchitecture" in js
    assert "platformVersion: chPlatformVersion" in js
    assert "brands[2]" not in js


def test_webrtc_onicecandidate_preserves_native_descriptor() -> None:
    """WebRTC-патч сохраняет нативный дескриптор onicecandidate и removeEventListener."""
    js = _get_antidetect_js()

    assert "origOnIceDescriptor" in js
    assert "origOnIceDescriptor.set.call(pc, wrappedHandler)" in js
    assert "listenerMap" in js
    assert "'removeEventListener'" in js


def test_error_capture_stack_trace_is_masked_as_native() -> None:
    """Error.captureStackTrace маскируется в Function.prototype.toString."""
    js = _get_antidetect_js()

    assert "customToStringMap.set(Error.captureStackTrace, 'captureStackTrace')" in js


def test_antidetect_exports_clipboard_helpers() -> None:
    """Публичные clipboard-функции присутствуют в __all__ пакета antidetect."""
    from browser_stealth import antidetect

    assert "SET_COPIED_CLIPBOARD_JS" in antidetect.__all__
    assert "set_isolated_clipboard_text" in antidetect.__all__
    assert callable(antidetect.set_isolated_clipboard_text)
    assert isinstance(antidetect.SET_COPIED_CLIPBOARD_JS, str)


def test_color_depth_is_mapped_from_config_and_profile() -> None:
    """color_depth попадает из профиля в конфиг и в JS-инъекцию."""
    js = AntidetectConfig(color_depth=32).get_init_script()

    assert "colorDepth: 32" in js
    assert "pixelDepth: 32" in js

    profile = ProceduralSynthesizer(os_target="windows").synthesize(1)
    assert profile.to_antidetect_config().color_depth == profile.screen.color_depth


class _FakeCdpSession:
    """Fake CDP-сессия для проверки Emulation.setTimezoneOverride."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    async def send(self, method: str, params: Any = None) -> None:
        """Запоминает отправленную CDP-команду."""
        self.sent.append((method, params))


class _FakePlaywrightContext:
    """Fake Playwright BrowserContext."""

    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.session = _FakeCdpSession()

    async def add_init_script(self, script: str) -> None:
        """Запоминает переданный init-скрипт."""
        self.scripts.append(script)

    def pages(self) -> list[object]:
        """Возвращает одну фиктивную страницу."""
        return [object()]

    async def new_cdp_session(self, page: object) -> _FakeCdpSession:
        """Возвращает общую fake CDP-сессию."""
        return self.session


def test_playwright_adapter_passes_user_agent_and_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Playwright-адаптер применяет user_agent из config и таймзону через CDP."""
    monkeypatch.setattr("browser_stealth.antidetect.core._ensure_playwright", lambda: None)
    context = _FakePlaywrightContext()
    config = AntidetectConfig(user_agent="UA-Test/1.0", timezone="Europe/Berlin")

    asyncio.run(apply_antidetect_playwright(context, config=config))

    assert "UA-Test/1.0" in context.scripts[0]
    assert context.session.sent == [
        ("Emulation.setTimezoneOverride", {"timezoneId": "Europe/Berlin"})
    ]


def test_playwright_adapter_without_config_uses_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Playwright-адаптер без config прокидывает user_agent в JS-генератор."""
    monkeypatch.setattr("browser_stealth.antidetect.core._ensure_playwright", lambda: None)
    context = _FakePlaywrightContext()

    asyncio.run(apply_antidetect_playwright(context, user_agent="UA-NoConfig"))

    assert "UA-NoConfig" in context.scripts[0]


class _FakeSeleniumDriver:
    """Fake Selenium WebDriver, записывающий CDP-команды."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail = fail

    def execute_cdp_cmd(self, method: str, params: Any) -> None:
        """Запоминает CDP-команду или падает при fail=True."""
        if self.fail:
            raise RuntimeError("cdp error")
        self.calls.append((method, params))


def test_selenium_adapter_applies_timezone_and_wraps_initial_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selenium-адаптер применяет таймзону и UA через CDP."""
    monkeypatch.setattr("browser_stealth.antidetect.core._ensure_selenium", lambda: None)
    driver = _FakeSeleniumDriver()
    config = AntidetectConfig(user_agent="UA-Sel", timezone="Asia/Tokyo")

    apply_antidetect_selenium(driver, config=config, strict=False)

    methods = [method for method, _ in driver.calls]
    assert "Emulation.setUserAgentOverride" in methods
    assert "Emulation.setTimezoneOverride" in methods
    timezone_call = next(
        params for method, params in driver.calls if method == "Emulation.setTimezoneOverride"
    )
    assert timezone_call == {"timezoneId": "Asia/Tokyo"}


def test_selenium_adapter_strict_raises_on_initial_cdp_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """При strict=True ошибка первых CDP-команд пробрасывается, при strict=False — нет."""
    monkeypatch.setattr("browser_stealth.antidetect.core._ensure_selenium", lambda: None)

    with pytest.raises(RuntimeError):
        apply_antidetect_selenium(_FakeSeleniumDriver(fail=True), strict=True)

    apply_antidetect_selenium(_FakeSeleniumDriver(fail=True), strict=False)
