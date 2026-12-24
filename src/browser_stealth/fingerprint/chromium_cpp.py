"""Генератор CLI-флагов и сетевой менеджер релизов fingerprint-chromium (C++ spoofing)."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, cast

from chutils.secret_manager.providers import EnvProvider
from chutils.time import utc_now

from browser_stealth.fs import ensure_dir, remove_path
from browser_stealth.logging import get_logger

from .chromium_install import (
    _collect_installations,
    _find_exe_in_dir,
    _load_manifest,
    _ManifestEntry,
    _parse_datetime,
    _resolve_root,
    _safe_tag,
    _save_manifest,
    _version_key,
    discover_fingerprint_chromium_executable,
)

logger = get_logger(__name__)

_AUTO_UPDATE_ENV = "FINGERPRINT_CHROMIUM_AUTO_UPDATE"
_AUTO_UPDATE_INTERVAL = timedelta(hours=24)
_GITHUB_REPO = "adryfish/fingerprint-chromium"
_GITHUB_LATEST_RELEASE_URL = f"https://api.github.com/repos/{_GITHUB_REPO}/releases/latest"
_GITHUB_TAG_RELEASE_URL = f"https://api.github.com/repos/{_GITHUB_REPO}/releases/tags/{{tag}}"
_UPDATE_LEVELS: dict[str, int] = {"major": 1, "minor": 3, "patch": 4}
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

_UpdateLevel = Literal["major", "minor", "patch"]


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


def _env_flag(name: str) -> bool:
    """Читает булеву переменную окружения через EnvProvider."""
    raw = EnvProvider().get(name, "browser_stealth")
    if raw is None:
        return False
    return raw.strip().casefold() in _TRUE_VALUES


def _is_prerelease(tag: str) -> bool:
    """Проверяет, является ли тег prerelease-сборкой (суффикс через дефис)."""
    return "-" in tag.strip()


def _update_allowed(candidate_tag: str, current_tag: str, min_update: _UpdateLevel) -> bool:
    """Проверяет, достаточно ли крупное обновление между текущей и новой сборкой.

    Уровень ``minor`` требует изменения хотя бы одной из первых трёх компонент тега
    (major.minor.build), ``patch`` — любого числового компонента, ``major`` — первой.

    Args:
        candidate_tag: Тег сборки из последнего релиза.
        current_tag: Тег установленной сборки.
        min_update: Минимальный уровень изменения ('major', 'minor' или 'patch').

    Returns:
        True, если кандидат новее текущей сборки минимум на указанный уровень.

    Raises:
        ValueError: Если ``min_update`` имеет недопустимое значение.
    """
    if min_update not in _UPDATE_LEVELS:
        raise ValueError(
            f"Недопустимый min_update: {min_update!r}; ожидается 'major', 'minor' или 'patch'."
        )
    candidate = _version_key(candidate_tag)
    current = _version_key(current_tag)
    if candidate <= current:
        return False
    level = _UPDATE_LEVELS[min_update]
    return candidate[:level] > current[:level]


def _fetch_release(target_tag: str | None, timeout: float) -> dict[str, Any]:
    """Запрашивает метаданные релиза adryfish/fingerprint-chromium на GitHub.

    Args:
        target_tag: Конкретный тег релиза; None — последний стабильный релиз.
        timeout: Таймаут запроса в секундах.

    Returns:
        Разобранный JSON-объект релиза.

    Raises:
        TypeError: Если ответ API не является JSON-объектом.
    """
    url = _GITHUB_LATEST_RELEASE_URL
    if target_tag:
        url = _GITHUB_TAG_RELEASE_URL.format(tag=urllib.parse.quote(target_tag, safe=""))
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "browser-stealth-installer/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = json.loads(response.read().decode("utf-8"))
    if not isinstance(raw, dict):
        raise TypeError("Некорректный формат ответа GitHub Releases API.")
    return cast(dict[str, Any], raw)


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
    """Безопасно распаковывает zip-архив с защитой от path traversal и симлинков."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for member in zf.infolist():
            member_path = (dest_resolved / member.filename).resolve()
            if not member_path.is_relative_to(dest_resolved):
                raise RuntimeError(f"Небезопасный путь в архиве: {member.filename}")
            mode = member.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise RuntimeError(f"Символическая ссылка запрещена в архиве: {member.filename}")
        zf.extractall(dest_resolved)


