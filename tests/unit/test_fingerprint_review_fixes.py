"""Регрессионные тесты исправлений fingerprint: client hints, браузер, память, архивы."""

from __future__ import annotations

import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.fingerprint import external as external_module
from browser_stealth.fingerprint import synthesizer as synthesizer_module
from browser_stealth.fingerprint.chromium_cpp import _safe_extract_tar_xz
from browser_stealth.fingerprint.external import BrowserForgeProvider, _parse_client_hints_headers
from browser_stealth.fingerprint.synthesizer import FingerprintSynthesizer


def test_parse_client_hints_headers_normalizes_browserforge_headers() -> None:
    """Заголовки browserforge превращаются в структуру {brands, platform, mobile}."""
    headers = {
        "sec-ch-ua": '"Chromium";v="123", "Not:A-Brand";v="99", "Google Chrome";v="123"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "user-agent": "Mozilla/5.0",
    }

    hints = _parse_client_hints_headers(headers)

    assert hints["platform"] == "Windows"
    assert hints["mobile"] is False
    assert hints["brands"] == [
        {"brand": "Chromium", "version": "123"},
        {"brand": "Not:A-Brand", "version": "99"},
        {"brand": "Google Chrome", "version": "123"},
    ]


def test_parse_client_hints_headers_handles_missing_and_invalid_input() -> None:
    """Не-словарь и пустые заголовки дают пустой результат; mobile разбирается."""
    assert _parse_client_hints_headers(None) == {}
    assert _parse_client_hints_headers("bad") == {}
    hints = _parse_client_hints_headers({"sec-ch-ua-mobile": "?1"})
    assert hints == {"mobile": True}


def test_browserforge_provider_returns_normalized_client_hints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BrowserForgeProvider кладёт в профиль нормализованные client_hints."""
    raw_fp = SimpleNamespace(
        navigator=SimpleNamespace(
            userAgent="Mozilla/5.0",
            hardwareConcurrency=8,
            deviceMemory=8,
        ),
        screen=SimpleNamespace(
            width=1920,
            height=1080,
            availWidth=1920,
            availHeight=1040,
            devicePixelRatio=1.0,
            colorDepth=24,
        ),
        videoCard=SimpleNamespace(vendor="Google Inc. (NVIDIA)", renderer="ANGLE"),
        headers={
            "sec-ch-ua": '"Chromium";v="123", "Google Chrome";v="123"',
            "sec-ch-ua-platform": '"macOS"',
            "sec-ch-ua-mobile": "?0",
        },
    )

    class FakeGenerator:
        def __init__(self, browser: str, os: str) -> None:
            self.browser = browser
            self.os = os

        def generate(self) -> Any:
            return raw_fp

    monkeypatch.setattr(external_module, "_ensure_browserforge", lambda: None)
    monkeypatch.setattr(external_module, "FingerprintGenerator", FakeGenerator)

    profile = BrowserForgeProvider(browser="chrome", os="macos").generate()

    assert profile.client_hints["platform"] == "macOS"
    assert profile.client_hints["brands"][0] == {"brand": "Chromium", "version": "123"}
    assert "sec-ch-ua" not in profile.client_hints


def test_synthesizer_passes_browser_to_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Параметр browser доходит до BrowserForgeProvider и FpgenProvider."""
    captured: list[tuple[str, str]] = []

    class FakeProvider:
        def __init__(self, browser: str = "chrome", os: str = "windows", **kwargs: Any) -> None:
            captured.append((browser, os))

        def generate(self, seed: int | str | None = None) -> Any:
            return SimpleNamespace(os=self.os if hasattr(self, "os") else "windows")

    monkeypatch.setattr(synthesizer_module, "BrowserForgeProvider", FakeProvider)
    monkeypatch.setattr(synthesizer_module, "FpgenProvider", FakeProvider)

    synthesizer = FingerprintSynthesizer(mode="browserforge", os_target="macos", browser="firefox")
    synthesizer.synthesize(1)

    assert captured == [("firefox", "macos")]


def test_antidetect_js_caps_device_memory_at_eight() -> None:
    """JS-инъекция ограничивает navigator.deviceMemory значением 8 при RAM больше 8."""
    from browser_stealth.antidetect.scripts import _get_antidetect_js

    script = _get_antidetect_js(device_memory=32)

    assert "() => 8, 'get deviceMemory'" in script


def test_config_from_browserforge_passes_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """AntidetectConfig.from_browserforge передаёт browser в синтезатор."""

    class FakeSynthesizer:
        def __init__(self, mode: str, os_target: str, browser: str = "chrome") -> None:
            self.mode = mode
            self.os_target = os_target
            self.browser = browser

        def synthesize(self, seed: Any) -> Any:
            assert self.browser == "firefox"
            return SimpleNamespace(to_antidetect_config=lambda **kwargs: ("ok", kwargs))

    monkeypatch.setattr("browser_stealth.fingerprint.FingerprintSynthesizer", FakeSynthesizer)

    result = AntidetectConfig.from_browserforge(seed=1, browser="firefox", os="linux")

    assert result == ("ok", {"stealth_minimal": True})


def test_safe_extract_tar_xz_rejects_symlink(tmp_path: Path) -> None:
    """tar.xz с символической ссылкой отклоняется, файлы не создаются."""
    archive = tmp_path / "payload.tar.xz"
    with tarfile.open(archive, "w:xz") as tf:
        info = tarfile.TarInfo(name="link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    dest = tmp_path / "dest"
    dest.mkdir()

    with pytest.raises(RuntimeError):
        _safe_extract_tar_xz(archive, dest)

    assert not (dest / "link").exists()


def test_safe_extract_tar_xz_extracts_regular_file(tmp_path: Path) -> None:
    """Обычный файл из tar.xz безопасно извлекается."""
    import io

    archive = tmp_path / "ok.tar.xz"
    payload = b"hello"
    with tarfile.open(archive, "w:xz") as tf:
        info = tarfile.TarInfo(name="sub/file.txt")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    dest = tmp_path / "dest"
    dest.mkdir()

    _safe_extract_tar_xz(archive, dest)

    assert (dest / "sub" / "file.txt").read_bytes() == payload
