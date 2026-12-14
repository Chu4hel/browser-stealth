"""Версионированные сборки fingerprint-chromium: manifest.json, поиск, prune и удаление."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict

from chutils.secret_manager.providers import EnvProvider
from chutils.time import utc_now

from browser_stealth.fs import atomic_write, ensure_dir, remove_path
from browser_stealth.logging import get_logger

logger = get_logger(__name__)

_EXECUTABLE_NAMES: tuple[str, ...] = (
    ("chrome.exe", "chromium.exe")
    if sys.platform.startswith("win")
    else ("chrome", "chromium", "fingerprint-chromium")
)

_MANIFEST_NAME = "manifest.json"
_MANIFEST_VERSION = 1
_VERSION_PATTERN = re.compile(r"^[vV]?(\d+(?:\.\d+)*)")


class _ManifestEntry(TypedDict):
    tag: str
    asset: str
    platform: str
    installed_at: str
    exe_path: str
    sha256: str


class _Manifest(TypedDict):
    version: int
    last_update_check: str | None
    installations: list[_ManifestEntry]


@dataclass(frozen=True, slots=True)
class Installation:
    """Установленная сборка fingerprint-chromium.

    Attributes:
        tag: Тег релиза GitHub, например ``v151.0.7862.0``.
        path: Каталог сборки ``<каталог-установки>/<tag>``.
        exe_path: Путь к исполняемому файлу Chromium или None, если он не найден.
        size_bytes: Суммарный размер файлов сборки в байтах.
        installed_at: Время установки из manifest.json (или mtime каталога).
        asset: Имя скачанного архива релиза.
        sha256: SHA-256 архива релиза.
    """

    tag: str
    path: Path
    exe_path: Path | None
    size_bytes: int
    installed_at: datetime | None
    asset: str | None = None
    sha256: str | None = None


@dataclass(slots=True)
class PruneResult:
    """Итог очистки старых сборок fingerprint-chromium.

    Attributes:
        removed: Теги удалённых (или подлежащих удалению при ``dry_run``) сборок.
        skipped: Теги сборок, которые удалить не удалось (файлы заняты процессом).
        freed_bytes: Освобождённый (или освобождаемый при ``dry_run``) объём в байтах.
        dry_run: Признак пробного прогона без удаления файлов.
    """

    removed: list[str]
    skipped: list[str]
    freed_bytes: int
    dry_run: bool = False


def _parse_datetime(value: str | None) -> datetime | None:
    """Разбирает ISO-строку в timezone-aware datetime, возвращая None при ошибке."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _version_key(tag: str) -> tuple[int, int, int, int]:
    """Преобразует тег в сравниваемый кортеж из четырёх числовых компонентов."""
    match = _VERSION_PATTERN.match(tag.strip())
    if match is None:
        return (0, 0, 0, 0)
    parts = [int(part) for part in match.group(1).split(".")][:4]
    padded = parts + [0] * (4 - len(parts))
    return (padded[0], padded[1], padded[2], padded[3])


def _safe_tag(tag: str) -> str:
    """Приводит тег релиза к безопасному имени каталога."""
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "-", tag.strip()).strip(".-")
    return cleaned or "latest"


def _children_sorted(base_dir: Path) -> list[Path]:
    """Возвращает содержимое каталога, упорядоченное от новых версий к старым."""
    try:
        items = list(base_dir.iterdir())
    except OSError:
        return []
    return sorted(items, key=lambda item: (_version_key(item.name), item.name), reverse=True)


def _manifest_path(root: Path) -> Path:
    """Возвращает путь к manifest.json каталога установки."""
    return root / _MANIFEST_NAME


def _empty_manifest() -> _Manifest:
    """Создаёт пустой manifest каталога установки."""
    return {"version": _MANIFEST_VERSION, "last_update_check": None, "installations": []}


def _load_manifest(root: Path) -> _Manifest:
    """Читает manifest.json, возвращая пустой манифест при отсутствии или повреждении файла."""
    path = _manifest_path(root)
    if not path.is_file():
        return _empty_manifest()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Не удалось прочитать %s: %s", path, exc)
        return _empty_manifest()
    if not isinstance(raw, dict):
        logger.warning("Некорректный формат %s: ожидался JSON-объект", path)
        return _empty_manifest()

    installations: list[_ManifestEntry] = []
    raw_installations = raw.get("installations")
    if isinstance(raw_installations, list):
        for item in raw_installations:
            if not isinstance(item, dict):
                continue
            tag = item.get("tag")
            if not isinstance(tag, str) or not tag:
                continue
            installations.append(
                {
                    "tag": tag,
                    "asset": str(item.get("asset") or ""),
                    "platform": str(item.get("platform") or ""),
                    "installed_at": str(item.get("installed_at") or ""),
                    "exe_path": str(item.get("exe_path") or ""),
                    "sha256": str(item.get("sha256") or ""),
                }
            )

    last_check = raw.get("last_update_check")
    return {
        "version": _MANIFEST_VERSION,
        "last_update_check": last_check if isinstance(last_check, str) else None,
        "installations": installations,
    }


