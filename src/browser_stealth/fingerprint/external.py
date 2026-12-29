"""Адаптеры внешних генераторов отпечатков: browserforge (Apify) и fpgen (Scrapfly)."""

from __future__ import annotations

import hashlib
import importlib.util
import math
import random
import re
from typing import Any

from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.logging import get_logger

from .models import (
    AudioFingerprint,
    FingerprintProfile,
    HardwareFingerprint,
    ScreenFingerprint,
    WebGLFingerprint,
)

logger = get_logger(__name__)

FingerprintGenerator: Any = None
try:
    _browserforge_module = importlib.import_module("browserforge.fingerprints")
    FingerprintGenerator = getattr(_browserforge_module, "FingerprintGenerator")
except (ImportError, AttributeError, ValueError):
    FingerprintGenerator = None


def _ensure_browserforge() -> None:
    """Проверяет доступность библиотеки browserforge."""
    try:
        if importlib.util.find_spec("browserforge") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Модуль 'browserforge' не установлен. Для использования байесовской генерации "
            'установите extra: pip install "browser-stealth[fingerprint]".',
            dependency="browserforge",
            hint='Выполните pip install "browser-stealth[fingerprint]"',
        )


_FPGEN_BROWSER_MAP = {"chrome": "Chrome", "firefox": "Firefox", "safari": "Safari"}
_FPGEN_OS_MAP = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}


def _parse_client_hints_headers(headers: object) -> dict[str, Any]:
    """Строит словарь ``{brands, platform, mobile}`` из HTTP-заголовков Client Hints.

    ``browserforge`` возвращает заголовки в исходном виде (``sec-ch-ua``,
    ``sec-ch-ua-platform``, ``sec-ch-ua-mobile``), тогда как
    :class:`~browser_stealth.fingerprint.models.FingerprintProfile` и JS-шаблоны
    ожидают нормализованную структуру ``navigator.userAgentData``.

    Args:
        headers: Словарь HTTP-заголовков от генератора browserforge.

    Returns:
        Нормализованный словарь Client Hints. Пустой словарь, если заголовки
        отсутствуют или не являются словарём.
    """
    if not isinstance(headers, dict):
        return {}

    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    raw_brands = lowered.get("sec-ch-ua", "")
    brands = _parse_brands(raw_brands) if raw_brands else []

    platform = lowered.get("sec-ch-ua-platform", "").strip('"')
    mobile = lowered.get("sec-ch-ua-mobile", "") in {"?1", "true", "True"}
    result: dict[str, Any] = {"mobile": mobile}
    if brands:
        result["brands"] = brands
    if platform:
        result["platform"] = platform
    return result


def _ensure_fpgen() -> Any:
    """Проверяет доступность библиотеки fpgen и скачанной модели.

    Returns:
        Класс Generator из fpgen.

    Raises:
        OptionalDependencyError: Если пакет не установлен или модель не скачана.
    """
    try:
        if importlib.util.find_spec("fpgen") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Модуль 'fpgen' не установлен. Для использования генерации fpgen "
            'установите extra: pip install "browser-stealth[fingerprint]".',
            dependency="fpgen",
            hint='Выполните pip install "browser-stealth[fingerprint]"',
        )
    try:
        from fpgen import Generator
    except Exception as exc:
        raise OptionalDependencyError(
            "Модель fpgen не скачана или повреждена. Скачайте её командой 'python -m fpgen fetch'.",
            dependency="fpgen",
            hint="Выполните: python -m fpgen fetch",
        ) from exc
    return Generator


def _parse_brands(sec_ch_ua: str) -> list[dict[str, str]]:
    """Разбирает заголовок sec-ch-ua в список брендов Client Hints.

    Args:
        sec_ch_ua: Значение заголовка, например '"Chromium";v="133", "Google Chrome";v="133"'.

    Returns:
        Список словарей {'brand': ..., 'version': ...}.
    """
    brands: list[dict[str, str]] = []
    for match in re.finditer(r'"([^"]+)"\s*;\s*v="([^"]+)"', sec_ch_ua):
        brands.append({"brand": match.group(1), "version": match.group(2)})
    return brands


