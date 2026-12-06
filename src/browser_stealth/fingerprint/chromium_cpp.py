"""Генератор CLI-флагов и автопоиск бинарника для fingerprint-chromium (C++ spoofing)."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from chutils.secret_manager.providers import EnvProvider

from browser_stealth.fs import ensure_dir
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
        clean_disabled = [
            str(item).strip().lower() for item in disable_spoofing if str(item).strip()
        ]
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

    env_path = EnvProvider().get("FINGERPRINT_CHROMIUM_PATH", "browser_stealth")
    if env_path:
        p_env = Path(env_path).expanduser()
        if p_env.is_file():
            return str(p_env.resolve())

    search_bases: list[Path] = []
    if extra_search_dirs:
        for d in extra_search_dirs:
            d_path = Path(d).expanduser()
            search_bases.extend(
                [
                    d_path / "fingerprint-chromium",
                    d_path / "browsers" / "fingerprint-chromium",
                    d_path / "bin" / "fingerprint-chromium",
                ]
            )

    cwd = Path.cwd()
    search_bases.extend(
        [
            cwd / "fingerprint-chromium",
            cwd / "browsers" / "fingerprint-chromium",
            cwd / "bin" / "fingerprint-chromium",
        ]
    )
    if sys.platform.startswith("win"):
        local_appdata = Path(
            os.environ.get("LOCALAPPDATA", "")  # chutils: ignore[ChutilsIntegrationRule]
            or (Path.home() / "AppData" / "Local")
        )
        search_bases.extend(
            [
                local_appdata / "fingerprint-chromium",
                Path(r"C:\fingerprint-chromium"),
                Path(r"D:\fingerprint-chromium"),
            ]
        )
    else:
        search_bases.extend(
            [
                Path.home() / ".local" / "share" / "fingerprint-chromium",
                Path("/opt/fingerprint-chromium"),
            ]
        )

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


_GITHUB_LATEST_RELEASE_URL = (
    "https://api.github.com/repos/adryfish/fingerprint-chromium/releases/latest"
)


def _find_exe_in_dir(base_dir: Path) -> str | None:
    """Ищет исполняемый файл Chromium непосредственно в папке или на 1 уровень глубже."""
    if not base_dir.exists():
        return None
    for exe_name in _EXECUTABLE_NAMES:
        direct = base_dir / exe_name
        if direct.is_file():
            return str(direct.resolve())
        try:
            for child in base_dir.iterdir():
                if child.is_dir():
                    nested = child / exe_name
                    if nested.is_file():
                        return str(nested.resolve())
        except OSError:
            continue
    return None


def _select_release_asset(assets: list[dict[str, object]]) -> tuple[str, str]:
    """Выбирает подходящий архив релиза adryfish/fingerprint-chromium для текущей ОС."""
    machine = platform.machine().lower()
    if sys.platform.startswith("win"):
        suffixes = ("_windows_x64.zip", "windows_x64.zip")
    elif sys.platform.startswith("linux"):
        if machine in ("x86_64", "amd64"):
            suffixes = ("x86_64_linux.tar.xz", "linux.tar.xz")
        else:
            raise RuntimeError(
                f"Автоустановка fingerprint-chromium не поддерживается для архитектуры {machine} на Linux."
            )
    else:
        raise RuntimeError(
            f"Автоустановка fingerprint-chromium не поддерживается для платформы {sys.platform}."
        )

    for asset in assets:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if url and any(name.endswith(sfx) for sfx in suffixes):
            return name, url

    raise RuntimeError(
        f"В последнем релизе adryfish/fingerprint-chromium не найден архив для {sys.platform} ({machine})."
    )


def _safe_extract_zip(archive_path: Path, dest_dir: Path) -> None:
    """Безопасно распаковывает zip-архив с защитой от path traversal."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for member in zf.infolist():
            member_path = (dest_resolved / member.filename).resolve()
            if not str(member_path).startswith(str(dest_resolved)):
                raise RuntimeError(f"Небезопасный путь в архиве: {member.filename}")
        zf.extractall(dest_resolved)


def _safe_extract_tar_xz(archive_path: Path, dest_dir: Path) -> None:
    """Безопасно распаковывает tar.xz-архив с защитой от path traversal."""
    dest_resolved = dest_dir.resolve()
    with tarfile.open(archive_path, "r:xz") as tf:
        for member in tf.getmembers():
            member_path = (dest_resolved / member.name).resolve()
            if not str(member_path).startswith(str(dest_resolved)):
                raise RuntimeError(f"Небезопасный путь в архиве: {member.name}")
        tf.extractall(dest_resolved)