def _safe_extract_tar_xz(archive_path: Path, dest_dir: Path) -> None:
    """Безопасно распаковывает tar.xz-архив: только обычные файлы внутри dest_dir."""
    dest_resolved = dest_dir.resolve()
    with tarfile.open(archive_path, "r:xz") as tf:
        for member in tf.getmembers():
            member_path = (dest_resolved / member.name).resolve()
            if not member_path.is_relative_to(dest_resolved):
                raise RuntimeError(f"Небезопасный путь в архиве: {member.name}")
            if member.issym() or member.islnk() or member.isdev():
                raise RuntimeError(f"Ссылка или устройство запрещены в архиве: {member.name}")
        for member in tf.getmembers():
            target = (dest_resolved / member.name).resolve()
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tf.extractfile(member)
            if source is None:
                continue
            with source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)


def _download_archive(
    download_url: str,
    destination: Path,
    *,
    asset_name: str,
    tag: str,
    timeout: float,
    progress_callback: Callable[[int, int | None, str], None] | None,
) -> str:
    """Скачивает архив релиза и возвращает его SHA-256.

    Args:
        download_url: Прямая ссылка на архив.
        destination: Путь для сохранения архива.
        asset_name: Имя архива (для сообщений о прогрессе).
        tag: Тег релиза (для сообщений о прогрессе).
        timeout: Таймаут запроса в секундах.
        progress_callback: Колбэк прогресса ``(downloaded_bytes, total_bytes, status)``.

    Returns:
        SHA-256 скачанного архива в hex-виде.
    """
    request = urllib.request.Request(
        download_url, headers={"User-Agent": "browser-stealth-installer/1.0"}
    )
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        total_header = response.headers.get("Content-Length")
        total_bytes = int(total_header) if total_header and total_header.isdigit() else None
        downloaded = 0
        chunk_size = 256 * 1024
        if progress_callback:
            progress_callback(0, total_bytes, f"Скачивание {asset_name} ({tag})...")
        with destination.open("wb") as out_file:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                out_file.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                if progress_callback:
                    progress_callback(downloaded, total_bytes, f"Скачивание {asset_name}...")
    return digest.hexdigest()


def _swap_dir(staging: Path, final: Path) -> None:
    """Атомарно подменяет каталог сборки заранее распакованным staging-каталогом.

    Старый каталог сначала переименовывается в резервный, затем staging занимает его
    место одной операцией rename; при ошибке прежняя версия возвращается на место.

    Args:
        staging: Полностью распакованный каталог новой сборки.
        final: Целевой каталог ``<каталог-установки>/<tag>``.
    """
    backup: Path | None = None
    if final.exists():
        backup = final.with_name(f".trash-{final.name}-{uuid.uuid4().hex[:8]}")
        final.rename(backup)
    try:
        staging.rename(final)
    except OSError:
        if backup is not None and not final.exists():
            backup.rename(final)
        raise
    if backup is not None and backup.exists():
        remove_path(backup, on_locked="warn")


def _install_archive(archive_path: Path, asset_name: str, root: Path, tag: str) -> Path:
    """Распаковывает архив в staging-каталог и атомарно ставит его на место сборки.

    Args:
        archive_path: Скачанный архив релиза.
        asset_name: Имя архива (определяет формат).
        root: Каталог установки fingerprint-chromium.
        tag: Тег релиза (имя каталога сборки).

    Returns:
        Путь к установленному исполняемому файлу.

    Raises:
        RuntimeError: Если формат архива не поддерживается или бинарник в нём не найден.
    """
    ensure_dir(root)
    dir_name = _safe_tag(tag)
    final = root / dir_name
    staging = root / f".staging-{dir_name}-{uuid.uuid4().hex[:8]}"
    ensure_dir(staging)
    relative_exe: Path
    try:
        if asset_name.endswith(".zip"):
            _safe_extract_zip(archive_path, staging)
        elif asset_name.endswith(".tar.xz"):
            _safe_extract_tar_xz(archive_path, staging)
        else:
            raise RuntimeError(f"Неподдерживаемый формат архива: {asset_name}")

        staged_exe = _find_exe_in_dir(staging)
        if not staged_exe:
            raise RuntimeError(
                f"Архив {asset_name} распакован, но исполняемый файл Chromium не найден."
            )
        relative_exe = Path(staged_exe).resolve().relative_to(staging.resolve())

        if not sys.platform.startswith("win"):
            try:
                os.chmod(staged_exe, 0o755)
            except OSError:
                pass

        _swap_dir(staging, final)
    finally:
        if staging.exists():
            remove_path(staging, on_locked="warn")

    return final / relative_exe