def _save_manifest(root: Path, manifest: _Manifest) -> None:
    """Атомарно записывает manifest.json каталога установки.

    Args:
        root: Каталог установки fingerprint-chromium.
        manifest: Манифест с полным актуальным списком сборок.
    """
    ensure_dir(root)
    content = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write(_manifest_path(root), content + "\n")


def _sorted_entries(manifest: _Manifest) -> list[_ManifestEntry]:
    """Упорядочивает записи манифеста от новых версий к старым."""
    return sorted(
        manifest["installations"],
        key=lambda entry: (_version_key(entry["tag"]), entry["tag"]),
        reverse=True,
    )


def _directory_size(path: Path) -> int:
    """Считает суммарный размер файлов в каталоге, игнорируя ошибки доступа."""
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def _mtime(path: Path) -> datetime | None:
    """Возвращает время последнего изменения пути в UTC."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except OSError:
        return None


def _find_exe_recursive(base_dir: Path, depth: int) -> str | None:
    """Рекурсивно ищет исполняемый файл Chromium до указанной глубины."""
    if depth <= 0:
        return None
    for child in _children_sorted(base_dir):
        try:
            if child.is_dir():
                if child.name.startswith("."):
                    continue
                found = _find_exe_recursive(child, depth - 1)
                if found:
                    return found
            elif child.name in _EXECUTABLE_NAMES:
                return str(child.resolve())
        except OSError:
            continue
    return None


def _find_exe_in_dir(base_dir: Path, *, max_depth: int = 3) -> str | None:
    """Ищет исполняемый файл Chromium: сначала по manifest.json, затем обходом каталогов.

    Args:
        base_dir: Каталог установки fingerprint-chromium.
        max_depth: Максимальная глубина обхода при отсутствии манифеста.

    Returns:
        Абсолютный путь к бинарнику или None, если он не найден.
    """
    if not base_dir.exists():
        return None

    if _manifest_path(base_dir).is_file():
        for entry in _sorted_entries(_load_manifest(base_dir)):
            relative_exe = entry["exe_path"]
            if not relative_exe:
                continue
            candidate = base_dir / relative_exe
            if candidate.is_file():
                return str(candidate.resolve())

    for exe_name in _EXECUTABLE_NAMES:
        direct = base_dir / exe_name
        if direct.is_file():
            return str(direct.resolve())

    return _find_exe_recursive(base_dir, max_depth)


def _exe_path_of(install_dir: Path) -> Path | None:
    """Возвращает путь к бинарнику внутри каталога сборки."""
    found = _find_exe_in_dir(install_dir)
    return Path(found) if found else None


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


def _resolve_root(directory: str | Path | None) -> Path:
    """Возвращает каталог установки: явный аргумент или общий каталог устройства."""
    if directory is None:
        return get_default_fingerprint_chromium_dir()
    return Path(directory).expanduser()


def _collect_installations(root: Path) -> list[Installation]:
    """Собирает установленные сборки из manifest.json и каталогов с версиями.

    Args:
        root: Каталог установки fingerprint-chromium.

    Returns:
        Список сборок, упорядоченный от новой версии к старой.
    """
    if not root.exists():
        return []

    manifest = _load_manifest(root)
    installations: dict[str, Installation] = {}

    for entry in _sorted_entries(manifest):
        tag = entry["tag"]
        install_dir = root / _safe_tag(tag)
        if not install_dir.is_dir():
            continue
        relative_exe = entry["exe_path"]
        candidate = root / relative_exe if relative_exe else None
        exe_path = (
            candidate
            if candidate is not None and candidate.is_file()
            else _exe_path_of(install_dir)
        )
        installations[tag] = Installation(
            tag=tag,
            path=install_dir,
            exe_path=exe_path,
            size_bytes=_directory_size(install_dir),
            installed_at=_parse_datetime(entry["installed_at"]) or _mtime(install_dir),
            asset=entry["asset"] or None,
            sha256=entry["sha256"] or None,
        )

    for child in _children_sorted(root):
        if child.name.startswith(".") or not child.is_dir():
            continue
        if _VERSION_PATTERN.match(child.name) is None or child.name in installations:
            continue
        installations[child.name] = Installation(
            tag=child.name,
            path=child,
            exe_path=_exe_path_of(child),
            size_bytes=_directory_size(child),
            installed_at=_mtime(child),
        )

    return sorted(
        installations.values(),
        key=lambda installation: (_version_key(installation.tag), installation.tag),
        reverse=True,
    )


def list_fingerprint_chromium_installations(
    directory: str | Path | None = None,
) -> list[Installation]:
    """Перечисляет установленные сборки fingerprint-chromium без обращения к сети.

    Args:
        directory: Каталог установки (по умолчанию общий каталог устройства).

    Returns:
        Список сборок, упорядоченный от новой версии к старой; пустой, если каталога нет.
    """
    return _collect_installations(_resolve_root(directory))


def discover_fingerprint_chromium_executable(
    custom_path: str | Path | None = None,
    *,
    extra_search_dirs: Iterable[str | Path] | None = None,
) -> str | None:
    """Выполняет автопоиск бинарника fingerprint-chromium в указанных и стандартных каталогах.

    Внутри каталога установки выбирается самая новая сборка по manifest.json, а при его
    отсутствии — обход каталогов от новых версий к старым. Сетевых запросов не делает.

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
            found = _find_exe_in_dir(p)
            if found:
                return found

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
        found = _find_exe_in_dir(base)
        if found:
            logger.info("Обнаружен fingerprint-chromium: %s", found)
            return found

    which_match = shutil.which("fingerprint-chromium")
    if which_match:
        return which_match

    return None


