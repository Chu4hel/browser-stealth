"""Атомарный SQLite-реестр профилей с fencing-арендой и восстановлением после падения."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from uuid import uuid4

from browser_stealth.errors import JSONScalar
from browser_stealth.exceptions import (
    BrowserSessionProfileError,
    ProfileLeaseLostError,
    StorageError,
)
from browser_stealth.fs import ensure_dir
from browser_stealth.profiles._registry_models import (
    PortabilityManifest,
    ProfileLeaseRecord,
    ProfileRecord,
    ProfileRef,
)
from browser_stealth.profiles.hygiene import is_profile_locked

_SCHEMA_SQL = """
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


def _normalize_windows_aware_path(path: str | Path) -> tuple[Path, str]:
    resolved = Path(path).expanduser().resolve()
    norm = os.path.normcase(str(resolved))
    return resolved, norm


def _connect_sqlite(db_path: Path, busy_timeout_ms: int) -> sqlite3.Connection:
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


def _row_to_lease(row: sqlite3.Row) -> ProfileLeaseRecord:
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


def _row_to_profile(row: sqlite3.Row, *, active_lease: bool) -> ProfileRecord:
    p_dir = Path(str(row["profile_dir"]))
    locked = is_profile_locked(p_dir) if p_dir.exists() else False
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
        now: Текущее Unix-время для проверки; None — использовать `time.time()`.

    Returns:
        True, если аренда активна и не истекла; иначе False.
    """
    if not db_path.exists():
        return False
    check_now = time.time() if now is None else now
    conn = _connect_sqlite(db_path, 5000)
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


class ProfileLease:
    """Активная аренда профиля с fencing_token и поддержкой async with."""

    def __init__(
        self,
        registry: ProfileRegistry,
        record: ProfileLeaseRecord,
        profile_dir: Path,
        *,
        ttl: float,
    ) -> None:
        self._registry = registry
        self._record = record
        self._profile_dir = profile_dir
        self._ttl = ttl
        self._released = False

    @property
    def profile_id(self) -> str:
        """Идентификатор арендованного профиля."""
        return self._record.profile_id

    @property
    def owner_id(self) -> str:
        """Идентификатор владельца аренды."""
        return self._record.owner_id

    @property
    def lease_token(self) -> str:
        """Уникальный токен текущей аренды."""
        return self._record.lease_token

    @property
    def fencing_token(self) -> int:
        """Монотонный fencing_token для защиты от устаревших воркеров."""
        return self._record.fencing_token

    @property
    def record(self) -> ProfileLeaseRecord:
        """Текущая запись аренды."""
        return self._record

    @property
    def profile_ref(self) -> ProfileRef:
        """Безопасная ссылка на арендованный профиль для BrowserSession."""
        return ProfileRef(
            profile_id=self._record.profile_id,
            profile_dir=self._profile_dir,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
            registry_db_path=self._registry.db_path,
        )

    async def heartbeat(self, *, ttl: float | None = None) -> ProfileLeaseRecord:
        """Продлевает срок действия аренды с проверкой token/fencing_token.

        Args:
            ttl: Новое время жизни аренды в секундах; None — использовать исходный TTL.

        Returns:
            Обновлённая запись аренды `ProfileLeaseRecord`.
        """
        updated = await self._registry.heartbeat(
            self._record.profile_id,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
            ttl=self._ttl if ttl is None else ttl,
        )
        self._record = updated
        return updated

    async def commit_usage(self) -> None:
        """Фиксирует обновление last_used_at, если lease не был reclaimed."""
        await self._registry.commit_usage(
            self._record.profile_id,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
        )

    async def release(self) -> ProfileLeaseRecord:
        """Освобождает аренду с проверкой token/fencing_token.

        Returns:
            Итоговая запись аренды `ProfileLeaseRecord` после освобождения.
        """
        if self._released:
            return self._record
        released = await self._registry.release(
            self._record.profile_id,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
        )
        self._record = released
        self._released = True
        return released

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if not self._released:
            try:
                await self.release()
            except ProfileLeaseLostError:
                if exc_val is None:
                    raise


class _AcquireOp:
    """Поддерживает как ``await registry.acquire(...)``, так и ``async with registry.acquire(...)``."""

    def __init__(self, coro_factory: Callable[[], Coroutine[Any, Any, ProfileLease]]) -> None:
        self._factory = coro_factory
        self._lease: ProfileLease | None = None

    def __await__(self) -> Any:
        return self._factory().__await__()

    async def __aenter__(self) -> ProfileLease:
        self._lease = await self._factory()
        return self._lease

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._lease is not None:
            await self._lease.__aexit__(exc_type, exc_val, exc_tb)


class ProfileRegistry:
    """SQLite-реестр профилей с транзакциями BEGIN IMMEDIATE и монотонным fencing."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        busy_timeout_ms: int = 5000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._db_path = Path(db_path).expanduser().resolve()
        self._busy_timeout_ms = busy_timeout_ms
        self._clock = clock or time.time
        ensure_dir(self._db_path.parent)
        conn = _connect_sqlite(self._db_path, self._busy_timeout_ms)
        try:
            conn.executescript(_SCHEMA_SQL)
        finally:
            conn.close()

    @property
    def db_path(self) -> Path:
        """Путь к файлу SQLite реестра."""
        return self._db_path

    def _run_tx(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        conn = _connect_sqlite(self._db_path, self._busy_timeout_ms)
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

    async def create_profile(
        self,
        profile_id: str,
        *,
        profile_dir: str | Path,
        display_name: str | None = None,
        fingerprint_metadata: dict[str, JSONScalar] | None = None,
        portability: PortabilityManifest | None = None,
    ) -> ProfileRecord:
        """Регистрирует новый профиль в реестре без секретов.

        Args:
            profile_id: Уникальный идентификатор профиля.
            profile_dir: Путь к каталогу профиля на диске.
            display_name: Отображаемое имя профиля; по умолчанию совпадает с `profile_id`.
            fingerprint_metadata: Безопасные метаданные фингерпринта.
            portability: Манифест переносимости профиля.

        Returns:
            Созданная запись `ProfileRecord`.
        """
        resolved_dir, norm_dir = _normalize_windows_aware_path(profile_dir)
        now = self._clock()
        record = ProfileRecord(
            id=profile_id,
            display_name=display_name or profile_id,
            profile_dir=resolved_dir,
            created_at=now,
            fingerprint_metadata=fingerprint_metadata or {},
            portability=portability or PortabilityManifest(),
        )

        def _tx(conn: sqlite3.Connection) -> ProfileRecord:
            existing = conn.execute(
                "SELECT id FROM profiles WHERE id=? OR profile_dir_norm=?",
                (record.id, norm_dir),
            ).fetchone()
            if existing is not None:
                raise BrowserSessionProfileError(
                    f"Профиль {record.id!r} или его каталог уже зарегистрированы"
                )
            conn.execute(
                """
                INSERT INTO profiles (
                    id, display_name, profile_dir, profile_dir_norm, manifest_version,
                    created_at, fingerprint_metadata, portability_manifest, state, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.display_name,
                    str(record.profile_dir),
                    norm_dir,
                    record.manifest_version,
                    record.created_at,
                    json.dumps(record.fingerprint_metadata),
                    record.portability.model_dump_json(),
                    record.state,
                    record.last_used_at,
                ),
            )
            return record

        return await asyncio.to_thread(self._run_tx, _tx)

    async def get_profile(self, profile_id: str) -> ProfileRecord:
        """Возвращает запись профиля с диагностикой lock-файла и stale-состояния.

        Args:
            profile_id: Идентификатор запрашиваемого профиля.

        Returns:
            Запись профиля `ProfileRecord`.
        """
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> ProfileRecord:
            row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            if row is None:
                raise BrowserSessionProfileError(f"Профиль {profile_id!r} не найден в реестре")
            lease_row = conn.execute(
                "SELECT active, lease_until FROM profile_leases WHERE profile_id=?",
                (profile_id,),
            ).fetchone()
            active_lease = bool(
                lease_row is not None
                and int(lease_row["active"]) == 1
                and float(lease_row["lease_until"]) > now
            )
            return _row_to_profile(row, active_lease=active_lease)

        return await asyncio.to_thread(self._run_tx, _tx)

    async def list_profiles(
        self,
        *,
        include_archived: bool = False,
        include_deleted: bool = False,
    ) -> tuple[ProfileRecord, ...]:
        """Возвращает список профилей из реестра.

        Args:
            include_archived: Включать архивированные профили.
            include_deleted: Включать профили, помеченные как удалённые.

        Returns:
            Кортеж записей `ProfileRecord`, отсортированный по дате создания.
        """
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> tuple[ProfileRecord, ...]:
            allowed = ["active"]
            if include_archived:
                allowed.append("archived")
            if include_deleted:
                allowed.append("deleted")
            placeholders = ",".join("?" for _ in allowed)
            rows = conn.execute(
                f"SELECT * FROM profiles WHERE state IN ({placeholders}) ORDER BY created_at ASC",
                tuple(allowed),
            ).fetchall()
            lease_rows = conn.execute(
                "SELECT profile_id, active, lease_until FROM profile_leases"
            ).fetchall()
            active_map = {
                str(r["profile_id"]): bool(int(r["active"]) == 1 and float(r["lease_until"]) > now)
                for r in lease_rows
            }
            return tuple(
                _row_to_profile(row, active_lease=active_map.get(str(row["id"]), False))
                for row in rows
            )

        return await asyncio.to_thread(self._run_tx, _tx)

    async def archive_profile(self, profile_id: str) -> ProfileRecord:
        """Переводит профиль в состояние archived без удаления каталога на диске.

        Args:
            profile_id: Идентификатор архивируемого профиля.

        Returns:
            Обновлённая запись `ProfileRecord`.
        """
        return await self._set_state(profile_id, "archived")

    async def mark_deleted(self, profile_id: str) -> ProfileRecord:
        """Помечает профиль как deleted без удаления пользовательского каталога.

        Args:
            profile_id: Идентификатор удаляемого профиля.

        Returns:
            Обновлённая запись `ProfileRecord`.
        """
        return await self._set_state(profile_id, "deleted")

    async def _set_state(self, profile_id: str, new_state: str) -> ProfileRecord:
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> ProfileRecord:
            lease = conn.execute(
                "SELECT active, lease_until FROM profile_leases WHERE profile_id=?",
                (profile_id,),
            ).fetchone()
            if (
                lease is not None
                and int(lease["active"]) == 1
                and float(lease["lease_until"]) > now
            ):
                raise ProfileLeaseLostError(
                    f"Нельзя изменить состояние профиля {profile_id!r} во время активной аренды"
                )
            cur = conn.execute(
                "UPDATE profiles SET state=? WHERE id=?",
                (new_state, profile_id),
            )
            if cur.rowcount == 0:
                raise BrowserSessionProfileError(f"Профиль {profile_id!r} не найден в реестре")
            row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            assert row is not None
            return _row_to_profile(row, active_lease=False)

        return await asyncio.to_thread(self._run_tx, _tx)

    async def get_last_usage(
        self, profile_id: str
    ) -> tuple[float | None, ProfileLeaseRecord | None]:
        """Возвращает last_used_at и последнюю запись аренды для профиля.

        Args:
            profile_id: Идентификатор профиля.

        Returns:
            Кортеж `(last_used_at, ProfileLeaseRecord | None)`.
        """

        def _tx(conn: sqlite3.Connection) -> tuple[float | None, ProfileLeaseRecord | None]:
            p_row = conn.execute(
                "SELECT last_used_at FROM profiles WHERE id=?", (profile_id,)
            ).fetchone()
            if p_row is None:
                raise BrowserSessionProfileError(f"Профиль {profile_id!r} не найден в реестре")
            l_row = conn.execute(
                "SELECT * FROM profile_leases WHERE profile_id=?", (profile_id,)
            ).fetchone()
            last_used = float(p_row["last_used_at"]) if p_row["last_used_at"] is not None else None
            return last_used, (_row_to_lease(l_row) if l_row is not None else None)

        return await asyncio.to_thread(self._run_tx, _tx)

    def acquire(
        self,
        profile_id: str,
        *,
        owner: str,
        ttl: float = 60.0,
    ) -> _AcquireOp:
        """Атомарно арендует профиль на указанный TTL с поддержкой async with и await.

        Args:
            profile_id: Идентификатор арендуемого профиля.
            owner: Идентификатор владельца аренды (воркера/сессии).
            ttl: Время жизни аренды в секундах (должно быть > 0).

        Returns:
            Объект ожидания/контекстный менеджер `_AcquireOp`, возвращающий `ProfileLease`.
        """
        if ttl <= 0:
            raise ValueError("ttl должен быть положительным")

        async def _do_acquire() -> ProfileLease:
            now = self._clock()
            new_token = uuid4().hex

            def _tx(conn: sqlite3.Connection) -> tuple[ProfileLeaseRecord, Path]:
                p_row = conn.execute(
                    "SELECT state, profile_dir FROM profiles WHERE id=?",
                    (profile_id,),
                ).fetchone()
                if p_row is None:
                    raise BrowserSessionProfileError(f"Профиль {profile_id!r} не найден")
                if p_row["state"] != "active":
                    raise BrowserSessionProfileError(
                        f"Профиль {profile_id!r} недоступен (state={p_row['state']})"
                    )
                existing = conn.execute(
                    "SELECT * FROM profile_leases WHERE profile_id=?",
                    (profile_id,),
                ).fetchone()
                if existing is not None:
                    if int(existing["active"]) == 1 and float(existing["lease_until"]) > now:
                        raise ProfileLeaseLostError(
                            f"Профиль {profile_id!r} уже арендован владельцем {existing['owner_id']}"
                        )
                    next_fencing = int(existing["fencing_token"]) + 1
                    conn.execute(
                        """
                        UPDATE profile_leases
                        SET owner_id=?, lease_token=?, fencing_token=?, lease_until=?,
                            last_heartbeat=?, acquired_at=?, released_at=NULL, active=1
                        WHERE profile_id=?
                        """,
                        (owner, new_token, next_fencing, now + ttl, now, now, profile_id),
                    )
                else:
                    next_fencing = 1
                    conn.execute(
                        """
                        INSERT INTO profile_leases (
                            profile_id, owner_id, lease_token, fencing_token,
                            lease_until, last_heartbeat, acquired_at, released_at, active
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1)
                        """,
                        (profile_id, owner, new_token, next_fencing, now + ttl, now, now),
                    )
                conn.execute(
                    "UPDATE profiles SET last_used_at=? WHERE id=?",
                    (now, profile_id),
                )
                row = conn.execute(
                    "SELECT * FROM profile_leases WHERE profile_id=?", (profile_id,)
                ).fetchone()
                assert row is not None
                return _row_to_lease(row), Path(str(p_row["profile_dir"]))

            lease_rec, p_dir = await asyncio.to_thread(self._run_tx, _tx)
            return ProfileLease(self, lease_rec, p_dir, ttl=ttl)

        return _AcquireOp(_do_acquire)

    async def heartbeat(
        self,
        profile_id: str,
        *,
        lease_token: str,
        fencing_token: int,
        ttl: float = 60.0,
    ) -> ProfileLeaseRecord:
        """Продлевает аренду при совпадении lease_token и fencing_token.

        Args:
            profile_id: Идентификатор профиля.
            lease_token: Токен текущей аренды.
            fencing_token: Монотонный fencing-токен аренды.
            ttl: Новое время жизни аренды в секундах.

        Returns:
            Обновлённая запись аренды `ProfileLeaseRecord`.
        """
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> ProfileLeaseRecord:
            cur = conn.execute(
                """
                UPDATE profile_leases
                SET last_heartbeat=?, lease_until=?
                WHERE profile_id=? AND lease_token=? AND fencing_token=? AND active=1 AND lease_until>?
                """,
                (now, now + ttl, profile_id, lease_token, fencing_token, now),
            )
            if cur.rowcount != 1:
                raise ProfileLeaseLostError(
                    f"Аренда профиля {profile_id!r} утрачена или перехвачена"
                )
            row = conn.execute(
                "SELECT * FROM profile_leases WHERE profile_id=?", (profile_id,)
            ).fetchone()
            assert row is not None
            return _row_to_lease(row)

        return await asyncio.to_thread(self._run_tx, _tx)

    async def commit_usage(
        self,
        profile_id: str,
        *,
        lease_token: str,
        fencing_token: int,
    ) -> None:
        """Атомарно обновляет last_used_at только при валидном lease_token и fencing_token.

        Args:
            profile_id: Идентификатор профиля.
            lease_token: Токен текущей аренды.
            fencing_token: Монотонный fencing-токен аренды.
        """
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                """
                SELECT 1 FROM profile_leases
                WHERE profile_id=? AND lease_token=? AND fencing_token=? AND active=1 AND lease_until>?
                """,
                (profile_id, lease_token, fencing_token, now),
            ).fetchone()
            if row is None:
                raise ProfileLeaseLostError(
                    f"Невозможно зафиксировать изменения: аренда {profile_id!r} утрачена"
                )
            conn.execute("UPDATE profiles SET last_used_at=? WHERE id=?", (now, profile_id))

        await asyncio.to_thread(self._run_tx, _tx)

    async def release(
        self,
        profile_id: str,
        *,
        lease_token: str,
        fencing_token: int,
    ) -> ProfileLeaseRecord:
        """Освобождает аренду при совпадении lease_token и fencing_token.

        Args:
            profile_id: Идентификатор профиля.
            lease_token: Токен текущей аренды.
            fencing_token: Монотонный fencing-токен аренды.

        Returns:
            Обновлённая запись аренды `ProfileLeaseRecord`.
        """
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> ProfileLeaseRecord:
            cur = conn.execute(
                """
                UPDATE profile_leases
                SET active=0, released_at=?
                WHERE profile_id=? AND lease_token=? AND fencing_token=? AND active=1
                """,
                (now, profile_id, lease_token, fencing_token),
            )
            if cur.rowcount != 1:
                raise ProfileLeaseLostError(
                    f"Невозможно освободить аренду {profile_id!r}: token или fencing_token устарели"
                )
            conn.execute("UPDATE profiles SET last_used_at=? WHERE id=?", (now, profile_id))
            row = conn.execute(
                "SELECT * FROM profile_leases WHERE profile_id=?", (profile_id,)
            ).fetchone()
            assert row is not None
            return _row_to_lease(row)

        return await asyncio.to_thread(self._run_tx, _tx)

    async def reclaim_expired(
        self, *, profile_id: str | None = None
    ) -> tuple[ProfileLeaseRecord, ...]:
        """Инвалидирует просроченные аренды и увеличивает fencing_token.

        Args:
            profile_id: Идентификатор конкретного профиля или None для проверки всех.

        Returns:
            Кортеж записей `ProfileLeaseRecord` для отозванных аренд.
        """
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> tuple[ProfileLeaseRecord, ...]:
            if profile_id is not None:
                rows = conn.execute(
                    "SELECT * FROM profile_leases WHERE profile_id=? AND active=1 AND lease_until<=?",
                    (profile_id, now),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM profile_leases WHERE active=1 AND lease_until<=?",
                    (now,),
                ).fetchall()
            reclaimed: list[ProfileLeaseRecord] = []
            for row in rows:
                pid = str(row["profile_id"])
                next_fencing = int(row["fencing_token"]) + 1
                new_token = uuid4().hex
                conn.execute(
                    """
                    UPDATE profile_leases
                    SET active=0, released_at=?, fencing_token=?, lease_token=?
                    WHERE profile_id=? AND active=1
                    """,
                    (now, next_fencing, new_token, pid),
                )
                updated = conn.execute(
                    "SELECT * FROM profile_leases WHERE profile_id=?", (pid,)
                ).fetchone()
                if updated is not None:
                    reclaimed.append(_row_to_lease(updated))
            return tuple(reclaimed)

        return await asyncio.to_thread(self._run_tx, _tx)


__all__ = [
    "ProfileLease",
    "ProfileRegistry",
    "verify_lease_active_sync",
]