def _normalize_memory_gb(value: Any, default: int = 8) -> int:
    """Приводит значение deviceMemory к целому числу ГБ не меньше 1.

    Args:
        value: Сырое значение deviceMemory (число, строка или None).
        default: Значение по умолчанию для некорректных данных.

    Returns:
        Целое число ГБ, не меньше 1.
    """
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(numeric) or numeric < 1:
        return default
    return int(numeric)


class BrowserForgeProvider:
    """Провайдер генерации отпечатков через библиотеку browserforge (Apify)."""

    def __init__(self, browser: str = "chrome", os: str = "windows") -> None:
        """Инициализирует провайдер browserforge."""
        self.browser = browser.lower()
        self.os = os.lower()

    def _generate_v2(self, seed: int | str, seed_int: int) -> FingerprintProfile | None:
        """Генерирует профиль через API browserforge >= 2 (``Generator(seed=...)``).

        В browserforge 2.x встроенный генератор использует собственный PRNG
        ``Rng(seed)``, не зависящий от модуля ``random``. Поэтому для
        детерминированной генерации seed передаётся напрямую в генератор.

        Args:
            seed: Исходный сид профиля.
            seed_int: Нормализованный 32-битный целочисленный сид.

        Returns:
            Экземпляр FingerprintProfile или None, если установленная версия
            browserforge не предоставляет новый API (1.x).
        """
        try:
            from browserforge import Generator as _BrowserForgeGenerator
        except ImportError:
            return None

        raw_fp: Any = _BrowserForgeGenerator(seed=seed_int).generate(
            browser=self.browser, os=self.os
        )
        nodes: dict[str, Any] = raw_fp.nodes if isinstance(raw_fp.nodes, dict) else {}
        screen: dict[str, Any] = nodes.get("screen") or {}
        video: dict[str, Any] = nodes.get("videoCard") or {}
        headers: dict[str, Any] = raw_fp.headers if isinstance(raw_fp.headers, dict) else {}
        user_agent = getattr(raw_fp, "user_agent", "") or headers.get("user-agent", "")

        return FingerprintProfile(
            seed=seed,
            os=self.os,
            browser=self.browser,
            user_agent=str(user_agent),
            webgl=WebGLFingerprint(
                vendor=str(video.get("vendor", "Google Inc. (NVIDIA)")),
                renderer=str(video.get("renderer", "")),
            ),
            screen=ScreenFingerprint(
                width=int(screen.get("width", 1920)),
                height=int(screen.get("height", 1080)),
                avail_width=int(screen.get("availWidth", 1920)),
                avail_height=int(screen.get("availHeight", 1040)),
                avail_top=int(screen.get("availTop", 0)),
                avail_left=int(screen.get("availLeft", 0)),
                device_pixel_ratio=float(screen.get("devicePixelRatio", 1.0)),
                color_depth=int(screen.get("colorDepth", 24)),
            ),
            hardware=HardwareFingerprint(
                concurrency=int(nodes.get("hardwareConcurrency", 8)),
                memory_gb=_normalize_memory_gb(nodes.get("deviceMemory", None)),
            ),
            audio=AudioFingerprint(),
            media_devices=[],
            client_hints=_parse_client_hints_headers(headers),
            source="browserforge",
        )

    def generate(self, seed: int | str | None = None) -> FingerprintProfile:
        """Генерирует профиль через обученную байесовскую сеть browserforge.

        При передаче seed генерация полностью детерминизируется с изоляцией
        состояния встроенного генератора случайных чисел (PRNG).

        Args:
            seed: Опциональный сид для воспроизводимой генерации.

        Returns:
            Экземпляр FingerprintProfile.
        """
        _ensure_browserforge()
        seed_int: int | None = None
        if seed is not None:
            seed_bytes = str(seed).encode("utf-8")
            seed_int = int(hashlib.sha256(seed_bytes).hexdigest(), 16) % (2**32)
            v2_profile = self._generate_v2(seed, seed_int)
            if v2_profile is not None:
                return v2_profile

        generator_cls = globals().get("FingerprintGenerator")
        if generator_cls is None:
            try:
                from browserforge.fingerprints import FingerprintGenerator as _FG

                generator_cls = _FG
            except ImportError:
                generator_cls = None

        if generator_cls is None:
            raise OptionalDependencyError(
                "Модуль 'browserforge' не найден.",
                dependency="browserforge",
            )

        fg = generator_cls(browser=self.browser, os=self.os)
        if seed_int is not None:
            rng_state = random.getstate()
            try:
                random.seed(seed_int)
                raw_fp = fg.generate()
            finally:
                random.setstate(rng_state)
        else:
            raw_fp = fg.generate()

        nav = raw_fp.navigator
        scr = raw_fp.screen
        video = raw_fp.videoCard
        memory_gb = _normalize_memory_gb(getattr(nav, "deviceMemory", None))

        return FingerprintProfile(
            seed=seed,
            os=self.os,
            browser=self.browser,
            user_agent=getattr(nav, "userAgent", ""),
            webgl=WebGLFingerprint(
                vendor=getattr(video, "vendor", "Google Inc. (NVIDIA)"),
                renderer=getattr(video, "renderer", ""),
            ),
            screen=ScreenFingerprint(
                width=getattr(scr, "width", 1920),
                height=getattr(scr, "height", 1080),
                avail_width=getattr(scr, "availWidth", 1920),
                avail_height=getattr(scr, "availHeight", 1040),
                device_pixel_ratio=float(getattr(scr, "devicePixelRatio", 1.0)),
                color_depth=int(getattr(scr, "colorDepth", 24)),
            ),
            hardware=HardwareFingerprint(
                concurrency=int(getattr(nav, "hardwareConcurrency", 8)),
                memory_gb=memory_gb,
            ),
            audio=AudioFingerprint(),
            media_devices=[],
            client_hints=_parse_client_hints_headers(getattr(raw_fp, "headers", {})),
            source="browserforge",
        )