def prune_fingerprint_chromium(
    directory: str | Path | None = None,
    *,
    keep: int = 2,
    older_than_days: int | None = None,
    dry_run: bool = False,
) -> PruneResult:
    """Удаляет старые сборки fingerprint-chromium, оставляя актуальные.

    Самые новые ``keep`` сборок не удаляются никогда. Удаление выполняется через
    ``browser_stealth.fs.remove_path``: если файлы заняты запущенным Chromium, сборка
    пропускается и попадает в ``PruneResult.skipped``. Сетевых запросов не делает.

    Args:
        directory: Каталог установки (по умолчанию общий каталог устройства).
        keep: Сколько самых новых сборок оставить (минимум одна).
        older_than_days: Удалять только сборки старше указанного числа дней.
        dry_run: Только показать, что было бы удалено, ничего не удаляя.

    Returns:
        Результат очистки с удалёнными, пропущенными сборками и освобождённым объёмом.

    Raises:
        ValueError: Если ``keep`` меньше единицы или ``older_than_days`` отрицателен.
    """
    if keep < 1:
        raise ValueError("keep должен быть не меньше 1: актуальная сборка не удаляется никогда.")
    if older_than_days is not None and older_than_days < 0:
        raise ValueError("older_than_days не может быть отрицательным.")

    root = _resolve_root(directory)
    installations = _collect_installations(root)
    if not installations:
        return PruneResult(removed=[], skipped=[], freed_bytes=0, dry_run=dry_run)

    cutoff = utc_now() - timedelta(days=older_than_days) if older_than_days is not None else None
    removed: list[str] = []
    skipped: list[str] = []
    freed_bytes = 0

    for installation in installations[keep:]:
        if (
            cutoff is not None
            and installation.installed_at is not None
            and installation.installed_at > cutoff
        ):
            continue
        if dry_run:
            removed.append(installation.tag)
            freed_bytes += installation.size_bytes
            continue
        success = remove_path(installation.path, on_locked="warn")
        if not success or installation.path.exists():
            logger.warning(
                "Сборка fingerprint-chromium %s занята процессом и пропущена", installation.tag
            )
            skipped.append(installation.tag)
            continue
        logger.info("Удалена сборка fingerprint-chromium %s", installation.tag)
        removed.append(installation.tag)
        freed_bytes += installation.size_bytes

    if removed and not dry_run:
        manifest = _load_manifest(root)
        manifest["installations"] = [
            entry for entry in manifest["installations"] if entry["tag"] not in removed
        ]
        _save_manifest(root, manifest)

    return PruneResult(removed=removed, skipped=skipped, freed_bytes=freed_bytes, dry_run=dry_run)


def uninstall_fingerprint_chromium(
    directory: str | Path | None = None,
    *,
    tag: str | None = None,
) -> bool:
    """Удаляет одну установленную сборку fingerprint-chromium.

    Другие версии не затрагиваются. При блокировке файлов запущенным Chromium
    удаление пропускается и функция возвращает False. Сетевых запросов не делает.

    Args:
        directory: Каталог установки (по умолчанию общий каталог устройства).
        tag: Тег удаляемой сборки; None — самая новая установленная сборка.

    Returns:
        True, если каталог сборки удалён, иначе False.
    """
    root = _resolve_root(directory)
    installations = _collect_installations(root)
    if not installations:
        logger.warning("Сборки fingerprint-chromium не найдены в %s", root)
        return False

    target = (
        installations[0]
        if tag is None
        else next(
            (installation for installation in installations if installation.tag == tag),
            None,
        )
    )
    if target is None:
        logger.warning("Сборка fingerprint-chromium %s не найдена в %s", tag, root)
        return False

    success = remove_path(target.path, on_locked="warn")
    if not success or target.path.exists():
        logger.warning("Сборка fingerprint-chromium %s занята процессом и не удалена", target.tag)
        return False

    manifest = _load_manifest(root)
    manifest["installations"] = [
        entry for entry in manifest["installations"] if entry["tag"] != target.tag
    ]
    _save_manifest(root, manifest)
    logger.info("Удалена сборка fingerprint-chromium %s", target.tag)
    return True
