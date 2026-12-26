"""Тесты синтезатора цифровой личности (Fingerprint Synthesizer Engine)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import sys
import tarfile
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self
from unittest.mock import MagicMock, patch

import pytest
from pytest_mock import MockerFixture

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.fingerprint import (
    Installation,
    PruneResult,
    auto_update_fingerprint_chromium_if_due,
    discover_fingerprint_chromium_executable,
    install_fingerprint_chromium,
    list_fingerprint_chromium_installations,
    prune_fingerprint_chromium,
    uninstall_fingerprint_chromium,
    update_fingerprint_chromium,
)
from browser_stealth.fingerprint.external import BrowserForgeProvider, FpgenProvider
from browser_stealth.fingerprint.models import (
    FingerprintProfile,
)
from browser_stealth.fingerprint.synthesizer import FingerprintSynthesizer


def test_procedural_synthesizer_determinism() -> None:
    """Проверяет детерминированность генерации отпечатка от одного сида."""
    synthesizer = FingerprintSynthesizer(mode="procedural")
    seed = "alice_profile_42"

    fp1 = synthesizer.synthesize(seed)
    fp2 = synthesizer.synthesize(seed)

    assert fp1.webgl.renderer == fp2.webgl.renderer
    assert fp1.webgl.vendor == fp2.webgl.vendor
    assert fp1.hardware.concurrency == fp2.hardware.concurrency
    assert fp1.hardware.memory_gb == fp2.hardware.memory_gb
    assert fp1.screen.width == fp2.screen.width
    assert fp1.screen.height == fp2.screen.height
    assert fp1.screen.avail_height == fp2.screen.avail_height
    assert fp1.screen.device_pixel_ratio == fp2.screen.device_pixel_ratio
    assert fp1.audio.noise_factor == fp2.audio.noise_factor
    assert len(fp1.media_devices) == len(fp2.media_devices)
    if fp1.media_devices:
        assert fp1.media_devices[0].device_id == fp2.media_devices[0].device_id


def test_procedural_synthesizer_different_seeds() -> None:
    """Проверяет, что разные сиды генерируют разные комбинации параметров."""
    synthesizer = FingerprintSynthesizer(mode="procedural")

    fp1 = synthesizer.synthesize("seed_alpha_1")
    fp2 = synthesizer.synthesize("seed_beta_2")

    # Комбинаторный отпечаток должен отличаться хотя бы по части ключевых параметров
    is_different = (
        fp1.webgl.renderer != fp2.webgl.renderer
        or fp1.hardware.concurrency != fp2.hardware.concurrency
        or fp1.hardware.memory_gb != fp2.hardware.memory_gb
        or fp1.screen.width != fp2.screen.width
        or fp1.audio.noise_factor != fp2.audio.noise_factor
    )
    assert is_different


def test_procedural_synthesizer_hardware_consistency() -> None:
    """Проверяет физическую согласованность слоев железа (Tier Matrix)."""
    synthesizer = FingerprintSynthesizer(mode="procedural")

    angle_regex = re.compile(
        r"^ANGLE \([A-Za-z0-9\s]+, [A-Za-z0-9\(\)\s\-]+ Direct3D11 vs_5_0 ps_5_0, D3D11-31\.0\.\d+\.\d+\)$"
    )

    for i in range(50):
        fp = synthesizer.synthesize(f"consistency_test_seed_{i}")

        # 1. Валидный синтаксис ANGLE Direct3D11
        assert angle_regex.match(fp.webgl.renderer), f"Невалидный ANGLE: {fp.webgl.renderer}"

        # 2. Согласованность экрана и панели задач
        assert fp.screen.avail_height < fp.screen.height, (
            "Панель задач должна уменьшать availHeight"
        )
        assert fp.screen.avail_width == fp.screen.width
        assert fp.screen.device_pixel_ratio in (1.0, 1.25, 1.5, 1.75, 2.0)

        # 3. Согласованность High-End GPU с памятью и процессором
        if any(top_gpu in fp.webgl.renderer for top_gpu in ("RTX 4090", "RTX 4080", "RX 7900 XTX")):
            assert fp.hardware.memory_gb >= 16, "Топовый GPU не может работать с < 16 ГБ RAM"
            assert fp.hardware.concurrency >= 12, "Топовый GPU не может работать с < 12 ядрами CPU"

        # 4. Согласованность встроенной графики
        if "Iris" in fp.webgl.renderer or "UHD Graphics" in fp.webgl.renderer:
            assert fp.hardware.concurrency <= 16, (
                "Ноутбучная встроенная графика не должна иметь > 16 ядер"
            )


def test_fingerprint_profile_serialization(tmp_path: Path) -> None:
    """Проверяет сериализацию и восстановление профиля из файла JSON."""
    synthesizer = FingerprintSynthesizer(mode="procedural")
    original = synthesizer.synthesize("save_load_seed")

    save_file = tmp_path / "fingerprint.json"
    original.save_to_file(save_file)

    loaded = FingerprintProfile.from_file(save_file)

    assert loaded.seed == original.seed
    assert loaded.webgl.renderer == original.webgl.renderer
    assert loaded.hardware.concurrency == original.hardware.concurrency
    assert loaded.screen.width == original.screen.width
    assert loaded.source == original.source


def test_antidetect_config_from_fingerprint() -> None:
    """Проверяет интеграцию FingerprintProfile с AntidetectConfig."""
    synthesizer = FingerprintSynthesizer(mode="procedural")
    fp = synthesizer.synthesize("integration_seed")

    config = fp.to_antidetect_config(stealth_minimal=False)

    assert isinstance(config, AntidetectConfig)
    assert config.webgl_renderer == fp.webgl.renderer
    assert config.webgl_vendor == fp.webgl.vendor
    assert config.hardware_concurrency == fp.hardware.concurrency
    assert config.device_memory == fp.hardware.memory_gb
    assert config.client_hints == fp.client_hints
    assert config.stealth_minimal is False


def test_antidetect_config_from_seed() -> None:
    """Проверяет фабричный метод AntidetectConfig.from_seed()."""
    config1 = AntidetectConfig.from_seed("user_profile_1")
    config2 = AntidetectConfig.from_seed("user_profile_1")

    assert config1.webgl_renderer == config2.webgl_renderer
    assert config1.hardware_concurrency == config2.hardware_concurrency
    assert config1.device_memory == config2.device_memory
    assert config1.session_seed == "user_profile_1"


def test_browserforge_not_installed_raises_optional_dependency_error(
    mocker: MockerFixture,
) -> None:
    """Проверяет, что при отсутствии browserforge выбрасывается OptionalDependencyError."""
    import importlib.util

    orig_find_spec = importlib.util.find_spec

    def mock_spec(name: str, package: str | None = None) -> Any:
        if name == "browserforge":
            return None
        return orig_find_spec(name, package)

    mocker.patch("importlib.util.find_spec", side_effect=mock_spec)

    with pytest.raises(OptionalDependencyError, match="browserforge") as exc_info:
        AntidetectConfig.from_browserforge()

    assert exc_info.value.hint == 'Выполните pip install "browser-stealth[fingerprint]"'


def test_browserforge_mock_provider(mocker: MockerFixture) -> None:
    """Проверяет адаптер BrowserForgeProvider при установленной библиотеке."""
    mock_fg_instance = MagicMock()
    mock_fp = MagicMock()
    mock_fp.navigator.userAgent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0"
    mock_fp.navigator.hardwareConcurrency = 16
    mock_fp.navigator.deviceMemory = 32
    mock_fp.screen.width = 2560
    mock_fp.screen.height = 1440
    mock_fp.screen.availHeight = 1392
    mock_fp.screen.availWidth = 2560
    mock_fp.screen.colorDepth = 24
    mock_fp.screen.devicePixelRatio = 1.25
    mock_fp.videoCard.vendor = "Google Inc. (NVIDIA)"
    mock_fp.videoCard.renderer = (
        "ANGLE (NVIDIA, NVIDIA GeForce RTX 4070 Direct3D11 vs_5_0 ps_5_0, D3D11-31.0.15.5186)"
    )
    mock_fp.headers = {"sec-ch-ua-platform": '"Windows"'}

    mock_fg_instance.generate.return_value = mock_fp

    with patch(
        "browser_stealth.fingerprint.external.FingerprintGenerator",
        return_value=mock_fg_instance,
        create=True,
    ):
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            synthesizer = FingerprintSynthesizer(mode="browserforge")
            fp = synthesizer.synthesize()

            assert fp.source == "browserforge"
            assert fp.webgl.renderer == mock_fp.videoCard.renderer
            assert fp.hardware.concurrency == 16
            assert fp.hardware.memory_gb == 32
            assert fp.screen.width == 2560
            assert fp.screen.avail_height == 1392


def test_availability_helpers() -> None:
    """Проверяет статические методы проверки доступности сторонних библиотек."""
    assert isinstance(FingerprintSynthesizer.is_browserforge_available(), bool)
    assert isinstance(FingerprintSynthesizer.is_fpgen_available(), bool)


def test_browserforge_seed_determinism() -> None:
    """Проверяет детерминированность BrowserForgeProvider по сиду и изоляцию PRNG."""
    if not FingerprintSynthesizer.is_browserforge_available():
        pytest.skip("browserforge не установлен в тестовом окружении")

    import random

    random.seed(12345)
    _ = random.random()

    provider = BrowserForgeProvider(browser="chrome", os="windows")
    fp1 = provider.generate(seed="deterministic_acc_1")

    # Имитируем стороннюю работу с random в приложении
    _ = random.random()

    fp2 = provider.generate(seed="deterministic_acc_1")

    # Профиль должен быть идентичным по сиду
    assert fp1.user_agent == fp2.user_agent
    assert fp1.webgl.renderer == fp2.webgl.renderer
    assert fp1.screen.width == fp2.screen.width
    assert fp1.screen.height == fp2.screen.height
    assert fp1.hardware.concurrency == fp2.hardware.concurrency

    # Проверяем, что генерация с другим сидом отличается
    fp3 = provider.generate(seed="different_acc_999999")
    # Должен сгенерироваться другой экран или рендерер/UA
    assert (
        fp1.screen.width != fp3.screen.width
        or fp1.screen.height != fp3.screen.height
        or fp1.webgl.renderer != fp3.webgl.renderer
        or fp1.hardware.concurrency != fp3.hardware.concurrency
    )


def test_synthesizer_get_or_create(tmp_path: Path) -> None:
    """Проверяет автоматическое кэширование и сохранение профилей на диск через get_or_create."""
    synthesizer = FingerprintSynthesizer(mode="procedural")

    # 1. Первый вызов: профиля на диске нет, он должен сгенерироваться и сохраниться
    fp1 = synthesizer.get_or_create(seed="alpha_user", storage_dir=tmp_path)
    expected_file = tmp_path / "alpha_user.json"
    assert expected_file.exists()

    # 2. Второй вызов: профиль должен загрузиться из существующего файла
    fp2 = synthesizer.get_or_create(seed="alpha_user", storage_dir=tmp_path)
    assert fp1.webgl.renderer == fp2.webgl.renderer
    assert fp1.screen.width == fp2.screen.width
    assert fp1.hardware.memory_gb == fp2.hardware.memory_gb

    # 3. Модифицируем файл на диске, чтобы убедиться, что читается именно файл
    saved_data = json.loads(expected_file.read_text(encoding="utf-8"))
    saved_data["hardware"]["memory_gb"] = 128
    expected_file.write_text(json.dumps(saved_data), encoding="utf-8")

    fp3 = synthesizer.get_or_create(seed="alpha_user", storage_dir=tmp_path)
    assert fp3.hardware.memory_gb == 128


def test_synthesizer_auto_mode_with_seed_uses_browserforge_when_available(
    mocker: MockerFixture,
) -> None:
    """Проверяет, что в режиме 'auto' сид передаётся в BrowserForgeProvider, если browserforge установлен."""
    mock_provider = MagicMock()
    mock_fp = MagicMock()
    mock_provider.generate.return_value = mock_fp

    mocker.patch("importlib.util.find_spec", return_value=MagicMock())
    mocker.patch(
        "browser_stealth.fingerprint.synthesizer.BrowserForgeProvider",
        return_value=mock_provider,
    )

    synthesizer = FingerprintSynthesizer(mode="auto")
    result = synthesizer.synthesize(seed="user_seed_123")

    mock_provider.generate.assert_called_once_with("user_seed_123")
    assert result is mock_fp


def test_synthesizer_auto_mode_fallback_on_browserforge_error(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Проверяет fallback на процедурный генератор при ошибке в browserforge."""
    mocker.patch("importlib.util.find_spec", return_value=MagicMock())
    mocker.patch(
        "browser_stealth.fingerprint.synthesizer.BrowserForgeProvider.generate",
        side_effect=RuntimeError("BrowserForge internal error"),
    )

    synthesizer = FingerprintSynthesizer(mode="auto")
    result = synthesizer.synthesize(seed="user_seed_456")

    assert result.source == "procedural"
    assert result.seed == "user_seed_456"
    assert "BrowserForge завершился ошибкой" in caplog.text


