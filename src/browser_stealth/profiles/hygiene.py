"""Утилиты для очистки профилей браузера и сброса флагов аварийного завершения (Profile Hygiene & Crash Flags)."""

import json
import os
import stat
from pathlib import Path, PureWindowsPath
from typing import Any, cast

from browser_stealth.fs import atomic_write
from browser_stealth.logging import get_logger

logger = get_logger(__name__)

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _validate_relative_path(value: str, *, allow_empty: bool = False) -> Path:
    """Проверяет относительный путь до обращения к файловой системе."""
    if "\x00" in value:
        raise ValueError("Путь не может содержать NUL")
    if not value:
        if allow_empty:
            return Path()
        raise ValueError("Путь не может быть пустым")

    windows_path = PureWindowsPath(value)
    if windows_path.drive or windows_path.root:
        raise ValueError("Путь должен быть относительным")

    # Проверяем оба разделителя, чтобы traversal не зависел от текущей ОС.
    parts = value.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("Путь содержит недопустимый компонент")
    if any(PureWindowsPath(part).drive or PureWindowsPath(part).root for part in parts):
        raise ValueError("Компонент пути не может содержать drive или root")
    return Path(*parts)


def _resolve_contained(root: Path, relative: Path, *, allow_root: bool = False) -> Path:
    """Проверяет containment через relative_to, а не через префикс строки."""
    try:
        resolved = (root / relative).resolve()
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"Путь выходит за корень профиля: {relative}") from exc
    if resolved == root and not allow_root:
        raise ValueError("Путь не может указывать на корень профиля")
    return resolved


