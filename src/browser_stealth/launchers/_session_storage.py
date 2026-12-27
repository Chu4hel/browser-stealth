"""Файловые операции с сессионными артефактами профилей Chromium."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

from browser_stealth.fs import atomic_write, ensure_dir
from browser_stealth.logging import get_logger
from browser_stealth.profiles.hygiene import (
    _is_safe_path,
    sanitize_profile,
    sanitize_profile_crash_state,
)

logger = get_logger(__name__)

_SESSION_FILE_PATTERNS = (
    "Session_*",
    "Tabs_*",
    "Current Session",
    "Current Tabs",
    "Last Session",
    "Last Tabs",
)


def _is_safe_session_path(root: Path, path: Path, *, allow_root: bool = False) -> bool:
    """Проверяет, что путь сессионного артефакта безопасен и находится внутри root."""
    if _is_safe_path(root, path, allow_root=allow_root):
        return True
    logger.warning("Пропущен небезопасный путь сессионного артефакта: %s", path)
    return False


def _iter_safe_session_files(root: Path, directory: Path) -> Iterator[Path]:
    """Обходит каталог, пробрасывая ошибки чтения и пропуская ссылки."""
    with os.scandir(directory) as entries:
        for entry in entries:
            path = Path(entry.path)
            if not _is_safe_session_path(root, path):
                continue
            if entry.is_dir(follow_symlinks=False):
                yield from _iter_safe_session_files(root, path)
            elif entry.is_file(follow_symlinks=False):
                yield path


def _session_entries(profile_path: Path) -> list[Path]:
    """Возвращает относительные пути безопасных сессионных артефактов профиля."""
    entries: list[Path] = []
    for rel_dir in (Path("Default") / "Sessions", Path("Sessions")):
        directory = profile_path / rel_dir
        if not _is_safe_session_path(profile_path, directory) or not directory.is_dir():
            continue
        has_files = False
        for _ in _iter_safe_session_files(profile_path, directory):
            has_files = True
        if has_files:
            entries.append(rel_dir)
    for parent_rel in (Path("Default"), Path(".")):
        parent = profile_path / parent_rel
        if not _is_safe_session_path(profile_path, parent, allow_root=True) or not parent.is_dir():
            continue
        for pattern in _SESSION_FILE_PATTERNS:
            for item in parent.glob(pattern):
                if not _is_safe_session_path(profile_path, item):
                    continue
                if item.is_file():
                    rel = item.relative_to(profile_path)
                    if rel not in entries:
                        entries.append(rel)
    return entries


def _copy_session_entries(source_root: Path, target_root: Path, entries: list[Path]) -> None:
    """Копирует сессионные артефакты, отклоняя пути вне корня и ссылки."""
    for rel in entries:
        source = source_root / rel
        target = target_root / rel
        if not _is_safe_session_path(source_root, source):
            continue
        if not _is_safe_session_path(target_root, target):
            continue
        if source.is_dir():
            ensure_dir(target)
            for item in _iter_safe_session_files(source_root, source):
                item_rel = item.relative_to(source_root)
                target_item = target_root / item_rel
                if not _is_safe_session_path(target_root, target_item):
                    continue
                ensure_dir(target_item.parent)
                shutil.copy2(item, target_item)
        elif source.is_file():
            ensure_dir(target.parent)
            shutil.copy2(source, target)


def _session_entry_files(root: Path, entries: list[Path]) -> list[Path]:
    """Возвращает относительные пути файлов перечисленных сессионных артефактов."""
    files: list[Path] = []
    for rel in entries:
        source = root / rel
        if not _is_safe_session_path(root, source):
            continue
        if source.is_dir():
            files.extend(item.relative_to(root) for item in _iter_safe_session_files(root, source))
        elif source.is_file():
            files.append(rel)
    return files


def _clear_profile_session_entries(profile_path: Path) -> None:
    """Удаляет сессионные файлы профиля, оставшиеся после незавершённого восстановления."""
    for rel in _session_entries(profile_path):
        target = profile_path / rel
        if not _is_safe_session_path(profile_path, target):
            continue
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Не удалось удалить частично восстановленный файл '%s': %s", target, exc)
            raise


def _remove_restore_marker(profile_path: Path, restore_marker: Path) -> None:
    """Снимает признак незавершённого восстановления сессии профиля."""
    if not restore_marker.exists():
        return
    try:
        restore_marker.unlink()
    except OSError as exc:
        logger.warning(
            "Не удалось снять признак незавершённого восстановления сессии профиля '%s': %s",
            profile_path,
            exc,
        )
        raise


def _remove_temp_session_dir(profile_path: Path, temp_dir: Path) -> bool:
    """Удаляет временный каталог снимка; False, если безопасно очистить не удалось."""
    if not _is_safe_session_path(profile_path, temp_dir):
        return False
    if not temp_dir.exists():
        return True
    try:
        shutil.rmtree(temp_dir)
    except OSError as exc:
        logger.warning(
            "Не удалось очистить временный каталог снимка сессии '%s': %s", temp_dir, exc
        )
        return False
    if temp_dir.exists():
        logger.warning("Временный каталог снимка сессии '%s' не удалён полностью", temp_dir)
        return False
    return True


def _sanitize_profile_state(profile_path: Path, *, preserve_session_tabs: bool) -> None:
    """Сбрасывает флаги краша профиля с сохранением или очисткой сессионных вкладок."""
    if preserve_session_tabs:
        sanitize_profile(
            profile_path,
            reset_crash_flags=True,
            clear_sessions=False,
            restore_on_startup=1,
        )
        return
    sanitize_profile_crash_state(profile_path)


def _rollback_owner_state(
    launch_tokens: dict[Path, str],
    profile_path: Path,
    marker_path: Path,
    failed_token: str,
    previous_marker: str | None,
    previous_token: str | None,
) -> None:
    """Откатывает смену владельца профиля, если запуск браузера не состоялся."""
    if launch_tokens.get(profile_path) == failed_token:
        if previous_token is None:
            launch_tokens.pop(profile_path, None)
        else:
            launch_tokens[profile_path] = previous_token
    try:
        current_marker = marker_path.read_text(encoding="utf-8")
    except OSError:
        return
    if current_marker.strip() != failed_token:
        return
    try:
        if previous_marker is None:
            marker_path.unlink(missing_ok=True)
        else:
            atomic_write(marker_path, content=previous_marker)
    except OSError as exc:
        logger.warning("Не удалось восстановить прежний маркер владельца профиля: %s", exc)
