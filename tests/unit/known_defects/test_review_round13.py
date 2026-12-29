"""Регрессионные тесты на замечания CodeRabbit раунда 13 (PR #7)."""

from __future__ import annotations

from browser_stealth.antidetect import AntidetectConfig
from browser_stealth.antidetect.scripts import DEFAULT_WEBGL_RENDERER, DEFAULT_WEBGL_VENDOR


def test_full_mode_keeps_default_webgl_spoof() -> None:
    """В полном режиме неявные значения WebGL по умолчанию продолжают подменяться."""
    script = AntidetectConfig(stealth_minimal=False).get_init_script()

    assert DEFAULT_WEBGL_VENDOR in script
    assert DEFAULT_WEBGL_RENDERER in script


def test_minimal_mode_skips_default_webgl_without_explicit_values() -> None:
    """В минимальном режиме незаданные WebGL-значения не навязываются."""
    script = AntidetectConfig(stealth_minimal=True).get_init_script()

    assert DEFAULT_WEBGL_VENDOR not in script
    assert DEFAULT_WEBGL_RENDERER not in script


def test_minimal_mode_uses_explicit_webgl_values() -> None:
    """В минимальном режиме явно заданные WebGL-значения подставляются."""
    script = AntidetectConfig(
        stealth_minimal=True,
        webgl_vendor="Custom Vendor",
        webgl_renderer="Custom Renderer",
    ).get_init_script()

    assert "Custom Vendor" in script
    assert "Custom Renderer" in script
