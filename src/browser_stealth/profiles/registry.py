"""Атомарный SQLite-реестр профилей с fencing-арендой и восстановлением после падения."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar, cast
from uuid import uuid4

from browser_stealth.errors import JSONScalar
from browser_stealth.exceptions import BrowserSessionProfileError, ProfileLeaseLostError
from browser_stealth.fs import ensure_dir
from browser_stealth.profiles._registry_db import (
    SCHEMA_SQL,
    connect_sqlite,
    is_lease_row_active,
    normalize_windows_aware_path,
    row_to_lease,
    row_to_profile,
    run_sqlite_read,
    run_sqlite_tx,
    verify_lease_active_sync,
)
from browser_stealth.profiles._registry_lease import ProfileLease, _AcquireOp
from browser_stealth.profiles._registry_models import (
    PortabilityManifest,
    ProfileLeaseRecord,
    ProfileRecord,
)
from browser_stealth.profiles.hygiene import is_profile_locked

_T = TypeVar("_T")


class ProfileRegistry:
    """SQLite-реестр профилей с транзакциями BEGIN IMMEDIATE и монотонным fencing."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        busy_timeout_ms: int = 5000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """Инициализирует реестр профилей и при необходимости создаёт таблицы SQLite.

        Args:
            db_path: Путь к файлу SQLite реестра.
            busy_timeout_ms: Таймаут ожидания блокировки SQLite в миллисекундах.
            clock: Функция получения текущего времени (по умолчанию ``time.time``).
        """
        self._db_path = Path(db_path).expanduser().resolve()
        self._busy_timeout_ms = busy_timeout_ms
        self._clock = clock or time.time
        ensure_dir(self._db_path.parent)
        conn = connect_sqlite(self._db_path, self._busy_timeout_ms)
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    @property
    def db_path(self) -> Path:
        """Путь к файлу SQLite реестра."""
        return self._db_path

    def _run_tx(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        return run_sqlite_tx(self._db_path, self._busy_timeout_ms, fn)

    def _run_read(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        return run_sqlite_read(self._db_path, self._busy_timeout_ms, fn)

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
            display_name: Отображаемое имя профиля; по умолчанию совпадает с ``profile_id``.
            fingerprint_metadata: Безопасные метаданные фингерпринта.
            portability: Манифест переносимости профиля.

        Returns:
            Созданная запись ``ProfileRecord``.
        """
        resolved_dir, norm_dir = normalize_windows_aware_path(profile_dir)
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
            Запись профиля ``ProfileRecord``.
        """
        now = self._clock()

        def _read(conn: sqlite3.Connection) -> tuple[sqlite3.Row, sqlite3.Row | None]:
            row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            if row is None:
                raise BrowserSessionProfileError(f"Профиль {profile_id!r} не найден в реестре")
            lease_row = conn.execute(
                "SELECT active, lease_until FROM profile_leases WHERE profile_id=?",
                (profile_id,),
            ).fetchone()
            return row, lease_row

        row, lease_row = await asyncio.to_thread(self._run_read, _read)
        return row_to_profile(
            row,
            active_lease=is_lease_row_active(lease_row, now),
            is_locked_fn=is_profile_locked,
        )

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
            Кортеж записей ``ProfileRecord``, отсортированный по дате создания.
        """
        now = self._clock()

        def _read(conn: sqlite3.Connection) -> tuple[list[sqlite3.Row], dict[str, bool]]:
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
            active_map = {str(r["profile_id"]): is_lease_row_active(r, now) for r in lease_rows}
            return list(rows), active_map

        rows, active_map = await asyncio.to_thread(self._run_read, _read)
        return tuple(
            row_to_profile(
                row,
                active_lease=active_map.get(str(row["id"]), False),
                is_locked_fn=is_profile_locked,
            )
            for row in rows
        )

    async def archive_profile(self, profile_id: str) -> ProfileRecord:
        """Переводит профиль в состояние archived без удаления каталога на диске.

        Args:
            profile_id: Идентификатор архивируемого профиля.

        Returns:
            Обновлённая запись ``ProfileRecord``.
        """
        return await self._set_state(profile_id, "archived")

    async def mark_deleted(self, profile_id: str) -> ProfileRecord:
        """Помечает профиль как deleted без удаления пользовательского каталога.

        Args:
            profile_id: Идентификатор удаляемого профиля.

        Returns:
            Обновлённая запись ``ProfileRecord``.
        """
        return await self._set_state(profile_id, "deleted")

    async def _set_state(self, profile_id: str, new_state: str) -> ProfileRecord:
        now = self._clock()

        def _tx(conn: sqlite3.Connection) -> sqlite3.Row:
            lease = conn.execute(
                "SELECT active, lease_until FROM profile_leases WHERE profile_id=?",
                (profile_id,),
            ).fetchone()
            if is_lease_row_active(lease, now):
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
            return cast(sqlite3.Row, row)

        row = await asyncio.to_thread(self._run_tx, _tx)
        return row_to_profile(row, active_lease=False, is_locked_fn=is_profile_locked)

    async def get_last_usage(
        self, profile_id: str
    ) -> tuple[float | None, ProfileLeaseRecord | None]:
        """Возвращает last_used_at и последнюю запись аренды для профиля.

        Args:
            profile_id: Идентификатор профиля.

        Returns:
            Кортеж ``(last_used_at, ProfileLeaseRecord | None)``.
        """

        def _read(conn: sqlite3.Connection) -> tuple[float | None, ProfileLeaseRecord | None]:
            p_row = conn.execute(
                "SELECT last_used_at FROM profiles WHERE id=?", (profile_id,)
            ).fetchone()
            if p_row is None:
                raise BrowserSessionProfileError(f"Профиль {profile_id!r} не найден в реестре")
            l_row = conn.execute(
                "SELECT * FROM profile_leases WHERE profile_id=?", (profile_id,)
            ).fetchone()
            last_used = float(p_row["last_used_at"]) if p_row["last_used_at"] is not None else None
            return last_used, (row_to_lease(l_row) if l_row is not None else None)

        return await asyncio.to_thread(self._run_read, _read)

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
            Объект ожидания/контекстный менеджер ``_AcquireOp``, возвращающий ``ProfileLease``.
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
                    if is_lease_row_active(existing, now):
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
                return row_to_lease(row), Path(str(p_row["profile_dir"]))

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
            Обновлённая запись аренды ``ProfileLeaseRecord``.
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
            return row_to_lease(row)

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
            Обновлённая запись аренды ``ProfileLeaseRecord``.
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
            return row_to_lease(row)

        return await asyncio.to_thread(self._run_tx, _tx)

    async def reclaim_expired(
        self, *, profile_id: str | None = None
    ) -> tuple[ProfileLeaseRecord, ...]:
        """Инвалидирует просроченные аренды и увеличивает fencing_token.

        Args:
            profile_id: Идентификатор конкретного профиля или None для проверки всех.

        Returns:
            Кортеж записей ``ProfileLeaseRecord`` для отозванных аренд.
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
                    reclaimed.append(row_to_lease(updated))
            return tuple(reclaimed)

        return await asyncio.to_thread(self._run_tx, _tx)


__all__ = [
    "ProfileLease",
    "ProfileRegistry",
    "verify_lease_active_sync",
]