def get_default_fingerprint_chromium_dir() -> Path:
    """Возвращает общий каталог установки fingerprint-chromium на уровне пользователя/устройства.

    Returns:
        Путь вида ``%LOCALAPPDATA%/fingerprint-chromium`` на Windows или
        ``~/.local/share/fingerprint-chromium`` на POSIX.
    """
    if sys.platform.startswith("win"):
        local_appdata = Path(
            os.environ.get("LOCALAPPDATA", "")  # chutils: ignore[ChutilsIntegrationRule]
            or (Path.home() / "AppData" / "Local")
        )
        return local_appdata / "fingerprint-chromium"
    xdg_data = Path(
        os.environ.get("XDG_DATA_HOME", "")  # chutils: ignore[ChutilsIntegrationRule]
        or (Path.home() / ".local" / "share")
    )
    return xdg_data / "fingerprint-chromium"


def install_fingerprint_chromium(
    target_dir: str | Path | None = None,
    *,
    force: bool = False,
    progress_callback: Callable[[int, int | None, str], None] | None = None,
    timeout: float = 60.0,
) -> str:
    """Скачивает и устанавливает последний релиз adryfish/fingerprint-chromium.

    Args:
        target_dir: Целевая директория установки (по умолчанию общий каталог устройства
            ``%LOCALAPPDATA%/fingerprint-chromium`` или ``~/.local/share/fingerprint-chromium``).
        force: Переустановить сборку, даже если бинарник уже найден.
        progress_callback: Колбэк прогресса ``(downloaded_bytes, total_bytes, status)``.
        timeout: Таймаут сетевых операций в секундах.

    Returns:
        Абсолютный путь к установленному исполняемому файлу Chromium.

    Raises:
        RuntimeError: Если платформа не поддерживается, релиз недоступен или распаковка не удалась.
        TypeError: Если ответ GitHub Releases API содержит assets неожиданного типа.
    """
    dest_dir = (
        Path(target_dir).expanduser()
        if target_dir is not None
        else get_default_fingerprint_chromium_dir()
    )

    if not force:
        existing = (
            _find_exe_in_dir(dest_dir)
            if target_dir is not None
            else discover_fingerprint_chromium_executable()
        )
        if existing:
            logger.info("fingerprint-chromium уже установлен: %s", existing)
            if progress_callback:
                progress_callback(1, 1, f"Уже установлен: {existing}")
            return existing

    if progress_callback:
        progress_callback(0, None, "Запрос метаданных последнего релиза GitHub...")

    req = urllib.request.Request(
        _GITHUB_LATEST_RELEASE_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "browser-stealth-installer/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        release_data = json.loads(resp.read().decode("utf-8"))

    tag_name = str(release_data.get("tag_name") or "latest")
    assets = release_data.get("assets") or []
    if not isinstance(assets, list):
        raise TypeError("Некорректный формат assets в ответе GitHub Releases API.")

    asset_name, download_url = _select_release_asset(assets)
    logger.info("Выбран релиз fingerprint-chromium %s (%s)", tag_name, asset_name)

    with tempfile.TemporaryDirectory(prefix="fp_chromium_") as tmp_dir:
        tmp_archive = Path(tmp_dir) / asset_name
        dl_req = urllib.request.Request(
            download_url,
            headers={"User-Agent": "browser-stealth-installer/1.0"},
        )
        with urllib.request.urlopen(dl_req, timeout=timeout) as dl_resp:
            total_header = dl_resp.headers.get("Content-Length")
            total_bytes = int(total_header) if total_header and total_header.isdigit() else None
            downloaded = 0
            chunk_size = 256 * 1024
            if progress_callback:
                progress_callback(0, total_bytes, f"Скачивание {asset_name} ({tag_name})...")
            with tmp_archive.open("wb") as out_f:
                while True:
                    chunk = dl_resp.read(chunk_size)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(
                            downloaded,
                            total_bytes,
                            f"Скачивание {asset_name}...",
                        )

        if progress_callback:
            progress_callback(
                downloaded,
                total_bytes or downloaded,
                f"Распаковка {asset_name}...",
            )

        if force and dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        ensure_dir(dest_dir)

        if asset_name.endswith(".zip"):
            _safe_extract_zip(tmp_archive, dest_dir)
        elif asset_name.endswith(".tar.xz"):
            _safe_extract_tar_xz(tmp_archive, dest_dir)
        else:
            raise RuntimeError(f"Неподдерживаемый формат архива: {asset_name}")

    exe_path = _find_exe_in_dir(dest_dir)
    if not exe_path:
        raise RuntimeError(
            f"Архив {asset_name} распакован в {dest_dir}, но исполняемый файл Chromium не найден."
        )

    if not sys.platform.startswith("win"):
        try:
            os.chmod(exe_path, 0o755)
        except OSError:
            pass

    if progress_callback:
        progress_callback(1, 1, f"Установлен fingerprint-chromium {tag_name}")
    logger.info("Установлен fingerprint-chromium %s: %s", tag_name, exe_path)
    return exe_path