@pytest.mark.parametrize("package_available", [True, False])
def test_fpgen_mode_uses_provider_when_package_available(
    mocker: MockerFixture,
    package_available: bool,
) -> None:
    """Режим fpgen работает при наличии пакета и не делает fallback при его отсутствии."""
    mocker.patch(
        "importlib.util.find_spec",
        return_value=MagicMock() if package_available else None,
    )

    if package_available:
        fake_provider = MagicMock()
        fake_profile = MagicMock(source="fpgen")
        fake_provider.generate.return_value = fake_profile
        mocker.patch(
            "browser_stealth.fingerprint.synthesizer.FpgenProvider",
            return_value=fake_provider,
        )
        synthesizer = FingerprintSynthesizer(mode="fpgen")
        profile = synthesizer.synthesize("seed-fpgen-1")
        assert profile.source == "fpgen"
        fake_provider.generate.assert_called_once_with("seed-fpgen-1")
    else:
        with pytest.raises(OptionalDependencyError, match="fpgen"):
            FingerprintSynthesizer(mode="fpgen").synthesize("seed-fpgen-1")


@pytest.mark.skipif(
    importlib.util.find_spec("fpgen") is None, reason="необязательный пакет fpgen не установлен"
)
def test_fpgen_seed_determinism() -> None:
    """Проверяет детерминированность FpgenProvider по сиду и изоляцию PRNG."""
    import random

    random.seed(12345)
    _ = random.random()

    provider = FpgenProvider(browser="chrome", os="windows", locale="ru-RU")
    fp1 = provider.generate(seed="deterministic_acc_1")

    # Имитируем стороннюю работу с random в приложении
    _ = random.random()

    fp2 = provider.generate(seed="deterministic_acc_1")

    assert fp1 == fp2, "Профили по одному сиду должны совпадать"
    fp3 = provider.generate(seed="deterministic_acc_2")
    assert (
        fp1.screen.width != fp3.screen.width
        or fp1.screen.height != fp3.screen.height
        or fp1.webgl.renderer != fp3.webgl.renderer
        or fp1.hardware.concurrency != fp3.hardware.concurrency
    )


