"""Генератор CLI-флагов и автопоиск бинарника для fingerprint-chromium (C++ spoofing)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import hashlib
import os
from pathlib import Path
import shutil
import sys

from browser_stealth.logging import get_logger

logger = get_logger(__name__)

_EXECUTABLE_NAMES: tuple[str, ...] = (
    ("chrome.exe", "chromium.exe")
    if sys.platform.startswith("win")
    else ("chrome", "chromium", "fingerprint-chromium")
)


def seed_to_chromium_int(seed: str | int) -> int:
    """Преобразует строковый или числовой сид в детерминированный положительный int32 для --fingerprint.

    Args:
        seed: Имя профиля или произвольный строковый/числовой сид.

    Returns:
        Положительное целое число в диапазоне [1, 2_147_483_646].
    """
    if isinstance(seed, int) and not isinstance(seed, bool) and seed > 0:
        return seed if seed <= 2_147_483_646 else (seed % 2_147_483_646 or 1)
    raw = str(seed).strip() or "default"
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big") % 2_147_483_646
    return val if val > 0 else 1


def build_fingerprint_chromium_args(
    seed: str | int,
    *,
    platform: str | None = None,
    platform_version: str | None = None,
    brand: str | None = None,
    brand_version: str | None = None,
    hardware_concurrency: int | None = None,
    timezone: str | None = None,
    locale: str | None = None,
    languages: Sequence[str] | None = None,
    disable_spoofing: Sequence[str] | None = None,
) -> list[str]:
    """Формирует CLI-аргументы для adryfish/fingerprint-chromium без JS monkey-patching.

    Args:
        seed: Сид профиля (преобразуется в --fingerprint=<int>).
        platform: Целевая ОС ('windows', 'linux', 'macos').
        platform_version: Версия ОС (например, '15.0.0').
        brand: Бренд браузера ('Chrome', 'Edge', 'Opera', 'Vivaldi').
        brand_version: Версия бренда.
        hardware_concurrency: Количество логических ядер CPU.
        timezone: Явный идентификатор часового пояса (например, 'Europe/Berlin').
        locale: Язык интерфейса (--lang).
        languages: Список Accept-Language (--accept-lang).
        disable_spoofing: Отключаемые модули ('font', 'audio', 'canvas', 'clientrects', 'gpu').

    Returns:
        Список CLI-аргументов запуска Chromium.
    """
    args: list[str] = [f"--fingerprint={seed_to_chromium_int(seed)}"]

    if platform:
        norm_platform = platform.strip().lower()
        if norm_platform in ("win32", "windows", "win"):
            norm_platform = "windows"
        elif norm_platform in ("darwin", "mac", "macos"):
            norm_platform = "macos"
        elif norm_platform.startswith("linux"):
            norm_platform = "linux"
        args.append(f"--fingerprint-platform={norm_platform}")

    if platform_version:
        args.append(f"--fingerprint-platform-version={platform_version.strip()}")

    if brand:
        args.append(f"--fingerprint-brand={brand.strip()}")
    if brand_version:
        args.append(f"--fingerprint-brand-version={brand_version.strip()}")

    if hardware_concurrency is not None and hardware_concurrency > 0:
        args.append(f"--fingerprint-hardware-concurrency={int(hardware_concurrency)}")

    if timezone:
        args.append(f"--timezone={timezone.strip()}")

    if locale:
        args.append(f"--lang={locale.strip()}")

    if languages:
        clean_langs = [str(lang).strip() for lang in languages if str(lang).strip()]
        if clean_langs:
            args.append(f"--accept-lang={','.join(clean_langs)}")

    if disable_spoofing:
        clean_disabled = [str(item).strip().lower() for item in disable_spoofing if str(item).strip()]
        if clean_disabled:
            args.append(f"--disable-spoofing={','.join(clean_disabled)}")

    return args


def discover_fingerprint_chromium_executable(
    custom_path: str | Path | None = None,
    *,
    extra_search_dirs: Iterable[str | Path] | None = None,
) -> str | None:
    """Выполняет автопоиск бинарника fingerprint-chromium в указанных и стандартных каталогах.

    Args:
        custom_path: Явный путь к бинарнику или директории с ним.
        extra_search_dirs: Дополнительные корневые каталоги для поиска (например, корень проекта).

    Returns:
        Абсолютный путь к исполняемому файлу или None, если сборка не найдена.
    """
    if custom_path is not None:
        p = Path(custom_path).expanduser()
        if p.is_file():
            return str(p.resolve())
        if p.is_dir():
            for exe_name in _EXECUTABLE_NAMES:
                cand = p / exe_name
                if cand.is_file():
                    return str(cand.resolve())

    env_path = os.environ.get("FINGERPRINT_CHROMIUM_PATH")  # chutils: ignore[ChutilsIntegrationRule]
    if env_path:
        p_env = Path(env_path).expanduser()
        if p_env.is_file():
            return str(p_env.resolve())

    search_bases: list[Path] = []
    if extra_search_dirs:
        for d in extra_search_dirs:
            d_path = Path(d).expanduser()
            search_bases.extend([
                d_path / "fingerprint-chromium",
                d_path / "browsers" / "fingerprint-chromium",
                d_path / "bin" / "fingerprint-chromium",
            ])

    cwd = Path.cwd()
    search_bases.extend([
        cwd / "fingerprint-chromium",
        cwd / "browsers" / "fingerprint-chromium",
        cwd / "bin" / "fingerprint-chromium",
    ])
    if sys.platform.startswith("win"):
        local_appdata = Path(
            os.environ.get("LOCALAPPDATA", "")  # chutils: ignore[ChutilsIntegrationRule]
            or (Path.home() / "AppData" / "Local")
        )
        search_bases.extend([
            local_appdata / "fingerprint-chromium",
            Path(r"C:\fingerprint-chromium"),
            Path(r"D:\fingerprint-chromium"),
        ])
    else:
        search_bases.extend([
            Path.home() / ".local" / "share" / "fingerprint-chromium",
            Path("/opt/fingerprint-chromium"),
        ])

    for base in search_bases:
        if not base.exists():
            continue
        for exe_name in _EXECUTABLE_NAMES:
            direct = base / exe_name
            if direct.is_file():
                logger.info("Обнаружен fingerprint-chromium: %s", direct)
                return str(direct.resolve())
            try:
                for child in base.iterdir():
                    if child.is_dir():
                        nested = child / exe_name
                        if nested.is_file():
                            logger.info("Обнаружен fingerprint-chromium: %s", nested)
                            return str(nested.resolve())
            except OSError:
                continue

    which_match = shutil.which("fingerprint-chromium")
    if which_match:
        return which_match

    return None
