"""SQLite-инфраструктура, схема и мапперы строк для реестра профилей."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from browser_stealth.exceptions import StorageError
from browser_stealth.profiles._registry_models import (
    PortabilityManifest,
    ProfileLeaseRecord,
    ProfileRecord,
)
from browser_stealth.profiles.hygiene import is_profile_locked

_T = TypeVar("_T")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    profile_dir TEXT NOT NULL,
    profile_dir_norm TEXT NOT NULL UNIQUE,
    manifest_version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    fingerprint_metadata TEXT NOT NULL DEFAULT '{}',
    portability_manifest TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active',
    last_used_at REAL
);

CREATE TABLE IF NOT EXISTS profile_leases (
    profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL,
    lease_token TEXT NOT NULL,
    fencing_token INTEGER NOT NULL,
    lease_until REAL NOT NULL,
    last_heartbeat REAL NOT NULL,
    acquired_at REAL NOT NULL,
    released_at REAL,
    active INTEGER NOT NULL DEFAULT 1
);
"""


def normalize_windows_aware_path(path: str | Path) -> tuple[Path, str]:
    """Возвращает абсолютный ``Path`` и нормализованную строку с учётом ОС.

    Args:
        path: Исходный путь к каталогу профиля.

    Returns:
        Кортеж ``(resolved_path, normcase_str)``.
    """
    resolved = Path(path).expanduser().resolve()
    return resolved, os.path.normcase(str(resolved))