@pytest.mark.skipif(
    importlib.util.find_spec("fpgen") is None, reason="необязательный пакет fpgen не установлен"
)
def test_fpgen_os_mismatch_raises_value_error() -> None:
    """Неподдерживаемая моделью fpgen ОС даёт понятную ошибку валидации."""
    provider = FpgenProvider(browser="chrome", os="android")
    with pytest.raises(ValueError, match="не поддерживается моделью fpgen"):
        provider.generate("seed")


@pytest.mark.skipif(
    importlib.util.find_spec("fpgen") is None, reason="необязательный пакет fpgen не установлен"
)
def test_fpgen_locale_fallback_keeps_profile_valid() -> None:
    """Несовместимая с моделью локаль не должна ломать генерацию профиля."""
    provider = FpgenProvider(browser="chrome", os="windows", locale="ru-RU")
    profile = provider.generate("locale-fallback-1")
    assert profile.source == "fpgen"
    assert profile.locale == "ru-RU"
    assert profile.hardware.concurrency > 0
    assert profile.webgl.renderer


def test_unknown_mode_raises_value_error() -> None:
    """Неизвестный режим не должен рассматриваться как auto."""
    with pytest.raises(ValueError, match="Неизвестный режим синтеза"):
        FingerprintSynthesizer(mode="unknown")


