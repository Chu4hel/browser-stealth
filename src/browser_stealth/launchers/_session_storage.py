"""Файловые операции с сессионными артефактами профилей Chromium."""

from __future__ import annotations

import shutil
from pathlib import Path

from browser_stealth.fs import atomic_write, ensure_dir
from browser_stealth.logging import get_logger
from browser_stealth.profiles.hygiene import sanitize_profile, sanitize_profile_crash_state

logger = get_logger(__name__)

_SESSION_FILE_PATTERNS = (
    "Session_*",
    "Tabs_*",
    "Current Session",
    "Current Tabs",
    "Last Session",
    "Last Tabs",
)


def _session_entries(profile_path: Path) -> list[Path]:
    """Возвращает относительные пути сессионных артефактов профиля."""
    entries: list[Path] = []
    for rel_dir in (Path("Default") / "Sessions", Path("Sessions")):
        directory = profile_path / rel_dir
        if directory.is_dir() and any(item.is_file() for item in directory.rglob("*")):
            entries.append(rel_dir)
    for parent_rel in (Path("Default"), Path(".")):
        parent = profile_path / parent_rel
        if not parent.is_dir():
            continue
        for pattern in _SESSION_FILE_PATTERNS:
            for item in parent.glob(pattern):
                if item.is_file():
                    rel = item.relative_to(profile_path)
                    if rel not in entries:
                        entries.append(rel)
    return entries


def _copy_session_entries(source_root: Path, target_root: Path, entries: list[Path]) -> None:
    """Копирует перечисленные сессионные артефакты; ошибки пробрасывает вызывающему."""
    for rel in entries:
        source = source_root / rel
        target = target_root / rel
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        elif source.is_file():
            ensure_dir(target.parent)
            shutil.copy2(source, target)


def _session_entry_files(root: Path, entries: list[Path]) -> list[Path]:
    """Возвращает относительные пути файлов перечисленных сессионных артефактов."""
    files: list[Path] = []
    for rel in entries:
        source = root / rel
        if source.is_dir():
            files.extend(item.relative_to(root) for item in source.rglob("*") if item.is_file())
        elif source.is_file():
            files.append(rel)
    return files


def _clear_profile_session_entries(profile_path: Path) -> None:
    """Удаляет сессионные файлы профиля, оставшиеся после незавершённого восстановления."""
    for rel in _session_entries(profile_path):
        target = profile_path / rel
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