def connect_sqlite(db_path: Path, busy_timeout_ms: int) -> sqlite3.Connection:
    """Открывает соединение SQLite в режиме WAL с включёнными внешними ключами.

    Args:
        db_path: Путь к файлу SQLite.
        busy_timeout_ms: Таймаут ожидания блокировки в миллисекундах.

    Returns:
        Настроенное соединение ``sqlite3.Connection``.
    """
    conn = sqlite3.connect(
        str(db_path),
        timeout=max(1.0, busy_timeout_ms / 1000.0),
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def run_sqlite_tx(
    db_path: Path,
    busy_timeout_ms: int,
    fn: Callable[[sqlite3.Connection], _T],
) -> _T:
    """Выполняет функцию в транзакции ``BEGIN IMMEDIATE`` и переводит ошибки в ``StorageError``.

    Args:
        db_path: Путь к файлу SQLite.
        busy_timeout_ms: Таймаут ожидания блокировки.
        fn: Синхронная функция, принимающая ``sqlite3.Connection``.

    Returns:
        Результат выполнения ``fn``.

    Raises:
        StorageError: При ошибке SQLite.
    """
    conn = connect_sqlite(db_path, busy_timeout_ms)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = fn(conn)
            conn.execute("COMMIT")
            return result
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    except sqlite3.Error as exc:
        raise StorageError(f"Ошибка SQLite реестра профилей: {type(exc).__name__}") from exc
    finally:
        conn.close()


def run_sqlite_read(
    db_path: Path,
    busy_timeout_ms: int,
    fn: Callable[[sqlite3.Connection], _T],
) -> _T:
    """Выполняет только чтение без ``BEGIN IMMEDIATE`` и переводит ошибки в ``StorageError``.

    Файловый ввод-вывод (проверка блокировки профиля, чтение Web Data) должен
    выполняться вне транзакции, чтобы не удерживать блокировку записи SQLite.

    Args:
        db_path: Путь к файлу SQLite.
        busy_timeout_ms: Таймаут ожидания блокировки.
        fn: Синхронная функция, принимающая ``sqlite3.Connection``.

    Returns:
        Результат выполнения ``fn``.

    Raises:
        StorageError: При ошибке SQLite.
    """
    conn = connect_sqlite(db_path, busy_timeout_ms)
    try:
        return fn(conn)
    except sqlite3.Error as exc:
        raise StorageError(f"Ошибка SQLite реестра профилей: {type(exc).__name__}") from exc
    finally:
        conn.close()


def is_lease_row_active(row: sqlite3.Row | None, now: float) -> bool:
    """Проверяет, активна ли строка аренды на момент времени ``now``.

    Args:
        row: Строка таблицы ``profile_leases`` или ``None``.
        now: Текущее Unix-время.

    Returns:
        ``True``, если аренда активна и не истекла.
    """
    return bool(row is not None and int(row["active"]) == 1 and float(row["lease_until"]) > now)


def row_to_lease(row: sqlite3.Row) -> ProfileLeaseRecord:
    """Преобразует строку ``profile_leases`` в модель ``ProfileLeaseRecord``.

    Args:
        row: Строка таблицы ``profile_leases``.

    Returns:
        Экземпляр ``ProfileLeaseRecord``.
    """
    return ProfileLeaseRecord(
        profile_id=str(row["profile_id"]),
        owner_id=str(row["owner_id"]),
        lease_token=str(row["lease_token"]),
        fencing_token=int(row["fencing_token"]),
        lease_until=float(row["lease_until"]),
        last_heartbeat=float(row["last_heartbeat"]),
        acquired_at=float(row["acquired_at"]),
        released_at=float(row["released_at"]) if row["released_at"] is not None else None,
    )


def row_to_profile(
    row: sqlite3.Row,
    *,
    active_lease: bool,
    is_locked_fn: Callable[[Path], bool] | None = None,
) -> ProfileRecord:
    """Преобразует строку ``profiles`` в ``ProfileRecord`` с диагностикой lock-файла.

    Args:
        row: Строка таблицы ``profiles``.
        active_lease: Есть ли активная аренда профиля.
        is_locked_fn: Опциональная функция проверки lock-файла Chromium.

    Returns:
        Экземпляр ``ProfileRecord``.
    """
    p_dir = Path(str(row["profile_dir"]))
    check_locked = is_locked_fn or is_profile_locked
    locked = check_locked(p_dir) if p_dir.exists() else False
    possibly_stale = locked and not active_lease
    return ProfileRecord(
        id=str(row["id"]),
        display_name=str(row["display_name"]),
        profile_dir=p_dir,
        manifest_version=int(row["manifest_version"]),
        created_at=float(row["created_at"]),
        fingerprint_metadata=json.loads(str(row["fingerprint_metadata"])),
        portability=PortabilityManifest.model_validate_json(str(row["portability_manifest"])),
        state=row["state"],
        last_used_at=float(row["last_used_at"]) if row["last_used_at"] is not None else None,
        chromium_locked=locked,
        possibly_stale_process=possibly_stale,
    )


def verify_lease_active_sync(
    db_path: Path,
    *,
    profile_id: str,
    lease_token: str,
    fencing_token: int,
    now: float | None = None,
) -> bool:
    """Синхронно проверяет актуальность lease в SQLite реестре.

    Args:
        db_path: Путь к файлу SQLite реестра профилей.
        profile_id: Идентификатор профиля.
        lease_token: Токен аренды.
        fencing_token: Монотонный fencing-токен аренды.
        now: Текущее Unix-время для проверки; None — использовать ``time.time()``.

    Returns:
        True, если аренда активна и не истекла; иначе False.
    """
    if not db_path.exists():
        return False
    check_now = time.time() if now is None else now
    conn = connect_sqlite(db_path, 5000)
    try:
        row = conn.execute(
            """
            SELECT 1 FROM profile_leases
            WHERE profile_id=? AND lease_token=? AND fencing_token=? AND active=1 AND lease_until>?
            """,
            (profile_id, lease_token, fencing_token, check_now),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


__all__ = [
    "SCHEMA_SQL",
    "connect_sqlite",
    "is_lease_row_active",
    "normalize_windows_aware_path",
    "row_to_lease",
    "row_to_profile",
    "run_sqlite_read",
    "run_sqlite_tx",
    "verify_lease_active_sync",
]