def _is_reparse_point(path: Path) -> bool:
    """Отбраковывает symlink, junction и другие Windows reparse points."""
    file_stat = path.lstat()
    if path.is_symlink() or stat.S_ISLNK(file_stat.st_mode):
        return True
    attributes: int = getattr(file_stat, "st_file_attributes", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


def _is_safe_path(root: Path, path: Path, *, allow_root: bool = False) -> bool:
    """Проверяет каждый компонент пути и не проходит через ссылки."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    if not relative.parts and not allow_root:
        return False
    if any(part in ("", ".", "..") for part in relative.parts):
        return False
    try:
        _resolve_contained(root, relative, allow_root=allow_root)
    except ValueError:
        return False

    current = root
    for part in relative.parts:
        current = current / part
        try:
            if _is_reparse_point(current):
                return False
        except FileNotFoundError:
            break
        except OSError:
            return False
    return True


def _remove_contained_path(root: Path, target: Path) -> int:
    """Удаляет путь снизу вверх без перехода по ссылкам и возвращает размер файлов."""
    if not _is_safe_path(root, target):
        logger.warning("Пропущен небезопасный путь при очистке: %s", target)
        return 0

    try:
        if _is_reparse_point(target):
            logger.warning("Пропущена ссылка или reparse point: %s", target)
            return 0
        target_stat = target.lstat()
    except FileNotFoundError:
        return 0
    except OSError as exc:
        logger.debug("Не удалось проверить элемент очистки %s: %s", target, exc)
        return 0

    if stat.S_ISREG(target_stat.st_mode):
        size = target_stat.st_size
        try:
            if not _is_safe_path(root, target):
                logger.warning("Пропущен небезопасный файл при очистке: %s", target)
                return 0
            target.unlink()
        except FileNotFoundError:
            return 0
        except OSError as exc:
            logger.debug("Не удалось удалить файл %s: %s", target, exc)
            return 0
        return size

    if not stat.S_ISDIR(target_stat.st_mode):
        logger.debug("Пропущен нерегулярный элемент очистки: %s", target)
        return 0

    freed_bytes = 0
    try:
        if not _is_safe_path(root, target):
            logger.warning("Пропущен небезопасный каталог при очистке: %s", target)
            return 0
        # os.scandir только перечисляет детей; ссылки и типы проверяются отдельно.
        with os.scandir(target) as entries:
            children: list[Path] = []
            for entry in entries:
                if entry.is_symlink():
                    logger.warning("Пропущена ссылка при сканировании: %s", entry.path)
                    continue
                children.append(Path(entry.path))
    except FileNotFoundError:
        return 0
    except OSError as exc:
        logger.debug("Не удалось просканировать каталог %s: %s", target, exc)
        return 0

    for child in children:
        freed_bytes += _remove_contained_path(root, child)

    try:
        if not _is_safe_path(root, target):
            logger.warning("Пропущен небезопасный каталог перед удалением: %s", target)
            return freed_bytes
        target.rmdir()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.debug("Не удалось удалить каталог %s: %s", target, exc)
    return freed_bytes


def _profile_dirs(root: Path, profile_relative: Path) -> list[Path]:
    """Возвращает каталоги профиля, которые разрешено трогать санитайзеру.

    ``Default`` затрагивается только при пустом имени профиля или имени
    ``Default``, чтобы очистка ``Profile 1`` не меняла чужой профиль по соседству.
    """
    directories: list[Path] = []
    if profile_relative.parts:
        directories.append(root / profile_relative)
    else:
        directories.append(root)
    include_default = not profile_relative.parts or profile_relative == Path("Default")
    if include_default:
        default_dir = root / "Default"
        if default_dir not in directories:
            directories.append(default_dir)
    return directories


def sanitize_profile(
    profile_path: str | Path,
    *,
    reset_crash_flags: bool = True,
    clear_sessions: bool = True,
    profile_dir_name: str = "Default",
    restore_on_startup: int = 1,
) -> bool:
    """Очищает профиль Chromium от артефактов падений и сбрасывает флаги некорректного завершения.

    Предотвращает появление инфобара и модального диалога "Восстановить страницы? Chromium завершился некорректно",
    который искажает геометрию окна (viewport), перехватывает фокус, сдвигает координаты кликов и детектируется
    антифрод-системами как признак автоматизации.

    Если профиль заблокирован запущенным процессом (``is_profile_locked``),
    очистка не выполняется: возвращается ``False``.

    Args:
        profile_path: Путь к корневой директории пользовательских данных Chromium (user_data_dir)
            или непосредственно к каталогу профиля (например, Default).
        reset_crash_flags: Сбросить флаги exit_type в "Normal" и exited_cleanly в True в файле Preferences и Local State.
        clear_sessions: Очистить директории и файлы сохраненных сессий и вкладок (Default/Sessions,
            Session_*, Tabs_*).
        profile_dir_name: Имя поддиректории профиля Chromium (по умолчанию "Default").
        restore_on_startup: Значение session.restore_on_startup (1 = открывать новую вкладку).

    Returns:
        True, если очистка выполнена успешно или директория валидна; False в случае ошибки
        или если профиль заблокирован другим процессом.
    """
    try:
        profile_relative = _validate_relative_path(profile_dir_name, allow_empty=True)
    except ValueError as exc:
        logger.warning("Недопустимое имя каталога профиля %r: %s", profile_dir_name, exc)
        return False

    root = Path(profile_path).resolve()
    if not root.exists():
        logger.debug("Каталог профиля не существует: %s", root)
        return False
    if is_profile_locked(root):
        logger.warning("Профиль заблокирован другим процессом, очистка пропущена: %s", root)
        return False

    directories = _profile_dirs(root, profile_relative)

    # 1. Поиск всех возможных файлов Preferences
    candidate_prefs: list[Path] = []
    pref_candidates = [directory / "Preferences" for directory in directories]
    pref_candidates.append(root / "Preferences")
    for pref_candidate in pref_candidates:
        if not _is_safe_path(root, pref_candidate):
            logger.warning("Пропущен небезопасный кандидат Preferences: %s", pref_candidate)
            continue
        if pref_candidate.is_file() and pref_candidate not in candidate_prefs:
            candidate_prefs.append(pref_candidate)

    if reset_crash_flags:
        for prefs_file in candidate_prefs:
            if not _is_safe_path(root, prefs_file):
                logger.warning("Пропущен небезопасный Preferences: %s", prefs_file)
                continue
            try:
                data = json.loads(prefs_file.read_text(encoding="utf-8"))
                modified = False

                # Сброс флагов некорректного завершения в секции 'profile'
                if "profile" not in data or not isinstance(data["profile"], dict):
                    data["profile"] = {}
                    modified = True

                prof = data["profile"]
                if prof.get("exit_type") not in ("Normal", "none"):
                    prof["exit_type"] = "Normal"
                    modified = True
                if prof.get("exited_cleanly") is not True:
                    prof["exited_cleanly"] = True
                    modified = True

                # Верхний уровень (старые или кастомные сборки Chromium)
                if data.get("exit_type") and data.get("exit_type") not in ("Normal", "none"):
                    data["exit_type"] = "Normal"
                    modified = True
                if "exited_cleanly" in data and data.get("exited_cleanly") is not True:
                    data["exited_cleanly"] = True
                    modified = True

                # Сброс restore_on_startup и session флагов
                if "session" not in data or not isinstance(data["session"], dict):
                    data["session"] = {}
                    modified = True

                session = data["session"]
                if session.get("restore_on_startup") != restore_on_startup:
                    session["restore_on_startup"] = restore_on_startup
                    modified = True
                if session.get("restore_after_crash") is True:
                    session["restore_after_crash"] = False
                    modified = True

                if modified:
                    json_str = json.dumps(data, ensure_ascii=False, indent=2)
                    if not _is_safe_path(root, prefs_file):
                        logger.warning(
                            "Пропущена запись в небезопасный Preferences: %s", prefs_file
                        )
                        continue
                    atomic_write(prefs_file, json_str, mode="w", encoding="utf-8")
                    logger.debug("Флаги некорректного завершения сброшены в %s", prefs_file)
            except Exception as exc:
                logger.warning("Не удалось обновить Preferences профиля %s: %s", prefs_file, exc)

        # Сброс флагов падения в Local State (в корне user_data_dir)
        local_state_file = root / "Local State"
        if not _is_safe_path(root, local_state_file):
            logger.warning("Пропущен небезопасный Local State: %s", local_state_file)
        elif local_state_file.is_file():
            try:
                if not _is_safe_path(root, local_state_file):
                    logger.warning(
                        "Пропущено чтение небезопасного Local State: %s", local_state_file
                    )
                else:
                    ls_data = json.loads(local_state_file.read_text(encoding="utf-8"))
                    ls_modified = False

                    # Проверка info_cache в profile
                    if isinstance(ls_data.get("profile"), dict):
                        info_cache = ls_data["profile"].get("info_cache")
                        if isinstance(info_cache, dict):
                            for prof_entry in info_cache.values():
                                if isinstance(prof_entry, dict):
                                    if prof_entry.get("exit_type") not in ("Normal", "none", None):
                                        prof_entry["exit_type"] = "Normal"
                                        ls_modified = True
                                    if prof_entry.get("exited_cleanly") is False:
                                        prof_entry["exited_cleanly"] = True
                                        ls_modified = True

                    if isinstance(ls_data.get("was"), dict) and ls_data["was"].get("restarted"):
                        ls_data["was"]["restarted"] = False
                        ls_modified = True

                    if ls_modified:
                        ls_json = json.dumps(ls_data, ensure_ascii=False, indent=2)
                        if not _is_safe_path(root, local_state_file):
                            logger.warning(
                                "Пропущена запись в небезопасный Local State: %s", local_state_file
                            )
                        else:
                            atomic_write(
                                local_state_file,
                                ls_json,
                                mode="w",
                                encoding="utf-8",
                            )
                            logger.debug(
                                "Флаги падений сброшены в Local State: %s", local_state_file
                            )
            except Exception as exc:
                logger.debug(
                    "Не удалось обновить Local State профиля %s: %s", local_state_file, exc
                )

    # 2. Очистка артефактов сессий и вкладок
    if clear_sessions:
        session_dirs = [directory / "Sessions" for directory in directories]
        root_sessions = root / "Sessions"
        if root_sessions not in session_dirs:
            session_dirs.append(root_sessions)
        seen_dirs: set[Path] = set()

        for s_dir in session_dirs:
            if not _is_safe_path(root, s_dir):
                logger.warning("Пропущен небезопасный каталог Sessions: %s", s_dir)
                continue
            if s_dir.is_dir() and s_dir not in seen_dirs:
                seen_dirs.add(s_dir)
                try:
                    if not _is_safe_path(root, s_dir):
                        logger.warning("Пропущено сканирование небезопасного Sessions: %s", s_dir)
                        continue
                    for file_path in s_dir.iterdir():
                        if not _is_safe_path(root, file_path):
                            logger.warning("Пропущен небезопасный файл сессии: %s", file_path)
                            continue
                        if file_path.is_file():
                            try:
                                if not _is_safe_path(root, file_path):
                                    logger.warning(
                                        "Пропущено удаление небезопасного файла сессии: %s",
                                        file_path,
                                    )
                                    continue
                                file_path.unlink(missing_ok=True)
                            except (PermissionError, OSError) as exc:
                                logger.debug(
                                    "Файл сессии занят процессом Chromium (%s), пропуск: %s",
                                    file_path.name,
                                    exc,
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Не удалось удалить файл сессии %s: %s", file_path, exc
                                )
                    try:
                        if not _is_safe_path(root, s_dir):
                            logger.warning("Пропущено удаление небезопасного Sessions: %s", s_dir)
                            continue
                        s_dir.rmdir()
                    except (PermissionError, OSError) as exc:
                        logger.debug("Каталог Sessions не удален (%s): %s", s_dir, exc)
                    logger.debug("Очищены файлы сохраненных вкладок в %s", s_dir)
                except Exception as exc:
                    logger.warning("Не удалось очистить каталог сессий %s: %s", s_dir, exc)

        # Очистка файлов Session_* и Tabs_* в корне профиля
        target_parents = [*directories, root]
        deduped_parents: list[Path] = []
        for parent in target_parents:
            if parent not in deduped_parents:
                deduped_parents.append(parent)
        target_parents = deduped_parents
        seen_parents: set[Path] = set()
        for parent_dir in target_parents:
            if not _is_safe_path(root, parent_dir, allow_root=True):
                logger.warning("Пропущен небезопасный каталог поиска сессий: %s", parent_dir)
                continue
            if parent_dir.is_dir() and parent_dir not in seen_parents:
                seen_parents.add(parent_dir)
                for pattern in (
                    "Session_*",
                    "Tabs_*",
                    "Current Session",
                    "Current Tabs",
                    "Last Session",
                    "Last Tabs",
                ):
                    if not _is_safe_path(root, parent_dir, allow_root=True):
                        logger.warning("Пропущен небезопасный поиск сессий: %s", parent_dir)
                        continue
                    for target in parent_dir.glob(pattern):
                        if not _is_safe_path(root, target):
                            logger.warning("Пропущен небезопасный артефакт сессии: %s", target)
                            continue
                        try:
                            if target.is_file():
                                if not _is_safe_path(root, target):
                                    logger.warning(
                                        "Пропущено удаление небезопасного файла сессии: %s", target
                                    )
                                    continue
                                target.unlink(missing_ok=True)
                            elif target.is_dir():
                                _remove_contained_path(root, target)
                            logger.debug("Удален артефакт сессии Chromium: %s", target)
                        except (PermissionError, OSError) as exc:
                            logger.debug(
                                "Файл сессии занят процессом (%s), пропуск: %s", target.name, exc
                            )
                        except Exception as exc:
                            logger.warning("Не удалось удалить артефакт сессии %s: %s", target, exc)

    return True


def clean_profile_cache(
    profile_dir: str | Path,
    *,
    extra_subdirs: list[str] | None = None,
) -> int:
    """Безопасно очищает временные кэши Chromium для предотвращения разрастания диска.

    Удаляет вторичные директории кэша (Cache, Code Cache, GPUCache, Crashpad),
    сохраняя критические данные аутентификации: Cookies, Local Storage, IndexedDB,
    Preferences и Web Data.

    Args:
        profile_dir: Путь к директории профиля Chromium.
        extra_subdirs: Дополнительные относительные пути подкаталогов для очистки.

    Returns:
        Общее количество освобожденных байт.

    Raises:
        ValueError: Если дополнительный путь небезопасен или выходит за корень профиля.
    """
    extra_paths: list[Path] = []
    for extra_subdir in extra_subdirs or []:
        try:
            extra_paths.append(_validate_relative_path(extra_subdir))
        except ValueError as exc:
            raise ValueError(
                f"Недопустимый дополнительный каталог кэша {extra_subdir!r}: {exc}"
            ) from exc

    root = Path(profile_dir).resolve()
    # Все пользовательские пути проверяются до удаления хотя бы одного встроенного кэша.
    for extra_path in extra_paths:
        try:
            _resolve_contained(root, extra_path)
        except ValueError as exc:
            raise ValueError(f"Дополнительный каталог кэша {extra_path} небезопасен") from exc
        if not _is_safe_path(root, root / extra_path):
            raise ValueError(f"Дополнительный каталог кэша {extra_path} проходит через ссылку")

    if not root.exists():
        return 0

    cache_targets = [
        Path("Cache"),
        Path("Code Cache"),
        Path("GPUCache"),
        Path("DawnGraphiteCache"),
        Path("DawnWebGPUCache"),
        Path("Crashpad"),
        Path("Default/Cache"),
        Path("Default/Code Cache"),
        Path("Default/GPUCache"),
        Path("Default/DawnGraphiteCache"),
        Path("Default/DawnWebGPUCache"),
        Path("Default/Service Worker/CacheStorage"),
        Path("Default/Service Worker/ScriptCache"),
    ]
    cache_targets.extend(extra_paths)

    freed_bytes = 0
    for rel_target in cache_targets:
        freed_bytes += _remove_contained_path(root, root / rel_target)

    return freed_bytes


def sanitize_profile_crash_state(profile_dir: str | Path) -> bool:
    """Сбрасывает флаги аварийного закрытия Chromium, предотвращая модальное окно 'Восстановить страницы'.

    Алиас для `sanitize_profile(profile_dir, reset_crash_flags=True, clear_sessions=True)`.

    Args:
        profile_dir: Путь к директории профиля пользователя Chrome.

    Returns:
        True, если очистка выполнена успешно.
    """
    return sanitize_profile(profile_dir, reset_crash_flags=True, clear_sessions=True)


def _parse_singleton_pid(target: str) -> int | None:
    """Извлекает pid из цели симлинка ``hostname-pid``."""
    _, separator, pid_part = target.rpartition("-")
    if not separator or not pid_part.isdigit():
        return None
    pid = int(pid_part)
    return pid if pid > 0 else None


def _process_alive(pid: int) -> bool:
    """Проверяет, существует ли процесс с указанным pid."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            process_query_limited_information = 0x1000
            # windll есть только в Windows-сборке ctypes; cast нужен, чтобы
            # mypy на Linux не падал на отсутствующем атрибуте.
            kernel32 = cast(Any, ctypes).windll.kernel32
            handle = kernel32.OpenProcess(process_query_limited_information, 0, pid)
            if not handle:
                # ERROR_ACCESS_DENIED — процесс существует
                return bool(kernel32.GetLastError() == 5)
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            # Не рискуем ошибочно признать живой процесс мёртвым.
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _singleton_lock_active(candidate: Path) -> bool:
    """Проверяет POSIX-симлинк блокировки через lstat и pid в цели."""
    try:
        file_stat = candidate.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    if not stat.S_ISLNK(file_stat.st_mode):
        # Обычный файл/каталог с именем блокировки трактуем консервативно.
        return True
    try:
        target = os.readlink(candidate)
    except OSError:
        return True
    pid = _parse_singleton_pid(target)
    if pid is None:
        return True
    return _process_alive(pid)


def is_profile_locked(profile_dir: str | Path) -> bool:
    """Проверяет, заблокирован ли каталог профиля другим запущенным процессом Chromium.

    Сканирует файлы блокировок Chrome: `lockfile`, POSIX-симлинки
    `SingletonLock`/`SingletonCookie`/`SingletonSocket` (через ``lstat`` и
    разбор pid из цели, чтобы висячая ссылка на умерший процесс не считалась
    блокировкой), а также доступ к базе `Default/Web Data` только на чтение.

    Args:
        profile_dir: Путь к директории профиля Chrome.

    Returns:
        True, если каталог профиля заблокирован или используется другим процессом.
    """
    root = Path(profile_dir).resolve()
    if not root.exists():
        return False

    for base in (root, root / "Default"):
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            candidate = base / name
            if os.path.lexists(candidate) and _singleton_lock_active(candidate):
                return True

    candidates = [
        root / "lockfile",
        root / "Default" / "lockfile",
        root / "Default" / "Web Data",
        root / "Web Data",
    ]

    for candidate in candidates:
        if candidate.is_file():
            try:
                with open(candidate, "rb"):
                    pass
            except (PermissionError, OSError):
                return True
    return False


__all__ = [
    "clean_profile_cache",
    "is_profile_locked",
    "sanitize_profile",
    "sanitize_profile_crash_state",
]
