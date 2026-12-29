"""Тесты плагина глубокой маскировки для chutils.plugins."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import browser_stealth.plugin as plugin_module
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.plugin import BrowserStealthPlugin, BrowserStealthPluginImpl


@pytest.fixture
def plugin() -> BrowserStealthPluginImpl:
    """Возвращает экземпляр реализации плагина."""
    return BrowserStealthPluginImpl()


def test_plugin_name_and_interface(plugin: BrowserStealthPluginImpl) -> None:
    """Плагин имеет ожидаемое имя и реализует интерфейс."""
    assert plugin.name == "browser_stealth"
    assert isinstance(plugin, BrowserStealthPlugin)


def test_apply_playwright_without_kwargs_uses_minimal_preset(
    monkeypatch: pytest.MonkeyPatch, plugin: BrowserStealthPluginImpl
) -> None:
    """Без аргументов Playwright получает preset_minimal."""
    calls: list[tuple[Any, Any]] = []

    async def fake_apply(context: Any, config: AntidetectConfig | None = None) -> None:
        calls.append((context, config))

    monkeypatch.setattr(plugin_module, "apply_antidetect_playwright", fake_apply)
    context = object()

    plugin.apply_playwright(context)

    assert len(calls) == 1
    assert calls[0][0] is context
    config = calls[0][1]
    assert config.stealth_minimal is True
    assert config.session_seed == 1337


def test_apply_playwright_builds_config_from_kwargs_and_accepts_explicit_config(
    monkeypatch: pytest.MonkeyPatch, plugin: BrowserStealthPluginImpl
) -> None:
    """kwargs создают AntidetectConfig, а готовый config передаётся как есть."""
    calls: list[AntidetectConfig] = []

    async def fake_apply(context: Any, config: AntidetectConfig | None = None) -> None:
        assert config is not None
        calls.append(config)

    monkeypatch.setattr(plugin_module, "apply_antidetect_playwright", fake_apply)

    plugin.apply_playwright(object(), stealth_minimal=False, session_seed=42)
    explicit = AntidetectConfig(stealth_minimal=True, session_seed=7)
    plugin.apply_playwright(object(), config=explicit)

    assert calls[0].session_seed == 42
    assert calls[0].stealth_minimal is False
    assert calls[1] is explicit


def test_apply_playwright_schedules_task_when_loop_is_running(
    monkeypatch: pytest.MonkeyPatch, plugin: BrowserStealthPluginImpl
) -> None:
    """Внутри работающего event loop патчи применяются фоновой задачей."""

    async def scenario() -> list[AntidetectConfig]:
        applied: asyncio.Event = asyncio.Event()
        calls: list[AntidetectConfig] = []

        async def fake_apply(context: Any, config: AntidetectConfig | None = None) -> None:
            assert config is not None
            calls.append(config)
            applied.set()

        monkeypatch.setattr(plugin_module, "apply_antidetect_playwright", fake_apply)
        plugin.apply_playwright(object())
        await asyncio.wait_for(applied.wait(), timeout=1.0)
        return calls

    calls = asyncio.run(scenario())

    assert len(calls) == 1
    assert calls[0].stealth_minimal is True


def test_apply_selenium_passes_driver_and_config(
    monkeypatch: pytest.MonkeyPatch, plugin: BrowserStealthPluginImpl
) -> None:
    """Selenium-ветка синхронна и получает driver и готовый config."""
    calls: list[tuple[Any, AntidetectConfig]] = []

    def fake_apply(driver: Any, config: AntidetectConfig | None = None) -> None:
        assert config is not None
        calls.append((driver, config))

    monkeypatch.setattr(plugin_module, "apply_antidetect_selenium", fake_apply)
    driver = object()

    plugin.apply_selenium(driver)
    plugin.apply_selenium(driver, stealth_minimal=False, session_seed=5)

    assert calls[0][0] is driver
    assert calls[0][1].stealth_minimal is True
    assert calls[1][1].session_seed == 5


def test_apply_nodriver_uses_nodriver_preset_or_explicit_config(
    monkeypatch: pytest.MonkeyPatch, plugin: BrowserStealthPluginImpl
) -> None:
    """nodriver без аргументов получает preset_stealth_nodriver."""
    calls: list[AntidetectConfig] = []

    async def fake_apply(tab: Any, config: AntidetectConfig | None = None) -> None:
        assert config is not None
        calls.append(config)

    monkeypatch.setattr(plugin_module, "apply_antidetect_nodriver", fake_apply)
    explicit = AntidetectConfig(stealth_minimal=False, session_seed=99)

    plugin.apply_nodriver(object())
    plugin.apply_nodriver(object(), config=explicit)

    assert calls[0].stealth_minimal is True
    assert calls[0].session_seed == 1337
    assert calls[1] is explicit