class FpgenProvider:
    """Провайдер генерации отпечатков через библиотеку fpgen (Scrapfly).

    Использует готовую байесовскую сеть fpgen с условиями-ограничениями
    (браузер, ОС, языки) и трассировкой корреляций между полями отпечатка.
    Требует предварительной загрузки модели: ``python -m fpgen fetch``.
    """

    def __init__(
        self, browser: str = "chrome", os: str = "windows", locale: str | None = None
    ) -> None:
        """Инициализирует провайдер fpgen.

        Args:
            browser: Тип эмулируемого браузера ('chrome', 'firefox', 'safari').
            os: Целевая операционная система ('windows', 'macos', 'linux').
            locale: Локаль для условия languages (например 'en-US'). Если модель
                не поддерживает комбинацию, условие отбрасывается с предупреждением.
        """
        self.browser = browser.lower()
        self.os = os.lower()
        self.locale = locale

    def _build_conditions(self, with_languages: bool) -> dict[str, Any]:
        """Собирает условия-ограничения для байесовской сети fpgen."""
        conditions: dict[str, Any] = {
            "browser": _FPGEN_BROWSER_MAP[self.browser],
            "os": _FPGEN_OS_MAP[self.os],
        }
        if with_languages and self.locale:
            base_lang = self.locale.split("-")[0]
            conditions["languages"] = (
                [self.locale] if base_lang == self.locale else [self.locale, base_lang]
            )
        return conditions

    def generate(self, seed: int | str | None = None) -> FingerprintProfile:
        """Генерирует профиль через байесовскую сеть fpgen.

        При передаче seed генерация полностью детерминизируется с изоляцией
        состояния встроенного генератора случайных чисел (PRNG).

        Args:
            seed: Опциональный сид для воспроизводимой генерации.

        Returns:
            Экземпляр FingerprintProfile.

        Raises:
            ValueError: Если браузер или ОС не поддерживаются моделью fpgen.
        """
        generator_cls = _ensure_fpgen()
        if self.os not in _FPGEN_OS_MAP:
            raise ValueError(
                f"ОС {self.os!r} не поддерживается моделью fpgen. "
                f"Доступные: {sorted(_FPGEN_OS_MAP)}."
            )
        if self.browser not in _FPGEN_BROWSER_MAP:
            raise ValueError(
                f"Браузер {self.browser!r} не поддерживается моделью fpgen. "
                f"Доступные: {sorted(_FPGEN_BROWSER_MAP)}."
            )

        from fpgen import exceptions as fpgen_exceptions
        from fpgen.exceptions import RestrictiveConstraints

        from .database import LINUX_ONLY_FONTS, MACOS_ONLY_FONTS, WINDOWS_ONLY_FONTS

        constraint_errors: tuple[type[BaseException], ...] = (RestrictiveConstraints,)
        invalid_constraints = getattr(fpgen_exceptions, "InvalidConstraints", None)
        if (
            isinstance(invalid_constraints, type)
            and issubclass(invalid_constraints, BaseException)
            and invalid_constraints not in constraint_errors
        ):
            constraint_errors = (*constraint_errors, invalid_constraints)

        foreign_fonts = (
            MACOS_ONLY_FONTS | LINUX_ONLY_FONTS
            if self.os == "windows"
            else WINDOWS_ONLY_FONTS | LINUX_ONLY_FONTS
            if self.os == "macos"
            else WINDOWS_ONLY_FONTS | MACOS_ONLY_FONTS
        )

        rng_state = random.getstate() if seed is not None else None
        try:
            if seed is not None:
                seed_bytes = str(seed).encode("utf-8")
                seed_int = int(hashlib.sha256(seed_bytes).hexdigest(), 16) % (2**32)
                random.seed(seed_int)
            try:
                raw_fp = generator_cls().generate(self._build_conditions(with_languages=True))
            except constraint_errors:
                # Модель не содержит комбинации локали с браузером/ОС:
                # повторяем без ограничения languages
                logger.warning(
                    "fpgen: локаль %s несовместима с условиями; languages отброшено", self.locale
                )
                raw_fp = generator_cls().generate(self._build_conditions(with_languages=False))
        finally:
            if rng_state is not None:
                random.setstate(rng_state)

        nav = raw_fp["navigator"]
        scr = raw_fp["screen"]
        gpu = raw_fp["gpu"]
        window = raw_fp["window"]
        headers = raw_fp.get("headers") or {}

        platform_value = headers.get("sec-ch-ua-platform")
        if isinstance(platform_value, (list, tuple)):
            platform_value = platform_value[0] if platform_value else None
        platform = str(platform_value).strip('"') if platform_value else None

        sec_ch_ua = headers.get("sec-ch-ua")
        if isinstance(sec_ch_ua, (list, tuple)):
            sec_ch_ua = sec_ch_ua[0] if sec_ch_ua else ""
        brands = _parse_brands(str(sec_ch_ua)) if sec_ch_ua else []

        locale = self.locale or (raw_fp.get("intl") or {}).get("locale") or "en-US"

        return FingerprintProfile(
            seed=seed,
            os=self.os,
            browser=self.browser,
            locale=str(locale),
            user_agent=str(nav["userAgent"]),
            webgl=WebGLFingerprint(
                vendor=str(gpu.get("vendor", "Google Inc. (NVIDIA)")),
                renderer=str(gpu.get("renderer", "")),
            ),
            screen=ScreenFingerprint(
                width=int(scr["width"]),
                height=int(scr["height"]),
                avail_width=int(scr["availWidth"]),
                avail_height=int(scr["availHeight"]),
                avail_top=int(scr.get("availTop", 0)),
                avail_left=int(scr.get("availLeft", 0)),
                device_pixel_ratio=float(window.get("devicePixelRatio", 1.0)),
                color_depth=int(scr.get("colorDepth", 24)),
            ),
            hardware=HardwareFingerprint(
                concurrency=int(nav.get("hardwareConcurrency", 8)),
                memory_gb=_normalize_memory_gb(nav.get("deviceMemory", 8)),
            ),
            audio=AudioFingerprint(),
            media_devices=[],
            fonts=[str(f) for f in raw_fp.get("allFonts") or [] if str(f) not in foreign_fonts],
            client_hints={
                "platform": platform,
                "mobile": False,
                "brands": brands,
            },
            source="fpgen",
        )
