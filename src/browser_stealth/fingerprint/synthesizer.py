"""Единый фасад синтезатора цифровых отпечатков (FingerprintSynthesizer)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Literal

from browser_stealth.fs import ensure_dir
from browser_stealth.logging import get_logger

from .external import BrowserForgeProvider, FpgenProvider
from .models import FingerprintProfile
from .procedural import ProceduralSynthesizer

logger = get_logger(__name__)

_SUPPORTED_MODES = ("auto", "procedural", "browserforge", "fpgen")


class FingerprintSynthesizer:
    """Интеллектуальный синтезатор цифровой личности браузера с поддержкой процедурного и байесовского режимов."""

    def __init__(
        self,
        mode: Literal["auto", "procedural", "browserforge", "fpgen"] = "auto",
        os_target: str = "windows",
        locale: str = "ru-RU",
        browser: str = "chrome",
    ) -> None:
        """Инициализирует синтезатор.

        Args:
            mode: Режим работы ('auto', 'procedural', 'browserforge', 'fpgen').
                В режиме 'auto' при наличии browserforge используется он (включая детерминированную
                генерацию по сиду), иначе используется процедурный генератор.
            os_target: Целевая операционная система ('windows', 'macos', 'linux').
            locale: Локаль системы для подбора периферийных устройств.
            browser: Эмулируемый браузер ('chrome', 'firefox', 'safari').
        """
        self.mode = mode
        self._validate_mode()
        self.os_target = os_target
        self.locale = locale
        self.browser = browser
        self._procedural = ProceduralSynthesizer(
            os_target=os_target, locale=locale, browser=browser
        )

    def _validate_mode(self) -> None:
        """Проверяет режим до генерации или чтения сохраненного профиля."""
        if self.mode not in _SUPPORTED_MODES:
            raise ValueError(
                f"Неизвестный режим синтеза: {self.mode!r}. "
                "Доступные режимы: 'procedural', 'browserforge', 'fpgen', 'auto'."
            )

    def synthesize(self, seed: int | str | None = None) -> FingerprintProfile:
        """Синтезирует отпечаток цифровой личности.

        Args:
            seed: Сид профиля для детерминированной генерации.

        Returns:
            Экземпляр FingerprintProfile с физически согласованными характеристиками.
        """
        self._validate_mode()
        if self.mode == "procedural":
            return self._procedural.synthesize(seed)

        if self.mode == "browserforge":
            provider = BrowserForgeProvider(browser=self.browser, os=self.os_target)
            return provider.generate(seed)

        if self.mode == "fpgen":
            fpgen_provider = FpgenProvider(
                browser=self.browser, os=self.os_target, locale=self.locale
            )
            return fpgen_provider.generate(seed)

        try:
            browserforge_available = importlib.util.find_spec("browserforge") is not None
        except (ImportError, ValueError) as exc:
            browserforge_available = False
            logger.warning("Не удалось проверить browserforge: %s", exc)

        if not browserforge_available:
            logger.warning("BrowserForge не установлен; используется процедурный генератор")
            return self._procedural.synthesize(seed)

        try:
            provider = BrowserForgeProvider(browser=self.browser, os=self.os_target)
            return provider.generate(seed)
        except Exception as exc:
            logger.warning(
                "BrowserForge завершился ошибкой (%s); используется процедурный генератор", exc
            )
            return self._procedural.synthesize(seed)

    @staticmethod
    def is_browserforge_available() -> bool:
        """Проверяет, установлена ли библиотека browserforge.

        Returns:
            True, если библиотека найдена и доступна для импорта, иначе False.
        """
        return importlib.util.find_spec("browserforge") is not None

    @staticmethod
    def is_fpgen_available() -> bool:
        """Проверяет, установлена ли библиотека fpgen.

        Для режима 'fpgen' также требуется скачанная модель (``python -m fpgen fetch``).

        Returns:
            True, если библиотека найдена и доступна для импорта, иначе False.
        """
        return importlib.util.find_spec("fpgen") is not None

    @classmethod
    def create_procedural(
        cls,
        seed: int | str | None = None,
        os_target: str = "windows",
        locale: str = "ru-RU",
    ) -> FingerprintProfile:
        """Быстрый хелпер создания чисто процедурного отпечатка.

        Args:
            seed: Опциональный сид для повторяемой генерации отпечатка.
            os_target: Имя целевой ОС ('windows', 'macos', 'linux').
            locale: Локаль системы для подбора периферии.

        Returns:
            Экземпляр FingerprintProfile с физически валидным отпечатком.
        """
        return cls(mode="procedural", os_target=os_target, locale=locale).synthesize(seed)

    def get_or_create(
        self,
        seed: int | str,
        storage_dir: str | Path,
    ) -> FingerprintProfile:
        """Загружает сохраненный профиль по сиду с диска либо синтезирует и сохраняет новый.

        Args:
            seed: Уникальный идентификатор (сид) профиля.
            storage_dir: Директория для хранения файлов профилей.

        Returns:
            Экземпляр FingerprintProfile.
        """
        self._validate_mode()
        dir_path = Path(storage_dir)
        ensure_dir(dir_path)
        safe_seed = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in str(seed))
        file_path = dir_path / f"{safe_seed}.json"

        if file_path.is_file():
            return FingerprintProfile.from_file(file_path)

        profile = self.synthesize(seed)
        profile.save_to_file(file_path)
        return profile

    @classmethod
    def create_from_browserforge(
        cls,
        browser: str = "chrome",
        os_target: str = "windows",
        seed: int | str | None = None,
    ) -> FingerprintProfile:
        """Быстрый хелпер создания отпечатка через библиотеку browserforge.

        Args:
            browser: Тип эмулируемого браузера ('chrome', 'firefox', 'safari').
            os_target: Целевая ОС ('windows', 'macos', 'linux').
            seed: Опциональный сид для воспроизводимой детерминированной генерации.

        Returns:
            Экземпляр FingerprintProfile, созданный обученной байесовской сетью.
        """
        return cls(mode="browserforge", os_target=os_target, browser=browser).synthesize(seed)