def _update_impl(
    directory: str | Path | None,
    *,
    target_tag: str | None,
    min_update: _UpdateLevel,
    timeout: float,
    progress_callback: Callable[[int, int | None, str], None] | None,
    force: bool,
) -> str:
    """Проверяет релиз на GitHub и выполняет версионированную установку сборки."""
    if min_update not in _UPDATE_LEVELS:
        raise ValueError(
            f"Недопустимый min_update: {min_update!r}; ожидается 'major', 'minor' или 'patch'."
        )

    root = _resolve_root(directory)
    installations = _collect_installations(root)
    current = installations[0] if installations else None

    if progress_callback:
        progress_callback(0, None, "Запрос метаданных релиза GitHub...")
    release = _fetch_release(target_tag, timeout)
    tag = str(release.get("tag_name") or target_tag or "latest")

    manifest = _load_manifest(root)
    manifest["last_update_check"] = utc_now().isoformat()
    _save_manifest(root, manifest)

    if not force and current is not None and current.exe_path is not None:
        if _is_prerelease(tag) and target_tag is None:
            logger.info("Релиз %s является prerelease; обновление пропущено", tag)
            return str(current.exe_path)
        if current.tag == tag:
            logger.info("fingerprint-chromium %s уже установлен", tag)
            return str(current.exe_path)
        if target_tag is None and not _update_allowed(tag, current.tag, min_update):
            logger.info(
                "Обновление %s -> %s не требуется при min_update=%s",
                current.tag,
                tag,
                min_update,
            )
            return str(current.exe_path)

    assets = release.get("assets") or []
    if not isinstance(assets, list):
        raise TypeError("Некорректный формат assets в ответе GitHub Releases API.")
    asset_name, download_url = _select_release_asset(assets)
    logger.info("Выбран релиз fingerprint-chromium %s (%s)", tag, asset_name)

    with tempfile.TemporaryDirectory(prefix="fp_chromium_") as tmp_dir:
        archive_path = Path(tmp_dir) / asset_name
        sha256 = _download_archive(
            download_url,
            archive_path,
            asset_name=asset_name,
            tag=tag,
            timeout=timeout,
            progress_callback=progress_callback,
        )
        if progress_callback:
            progress_callback(0, None, f"Распаковка {asset_name}...")
        exe_path = _install_archive(archive_path, asset_name, root, tag)

    relative_exe = exe_path.resolve().relative_to(root.resolve()).as_posix()
    entry: _ManifestEntry = {
        "tag": tag,
        "asset": asset_name,
        "platform": f"{sys.platform}-{platform.machine().lower()}",
        "installed_at": utc_now().isoformat(),
        "exe_path": relative_exe,
        "sha256": sha256,
    }
    manifest = _load_manifest(root)
    manifest["installations"] = [
        existing for existing in manifest["installations"] if existing["tag"] != tag
    ] + [entry]
    manifest["last_update_check"] = utc_now().isoformat()
    _save_manifest(root, manifest)

    if progress_callback:
        progress_callback(1, 1, f"Установлен fingerprint-chromium {tag}")
    logger.info("Установлен fingerprint-chromium %s: %s", tag, exe_path)
    return str(exe_path)