def test_mutated_mode_is_validated_before_synthesis() -> None:
    """Публично измененный mode проверяется повторно перед генерацией."""
    synthesizer = FingerprintSynthesizer(mode="procedural")
    synthesizer.mode = "unknown"

    with pytest.raises(ValueError, match="Неизвестный режим синтеза"):
        synthesizer.synthesize("seed")


def test_mutated_unknown_mode_is_validated_before_synthesis() -> None:
    """Неизвестный режим после мутации не попадает в процедурный fallback."""
    synthesizer = FingerprintSynthesizer(mode="procedural")
    synthesizer.mode = "unknown"

    with pytest.raises(ValueError, match="Неизвестный режим синтеза"):
        synthesizer.synthesize("seed")


def test_get_or_create_validates_mode_before_cache_access(tmp_path: Path) -> None:
    """Ошибочный режим не должен ни читать кэш, ни создавать директорию."""
    synthesizer = FingerprintSynthesizer(mode="procedural")
    synthesizer.mode = "unknown"
    cached_file = tmp_path / "cached.json"
    cached_file.write_text("not valid json", encoding="utf-8")
    new_directory = tmp_path / "new"

    with pytest.raises(ValueError, match="Неизвестный режим синтеза"):
        synthesizer.get_or_create("cached", tmp_path)
    assert cached_file.read_text(encoding="utf-8") == "not valid json"

    with pytest.raises(ValueError, match="Неизвестный режим синтеза"):
        synthesizer.get_or_create("new", new_directory)
    assert not new_directory.exists()