def update_fingerprint_chromium(
    directory: str | Path | None = None,
    *,
    target_tag: str | None = None,
    min_update: _UpdateLevel = "minor",
    timeout: float = 60.0,
    progress_callback: Callable[[int, int | None, str], None] | None = None,
) -> str:
    """Проверяет последний релиз adryfish/fingerprint-chromium и ставит новую сборку.

    Это единственная операция менеджера, которая обращается к GitHub. При
    ``min_update='minor'`` патч-версии не скачиваются, prerelease-теги игнорируются,
    если тег не задан явно через ``target_tag``. Прежние версии остаются на месте.

    Args:
        directory: Каталог установки (по умолчанию общий каталог устройства).
        target_tag: Явный тег релиза вместо последнего стабильного.
        min_update: Минимальный уровень обновления ('major', 'minor' или 'patch');
            действует только при обновлении без ``target_tag``.
        timeout: Таймаут сетевых операций в секундах.
        progress_callback: Колбэк прогресса ``(downloaded_bytes, total_bytes, status)``.

    Returns:
        Абсолютный путь к бинарнику новой (или уже актуальной) сборки.

    Raises:
        ValueError: Если ``min_update`` имеет недопустимое значение.
        RuntimeError: Если платформа не поддерживается или подходящий архив не найден.
        TypeError: Если ответ GitHub Releases API имеет неожиданный формат.
        OSError: Если сетевой запрос или операции с файлами завершились ошибкой.
    """
    return _update_impl(
        directory,
        target_tag=target_tag,
        min_update=min_update,
        timeout=timeout,
        progress_callback=progress_callback,
        force=False,
    )


def auto_update_fingerprint_chromium_if_due(
    directory: str | Path | None = None,
    *,
    timeout: float = 60.0,
) -> str | None:
    """Обновляет fingerprint-chromium по политике автообновления.

    Автообновление выполняется только при ``FINGERPRINT_CHROMIUM_AUTO_UPDATE=true``
    (EnvProvider, по умолчанию false) и не чаще одного раза в 24 часа; отметка
    времени хранится в manifest.json. Без флага сетевых запросов не выполняется.

    Args:
        directory: Каталог установки (по умолчанию общий каталог устройства).
        timeout: Таймаут сетевых операций в секундах.

    Returns:
        Путь к бинарнику после обновления или None, если проверка не выполнялась.
    """
    if not _env_flag(_AUTO_UPDATE_ENV):
        return None

    root = _resolve_root(directory)
    manifest = _load_manifest(root)
    last_check_value = manifest["last_update_check"]
    if last_check_value:
        last_check = _parse_datetime(last_check_value)
        if last_check is not None and utc_now() - last_check < _AUTO_UPDATE_INTERVAL:
            logger.debug(
                "Автообновление fingerprint-chromium пропущено: последняя проверка %s",
                last_check,
            )
            return None

    return update_fingerprint_chromium(root, timeout=timeout)


def install_fingerprint_chromium(
    target_dir: str | Path | None = None,
    *,
    force: bool = False,
    progress_callback: Callable[[int, int | None, str], None] | None = None,
    timeout: float = 60.0,
) -> str:
    """Скачивает и устанавливает последний релиз adryfish/fingerprint-chromium.

    Сборка ставится в версионированный каталог ``<каталог>/<tag>`` с записью в
    manifest.json, поэтому разные версии не смешиваются. Без ``force`` уже
    установленный бинарник возвращается без повторного скачивания; при включённом
    автообновлении сначала применяется его политика.

    Args:
        target_dir: Целевая директория установки (по умолчанию общий каталог устройства
            ``%LOCALAPPDATA%/fingerprint-chromium`` или ``~/.local/share/fingerprint-chromium``).
        force: Переустановить ту же сборку, даже если бинарник уже найден.
        progress_callback: Колбэк прогресса ``(downloaded_bytes, total_bytes, status)``.
        timeout: Таймаут сетевых операций в секундах.

    Returns:
        Абсолютный путь к установленному исполняемому файлу Chromium.

    Raises:
        RuntimeError: Если платформа не поддерживается, релиз недоступен или распаковка не удалась.
        TypeError: Если ответ GitHub Releases API содержит assets неожиданного типа.
        OSError: Если сетевой запрос или операции с файлами завершились ошибкой.
    """
    dest_dir = _resolve_root(target_dir)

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
            updated = auto_update_fingerprint_chromium_if_due(dest_dir, timeout=timeout)
            return updated or existing

    return _update_impl(
        dest_dir,
        target_tag=None,
        min_update="minor",
        timeout=timeout,
        progress_callback=progress_callback,
        force=force,
    )