def test_auto_mode_logs_missing_browserforge(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Отсутствие browserforge в auto явно фиксируется в логе."""
    mocker.patch("importlib.util.find_spec", return_value=None)
    synthesizer = FingerprintSynthesizer(mode="auto")

    result = synthesizer.synthesize("seed_without_browserforge")

    assert result.source == "procedural"
    assert "BrowserForge не установлен" in caplog.text


def test_explicit_browserforge_does_not_fallback(mocker: MockerFixture) -> None:
    """Ошибка явного browserforge распространяется без процедурного fallback."""
    provider = MagicMock()
    provider.generate.side_effect = RuntimeError("browserforge failed")
    mocker.patch(
        "browser_stealth.fingerprint.synthesizer.BrowserForgeProvider",
        return_value=provider,
    )
    synthesizer = FingerprintSynthesizer(mode="browserforge")
    procedural_synthesize = mocker.patch.object(synthesizer._procedural, "synthesize")

    with pytest.raises(RuntimeError, match="browserforge failed"):
        synthesizer.synthesize("seed")

    procedural_synthesize.assert_not_called()


def test_procedural_uses_centralized_chrome_version_range() -> None:
    """ProceduralProvider использует актуальный диапазон DEFAULT_CHROME_MIN_MAJOR..MAX_MAJOR."""
    import re

    from browser_stealth.fingerprint._chrome_versions import (
        DEFAULT_CHROME_MAX_MAJOR,
        DEFAULT_CHROME_MIN_MAJOR,
        replace_chrome_version,
    )

    fp = FingerprintSynthesizer(mode="procedural").synthesize(seed="chrome_version_check")
    match = re.search(r"Chrome/(\d+)\.", fp.user_agent)
    assert match is not None
    major = int(match.group(1))
    assert DEFAULT_CHROME_MIN_MAJOR <= major <= DEFAULT_CHROME_MAX_MAJOR

    updated = replace_chrome_version(fp.user_agent, "160.0.0.0")
    assert "Chrome/160.0.0.0" in updated


def test_update_chrome_versions_script_parses_release(mocker: MockerFixture) -> None:
    """Проверяет парсинг ответа Chromium Dash и генерацию _chrome_versions.py."""
    import importlib.util
    from pathlib import Path

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "update_chrome_versions.py"
    spec = importlib.util.spec_from_file_location("update_chrome_versions", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fake_resp = MagicMock()
    fake_resp.read.return_value = b'[{"version": "159.0.8154.34"}, {"version": "158.0.8127.108"}]'
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_resp
    mocker.patch("urllib.request.urlopen", return_value=fake_ctx)

    major, full_ver = mod.fetch_latest_chrome_release()
    assert major == 159
    assert full_ver == "159.0.8154.34"

    rendered = mod.render_chrome_versions_module(major=159, full_version="159.0.8154.34", window=4)
    assert "DEFAULT_CHROME_MAJOR: int = 159" in rendered
    assert "DEFAULT_CHROME_MIN_MAJOR: int = 155" in rendered
    assert 'DEFAULT_CHROME_FULL_VERSION: str = "159.0.8154.34"' in rendered


def test_chromium_cpp_args_and_discovery(tmp_path: Path) -> None:
    """Проверяет генерацию флагов fingerprint-chromium и автопоиск бинарника."""
    import sys

    from browser_stealth.fingerprint import (
        build_fingerprint_chromium_args,
        discover_fingerprint_chromium_executable,
        seed_to_chromium_int,
    )

    s1 = seed_to_chromium_int("gem2")
    s2 = seed_to_chromium_int("gem2")
    s3 = seed_to_chromium_int("default")
    assert s1 == s2
    assert s1 > 0
    assert s1 != s3

    args = build_fingerprint_chromium_args(
        "gem2",
        platform="windows",
        brand="Chrome",
        brand_version="148.0.7778.215",
        hardware_concurrency=8,
        timezone="Europe/Berlin",
        locale="de-DE",
        languages=["de-DE", "en-US"],
        disable_spoofing=["font"],
    )
    assert f"--fingerprint={s1}" in args
    assert "--fingerprint-platform=windows" in args
    assert "--fingerprint-brand=Chrome" in args
    assert "--fingerprint-brand-version=148.0.7778.215" in args
    assert "--fingerprint-hardware-concurrency=8" in args
    assert "--timezone=Europe/Berlin" in args
    assert "--lang=de-DE" in args
    assert "--accept-lang=de-DE,en-US" in args
    assert "--disable-spoofing=font" in args

    fp_dir = tmp_path / "browsers" / "fingerprint-chromium"
    fp_dir.mkdir(parents=True)
    fake_exe = fp_dir / ("chrome.exe" if sys.platform.startswith("win") else "chrome")
    fake_exe.write_bytes(b"")
    found = discover_fingerprint_chromium_executable(extra_search_dirs=[tmp_path])
    assert found == str(fake_exe.resolve())


def test_install_fingerprint_chromium_downloads_and_extracts(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    """Проверяет скачивание и распаковку последнего релиза fingerprint-chromium."""
    import io
    import sys
    import tarfile
    import zipfile

    from browser_stealth.fingerprint import install_fingerprint_chromium

    target_dir = tmp_path / "browsers" / "fingerprint-chromium"
    is_win = sys.platform.startswith("win")
    asset_name = (
        "ungoogled-chromium_150.0.7871.186-1.1_windows_x64.zip"
        if is_win
        else "ungoogled-chromium-150.0.7871.186-1-x86_64_linux.tar.xz"
    )
    exe_name = "chrome.exe" if is_win else "chrome"

    archive_buf = io.BytesIO()
    if is_win:
        with zipfile.ZipFile(archive_buf, "w") as zf:
            zf.writestr(f"ungoogled-chromium/{exe_name}", b"MZ_FAKE_CHROME")
    else:
        with tarfile.open(fileobj=archive_buf, mode="w:xz") as tf:
            data = b"ELF_FAKE_CHROME"
            info = tarfile.TarInfo(name=f"ungoogled-chromium/{exe_name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    archive_bytes = archive_buf.getvalue()

    release_json = json.dumps(
        {
            "tag_name": "150.0.7871.186",
            "assets": [
                {
                    "name": asset_name,
                    "browser_download_url": f"https://example.invalid/{asset_name}",
                }
            ],
        }
    ).encode("utf-8")

    api_resp = MagicMock()
    api_resp.read.return_value = release_json
    api_ctx = MagicMock()
    api_ctx.__enter__.return_value = api_resp

    dl_resp = MagicMock()
    dl_resp.headers = {"Content-Length": str(len(archive_bytes))}
    dl_resp.read.side_effect = [archive_bytes, b""]
    dl_ctx = MagicMock()
    dl_ctx.__enter__.return_value = dl_resp

    urlopen_mock = mocker.patch(
        "browser_stealth.fingerprint.chromium_cpp.urllib.request.urlopen",
        side_effect=[api_ctx, dl_ctx],
    )
    if not is_win:
        mocker.patch(
            "browser_stealth.fingerprint.chromium_cpp.platform.machine", return_value="x86_64"
        )

    progress_events: list[tuple[int, int | None, str]] = []
    installed_exe = install_fingerprint_chromium(
        target_dir=target_dir,
        progress_callback=lambda d, t, msg: progress_events.append((d, t, msg)),
    )

    assert Path(installed_exe).is_file()
    assert Path(installed_exe).name == exe_name
    assert urlopen_mock.call_count == 2
    assert any("150.0.7871.186" in msg for _, _, msg in progress_events)

    # Повторный вызов без force=True возвращает уже установленный бинарник без сети
    second_exe = install_fingerprint_chromium(target_dir=target_dir)
    assert second_exe == installed_exe
    assert urlopen_mock.call_count == 2


def test_install_fingerprint_chromium_rejects_path_traversal(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    """Проверяет защиту от path traversal при распаковке архива."""
    import io
    import zipfile

    from browser_stealth.fingerprint.chromium_cpp import _safe_extract_zip

    bad_zip = tmp_path / "bad.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escape.txt", b"evil")
    bad_zip.write_bytes(buf.getvalue())

    with pytest.raises(RuntimeError, match="Небезопасный путь"):
        _safe_extract_zip(bad_zip, tmp_path / "out")


def test_install_fingerprint_chromium_defaults_to_device_dir_and_reuses_discovered(
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    """Проверяет общий каталог по умолчанию и переиспользование уже найденного на устройстве бинарника."""
    from browser_stealth.fingerprint import (
        get_default_fingerprint_chromium_dir,
        install_fingerprint_chromium,
    )

    default_dir = get_default_fingerprint_chromium_dir()
    assert default_dir.name == "fingerprint-chromium"

    fake_device_exe = tmp_path / "chrome.exe"
    fake_device_exe.write_bytes(b"")
    mocker.patch(
        "browser_stealth.fingerprint.chromium_cpp.discover_fingerprint_chromium_executable",
        return_value=str(fake_device_exe),
    )
    urlopen_mock = mocker.patch("browser_stealth.fingerprint.chromium_cpp.urllib.request.urlopen")

    result = install_fingerprint_chromium()
    assert result == str(fake_device_exe)
    assert urlopen_mock.call_count == 0


# --- Менеджер версий fingerprint-chromium ---------------------------------

_INSTALL_MODULE = "browser_stealth.fingerprint.chromium_cpp"
_AUTO_UPDATE_ENV = "FINGERPRINT_CHROMIUM_AUTO_UPDATE"
_IS_WINDOWS = sys.platform.startswith("win")
_EXE_NAME = "chrome.exe" if _IS_WINDOWS else "chrome"
_ASSET_NAME = (
    "fingerprint-chromium_windows_x64.zip"
    if _IS_WINDOWS
    else "fingerprint-chromium_x86_64_linux.tar.xz"
)


class _FakeResponse:
    """Минимальная замена HTTP-ответа urllib с заголовком Content-Length."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._payload[self._offset :]
        else:
            chunk = self._payload[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _build_archive(tag: str) -> bytes:
    """Собирает архив релиза с бинарником внутри каталога ungoogled-chromium."""
    member = f"ungoogled-chromium/{_EXE_NAME}"
    payload = f"fake-chromium-binary-{tag}".encode()
    buffer = io.BytesIO()
    if _IS_WINDOWS:
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(member, payload)
        return buffer.getvalue()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        info = tarfile.TarInfo(member)
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _release_payload(tag: str) -> bytes:
    return json.dumps(
        {
            "tag_name": tag,
            "assets": [
                {
                    "name": _ASSET_NAME,
                    "browser_download_url": f"https://example.test/{tag}/{_ASSET_NAME}",
                }
            ],
        }
    ).encode("utf-8")


def _patch_network(
    mocker: MockerFixture, release: bytes, archive: bytes | None = None
) -> list[str]:
    """Подменяет urlopen и возвращает журнал запрошенных URL."""
    urls: list[str] = []

    def _open(request: urllib.request.Request, timeout: float | None = None) -> _FakeResponse:
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        urls.append(url)
        if "api.github.com" in url:
            return _FakeResponse(release)
        if archive is None:
            raise AssertionError(f"Неожиданное скачивание архива: {url}")
        return _FakeResponse(archive)

    mocker.patch(f"{_INSTALL_MODULE}.urllib.request.urlopen", side_effect=_open)
    return urls


def _write_manifest(root: Path, tags: list[str], *, last_update_check: str | None = None) -> None:
    entries = [
        {
            "tag": tag,
            "asset": _ASSET_NAME,
            "platform": "test",
            "installed_at": datetime.now(UTC).isoformat(),
            "exe_path": f"{tag}/ungoogled-chromium/{_EXE_NAME}",
            "sha256": "0" * 64,
        }
        for tag in tags
    ]
    manifest = {"version": 1, "last_update_check": last_update_check, "installations": entries}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _prepare_installations(root: Path, tags: list[str]) -> dict[str, Path]:
    """Создаёт каталоги версий и manifest.json без сетевых запросов."""
    root.mkdir(parents=True, exist_ok=True)
    exes: dict[str, Path] = {}
    for tag in tags:
        exe = root / tag / "ungoogled-chromium" / _EXE_NAME
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(f"binary-{tag}".encode())
        exes[tag] = exe
    _write_manifest(root, tags)
    return exes


def _read_manifest(root: Path) -> dict[str, Any]:
    return json.loads((root / "manifest.json").read_text(encoding="utf-8"))


def test_install_creates_versioned_layout_and_manifest(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет версионированную раскладку, manifest.json и повторный вызов без сети."""
    monkeypatch.delenv(_AUTO_UPDATE_ENV, raising=False)
    root = tmp_path / "chromium"
    tag = "151.0.7862.0"
    archive = _build_archive(tag)
    urls = _patch_network(mocker, _release_payload(tag), archive)

    exe_path = Path(install_fingerprint_chromium(root))

    assert exe_path.is_file()
    assert exe_path == root / tag / "ungoogled-chromium" / _EXE_NAME
    manifest = _read_manifest(root)
    installations = manifest["installations"]
    assert isinstance(installations, list)
    assert len(installations) == 1
    entry = installations[0]
    assert entry["tag"] == tag
    assert entry["sha256"] == hashlib.sha256(archive).hexdigest()
    assert (root / entry["exe_path"]).is_file()
    assert manifest["last_update_check"] is not None
    assert len(urls) == 2

    assert install_fingerprint_chromium(root) == str(exe_path)
    assert len(urls) == 2


def test_offline_operations_do_not_touch_network(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет, что list/discover/prune/uninstall без флага не ходят в сеть."""
    monkeypatch.setenv(_AUTO_UPDATE_ENV, "false")
    root = tmp_path / "chromium"
    newest = "151.0.7862.0"
    older = "150.0.7778.0"
    exes = _prepare_installations(root, [newest, older])
    urls = _patch_network(mocker, _release_payload("152.0.8000.0"))

    installations = list_fingerprint_chromium_installations(root)
    assert [installation.tag for installation in installations] == [newest, older]
    assert isinstance(installations[0], Installation)
    assert installations[0].size_bytes > 0
    assert installations[0].installed_at is not None

    assert discover_fingerprint_chromium_executable(root) == str(exes[newest].resolve())
    assert install_fingerprint_chromium(root) == str(exes[newest])
    assert auto_update_fingerprint_chromium_if_due(root) is None
    assert uninstall_fingerprint_chromium(root, tag="999.0.0.0") is False

    result = prune_fingerprint_chromium(root, keep=1, dry_run=True)
    assert isinstance(result, PruneResult)
    assert result.removed == [older]
    assert result.dry_run is True
    assert urls == []


def test_update_skips_patch_release_with_minor(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет, что при min_update='minor' патч-тег не скачивается."""
    monkeypatch.delenv(_AUTO_UPDATE_ENV, raising=False)
    root = tmp_path / "chromium"
    current_tag = "151.0.7862.0"
    exes = _prepare_installations(root, [current_tag])
    urls = _patch_network(mocker, _release_payload("151.0.7862.1"))

    result = update_fingerprint_chromium(root, min_update="minor")

    assert result == str(exes[current_tag])
    assert len(urls) == 1
    assert not (root / "151.0.7862.1").exists()
    assert [item.tag for item in list_fingerprint_chromium_installations(root)] == [current_tag]


def test_update_installs_minor_bump_and_keeps_old(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет установку нового minor-релиза с сохранением прежней версии."""
    monkeypatch.delenv(_AUTO_UPDATE_ENV, raising=False)
    root = tmp_path / "chromium"
    old_tag = "151.0.7862.0"
    new_tag = "151.0.7863.0"
    _prepare_installations(root, [old_tag])
    urls = _patch_network(mocker, _release_payload(new_tag), _build_archive(new_tag))

    result = Path(update_fingerprint_chromium(root, min_update="minor"))

    assert result.is_file()
    assert result == root / new_tag / "ungoogled-chromium" / _EXE_NAME
    assert [installation.tag for installation in list_fingerprint_chromium_installations(root)] == [
        new_tag,
        old_tag,
    ]
    assert len(urls) == 2


def test_update_ignores_prerelease_without_target_tag(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет, что prerelease-тег игнорируется без явного target_tag."""
    monkeypatch.delenv(_AUTO_UPDATE_ENV, raising=False)
    root = tmp_path / "chromium"
    current_tag = "151.0.7862.0"
    exes = _prepare_installations(root, [current_tag])
    urls = _patch_network(mocker, _release_payload("151.0.7900.0-beta"))

    result = update_fingerprint_chromium(root, min_update="patch")

    assert result == str(exes[current_tag])
    assert len(urls) == 1


def test_auto_update_respects_flag_and_24h_cooldown(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет автообновление только по флагу и не чаще раза в 24 часа."""
    root = tmp_path / "chromium"
    current_tag = "151.0.7862.0"
    new_tag = "151.0.7863.0"
    _prepare_installations(root, [current_tag])

    fresh_marker = datetime.now(UTC).isoformat()
    _write_manifest(root, [current_tag], last_update_check=fresh_marker)
    monkeypatch.setenv(_AUTO_UPDATE_ENV, "true")
    urls = _patch_network(mocker, _release_payload(new_tag), _build_archive(new_tag))
    assert auto_update_fingerprint_chromium_if_due(root) is None
    assert urls == []

    stale_marker = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    _write_manifest(root, [current_tag], last_update_check=stale_marker)
    monkeypatch.setenv(_AUTO_UPDATE_ENV, "false")
    assert auto_update_fingerprint_chromium_if_due(root) is None
    assert urls == []

    _write_manifest(root, [current_tag], last_update_check=stale_marker)
    monkeypatch.setenv(_AUTO_UPDATE_ENV, "true")
    updated = auto_update_fingerprint_chromium_if_due(root)
    assert updated is not None
    assert Path(updated) == root / new_tag / "ungoogled-chromium" / _EXE_NAME
    assert len(urls) == 2

    assert auto_update_fingerprint_chromium_if_due(root) is None
    assert len(urls) == 2


def test_prune_keeps_newest_versions(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет очистку старых сборок с сохранением самых новых и обновление manifest."""
    monkeypatch.delenv(_AUTO_UPDATE_ENV, raising=False)
    root = tmp_path / "chromium"
    tags = ["151.0.7862.0", "151.0.7861.0", "150.0.7778.0"]
    _prepare_installations(root, tags)
    _patch_network(mocker, _release_payload("152.0.8000.0"))

    dry_run = prune_fingerprint_chromium(root, keep=2, dry_run=True)
    assert dry_run.removed == [tags[2]]
    assert dry_run.freed_bytes > 0
    assert dry_run.skipped == []
    assert (root / tags[2]).exists()

    result = prune_fingerprint_chromium(root, keep=1)
    assert result.removed == [tags[1], tags[2]]
    assert result.freed_bytes > 0
    assert sorted(path.name for path in root.iterdir() if path.is_dir()) == [tags[0]]
    assert [entry["tag"] for entry in _read_manifest(root)["installations"]] == [tags[0]]

    with pytest.raises(ValueError):
        prune_fingerprint_chromium(root, keep=0)


def test_uninstall_removes_only_requested_version(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверяет удаление только выбранной сборки и обновление manifest."""
    monkeypatch.delenv(_AUTO_UPDATE_ENV, raising=False)
    root = tmp_path / "chromium"
    newest = "151.0.7862.0"
    older = "150.0.7778.0"
    _prepare_installations(root, [newest, older])
    _patch_network(mocker, _release_payload("152.0.8000.0"))

    assert uninstall_fingerprint_chromium(root, tag=older) is True
    assert not (root / older).exists()
    assert (root / newest).exists()
    assert [entry["tag"] for entry in _read_manifest(root)["installations"]] == [newest]

    assert uninstall_fingerprint_chromium(root) is True
    assert not (root / newest).exists()
    assert _read_manifest(root)["installations"] == []
