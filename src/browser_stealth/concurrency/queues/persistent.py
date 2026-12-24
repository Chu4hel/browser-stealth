"""Durable-очередь на SQLite с атомарным claim и lease."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ..base import BaseTaskQueue, JobQueue, QueueFullError
from ..metrics import QueueMetricsCollector
from ..models import (
    ClaimedJob,
    DeadLetter,
    Job,
    Lease,
    decode_job,
    encode_job,
    safe_error,
)
from ._legacy import LegacyQueueAdapter, _validate_options


@dataclass(slots=True)
class _SQLiteRecord:
    job: Job[Any]
    attempts: int
    status: str
    retry_at: float
    last_error: str | None
    lease_token: str | None
    lease_expires_at: float | None
    finished_at: float | None


class PersistentTaskQueue(LegacyQueueAdapter[Any], JobQueue[Any], BaseTaskQueue):
    """Durable-очередь на SQLite с атомарным claim и lease."""

    def __init__(
        self,
        db_path: str | Path = "scraping_queue.db",
        name: str = "persistent",
        enable_metrics: bool = True,
        *,
        lease_ttl: float = 30.0,
        dedup_ttl: float = 3600.0,
        max_pending: int | None = 1000,
        finished_retention_seconds: float | None = None,
    ) -> None:
        _validate_options(lease_ttl, dedup_ttl, max_pending)
        super().__init__()
        self.db_path = str(db_path)
        self._lock = asyncio.Lock()
        self._db_lock = threading.Lock()
        self._conn: sqlite3.Connection | None = sqlite3.connect(
            self.db_path, check_same_thread=False, timeout=30.0, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._lease_ttl = lease_ttl
        self._dedup_ttl = dedup_ttl
        self._max_pending = max_pending
        self._finished_retention = (
            finished_retention_seconds if finished_retention_seconds is not None else dedup_ttl
        )
        if self._finished_retention < 0:
            raise ValueError("finished_retention_seconds не может быть отрицательным")
        self.metrics = QueueMetricsCollector(
            queue_name=name, queue_type="sqlite", enabled=enable_metrics
        )
        self._init_db()

    def _init_db(self) -> None:
        assert self._conn is not None
        with self._db_lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._create_schema()
                self._migrate_legacy()
                self._conn.execute("PRAGMA user_version=2")
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def _create_schema(self) -> None:
        assert self._conn is not None
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                priority INTEGER NOT NULL,
                dedup_key TEXT NOT NULL,
                created_at REAL NOT NULL,
                attempts INTEGER NOT NULL,
                max_attempts INTEGER NOT NULL,
                last_error TEXT,
                retry_at REAL NOT NULL,
                status TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at REAL,
                finished_at REAL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dedup (
                dedup_key TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                expires_at REAL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(priority DESC, retry_at, created_at, job_id) "
            "WHERE status = 'pending'"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS jobs_processing ON jobs(lease_expires_at) "
            "WHERE status = 'processing'"
        )

    @property
    def lease_ttl(self) -> float:
        """Срок lease в секундах."""
        return self._lease_ttl

    def _migrate_legacy(self) -> None:
        assert self._conn is not None
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version >= 2:
            return
        old_tasks = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone()
        if old_tasks is None:
            return
        now = time.time()
        rows = self._conn.execute("SELECT * FROM tasks").fetchall()
        for row in rows:
            status = row["status"]
            if status == "failed":
                status = "dead"
            elif status == "processing":
                status = "pending"
            payload = {
                "kind": "scraping_task",
                "url": row["url"],
                "payload": json.loads(row["payload_json"]),
                "attempts": row["attempts"],
                "last_error": row["last_error"],
            }
            job = Job(
                payload=payload,
                priority=row["priority"],
                max_attempts=row["max_attempts"],
                job_id=row["task_id"],
                dedup_key=row["dedup_key"],
                created_at=row["created_at"],
            )
            self._conn.execute(
                """
                INSERT OR IGNORE INTO jobs (
                    job_id, payload_json, priority, dedup_key, created_at, attempts,
                    max_attempts, last_error, retry_at, status, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["task_id"],
                    encode_job(job),
                    row["priority"],
                    row["dedup_key"],
                    row["created_at"],
                    row["attempts"],
                    row["max_attempts"],
                    row["last_error"],
                    now,
                    status,
                    now if status in {"completed", "dead"} else None,
                ),
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO dedup (dedup_key, job_id, expires_at) VALUES (?, ?, ?)",
                (
                    row["dedup_key"],
                    row["task_id"],
                    now + self._dedup_ttl if status in {"completed", "dead"} else None,
                ),
            )
        old_seen = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seen'"
        ).fetchone()
        if old_seen is not None:
            for row in self._conn.execute("SELECT dedup_key FROM seen"):
                self._conn.execute(
                    "INSERT OR IGNORE INTO dedup (dedup_key, job_id, expires_at) VALUES (?, ?, ?)",
                    (row["dedup_key"], "", now + self._dedup_ttl),
                )

    def _recover(self, now: float) -> None:
        assert self._conn is not None
        self._conn.execute(
            """
            UPDATE jobs SET
                attempts = attempts + 1,
                last_error = ?,
                lease_token = NULL,
                lease_expires_at = NULL,
                status = CASE WHEN attempts + 1 >= max_attempts THEN 'dead' ELSE 'pending' END,
                finished_at = CASE WHEN attempts + 1 >= max_attempts THEN ? ELSE NULL END
            WHERE status = 'processing' AND lease_expires_at <= ?
            """,
            (safe_error("lease истёк"), now, now),
        )
        self._conn.execute(
            """
            UPDATE dedup SET expires_at=?
            WHERE expires_at IS NULL AND dedup_key IN (
                SELECT dedup_key FROM jobs WHERE status='dead'
            )
            """,
            (now + self._dedup_ttl,),
        )
        # Удаляем старые завершённые и мёртвые задания, чтобы таблица jobs не росла
        # неограниченно; свежие dead-letter записи сохраняются на срок хранения.
        self._conn.execute(
            """
            DELETE FROM jobs
            WHERE status IN ('completed', 'dead')
              AND finished_at IS NOT NULL
              AND finished_at <= ?
            """,
            (now - self._finished_retention,),
        )

    def _select_claim(self, now: float) -> _SQLiteRecord | None:
        assert self._conn is not None
        self._recover(now)
        row = self._conn.execute(
            """
            SELECT * FROM jobs
            WHERE status = 'pending' AND retry_at <= ?
            ORDER BY priority DESC, retry_at, created_at, job_id
            LIMIT 1
            """,
            (now,),
        ).fetchone()
        if row is None:
            return None
        token = str(uuid.uuid4())
        expires_at = now + self._lease_ttl
        self._conn.execute(
            "UPDATE jobs SET status='processing', lease_token=?, lease_expires_at=? WHERE job_id=?",
            (token, expires_at, row["job_id"]),
        )
        return self._record(row, token, expires_at)

    @staticmethod
    def _record(
        row: sqlite3.Row, token: str | None = None, expires: float | None = None
    ) -> _SQLiteRecord:
        return _SQLiteRecord(
            job=decode_job(row["payload_json"]),
            attempts=int(row["attempts"]),
            status=row["status"],
            retry_at=float(row["retry_at"]),
            last_error=row["last_error"],
            lease_token=token if token is not None else row["lease_token"],
            lease_expires_at=expires if expires is not None else row["lease_expires_at"],
            finished_at=row["finished_at"],
        )

    @staticmethod
    def _claim(record: _SQLiteRecord) -> ClaimedJob[Any]:
        assert record.lease_token is not None
        assert record.lease_expires_at is not None
        return ClaimedJob(
            job=record.job,
            attempt=record.attempts + 1,
            lease=Lease(record.lease_token, record.lease_expires_at),
            last_error=record.last_error,
        )

    async def enqueue(self, job: Job[Any]) -> bool:
        """Добавляет задание в SQLite-очередь.

        Args:
            job: Задание для постановки в очередь.

        Returns:
            True, если задание добавлено; False при дедупликации.

        Raises:
            QueueFullError: Если достигнут лимит активных заданий `_max_pending`.
            ValueError: Если задание с таким `job_id` уже существует.
        """
        raw = encode_job(job)
        async with self._lock:
            return await asyncio.to_thread(self._enqueue_sync, job, raw)

    def _enqueue_sync(self, job: Job[Any], raw: str) -> bool:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                self._conn.execute(
                    "DELETE FROM dedup WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (now,),
                )
                self._recover(now)
                duplicate = self._conn.execute(
                    "SELECT 1 FROM dedup WHERE dedup_key=?", (job.dedup_key,)
                ).fetchone()
                if duplicate is not None:
                    self._conn.rollback()
                    return False
                if (
                    self._conn.execute(
                        "SELECT 1 FROM jobs WHERE job_id=?", (job.job_id,)
                    ).fetchone()
                    is not None
                ):
                    raise ValueError("job_id уже существует")
                if self._max_pending is not None:
                    count = int(
                        self._conn.execute(
                            "SELECT COUNT(*) FROM jobs WHERE status NOT IN ('completed', 'dead')"
                        ).fetchone()[0]
                    )
                    if count >= self._max_pending:
                        raise QueueFullError("Очередь заполнена")
                added = self._conn.execute(
                    "INSERT OR IGNORE INTO dedup (dedup_key, job_id, expires_at) VALUES (?, ?, NULL)",
                    (job.dedup_key, job.job_id),
                ).rowcount
                if not added:
                    self._conn.rollback()
                    return False
                self._conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, payload_json, priority, dedup_key, created_at, attempts,
                        max_attempts, last_error, retry_at, status
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, 'pending')
                    """,
                    (
                        job.job_id,
                        raw,
                        job.priority,
                        job.dedup_key,
                        job.created_at,
                        job.max_attempts,
                        now,
                    ),
                )
                self._conn.commit()
                return True
            except BaseException:
                self._conn.rollback()
                raise

    async def _enqueue_legacy(self, job: Job[dict[str, Any]]) -> bool:
        return await self.enqueue(job)

    async def claim(self) -> ClaimedJob[Any] | None:
        """Атомарно захватывает готовое задание из SQLite-очереди.

        Returns:
            Захваченное задание с lease и fencing-токеном или None, если готовых нет.
        """
        async with self._lock:
            record = await asyncio.to_thread(self._claim_sync)
            return self._claim(record) if record is not None else None

    def _claim_sync(self) -> _SQLiteRecord | None:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                record = self._select_claim(time.time())
                self._conn.commit()
                return record
            except BaseException:
                self._conn.rollback()
                raise

    async def _claim_legacy(self) -> ClaimedJob[Any] | None:
        return await self.claim()

    def _cas_sync(self, claim: ClaimedJob[Any], now: float) -> sqlite3.Row | None:
        assert self._conn is not None
        row = self._conn.execute(
            """
            SELECT * FROM jobs
            WHERE job_id=? AND status='processing' AND lease_token=? AND lease_expires_at>?
            """,
            (claim.job.job_id, claim.lease.token, now),
        ).fetchone()
        return cast(sqlite3.Row | None, row)

    async def heartbeat(self, claim: ClaimedJob[Any]) -> bool:
        """Продлевает lease активного захвата в SQLite.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если lease продлён; False при несовпадении токена или истечении lease.
        """
        async with self._lock:
            return await asyncio.to_thread(self._heartbeat_sync, claim)

    def _heartbeat_sync(self, claim: ClaimedJob[Any]) -> bool:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                if self._cas_sync(claim, now) is None:
                    self._conn.rollback()
                    return False
                expires = now + self._lease_ttl
                self._conn.execute(
                    "UPDATE jobs SET lease_expires_at=? WHERE job_id=?",
                    (expires, claim.job.job_id),
                )
                self._conn.commit()
                return True
            except BaseException:
                self._conn.rollback()
                raise

    async def ack(self, claim: ClaimedJob[Any]) -> bool:
        """Подтверждает успешное выполнение задания в SQLite.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если задание завершено; False при устаревшем fencing-токене.
        """
        async with self._lock:
            return await asyncio.to_thread(self._ack_sync, claim)

    def _ack_sync(self, claim: ClaimedJob[Any]) -> bool:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                row = self._cas_sync(claim, now)
                if row is None:
                    self._conn.rollback()
                    return False
                self._conn.execute(
                    "UPDATE jobs SET status='completed', finished_at=?, lease_token=NULL, "
                    "lease_expires_at=NULL WHERE job_id=?",
                    (now, claim.job.job_id),
                )
                self._conn.execute(
                    "UPDATE dedup SET expires_at=? WHERE dedup_key=? AND job_id=?",
                    (now + self._dedup_ttl, row["dedup_key"], row["job_id"]),
                )
                self._conn.commit()
                return True
            except BaseException:
                self._conn.rollback()
                raise

    async def _ack_legacy(self, claim: ClaimedJob[Any]) -> bool:
        return await self.ack(claim)

    async def nack(
        self,
        claim: ClaimedJob[Any],
        error: str,
        retry_at: float | None = None,
        *,
        retryable: bool = True,
    ) -> bool:
        """Регистрирует ошибку выполнения и планирует retry или dead-letter в SQLite.

        Args:
            claim: Активный захват задания.
            error: Текст сообщения об ошибке.
            retry_at: Unix-время следующей попытки; None — немедленно.
            retryable: Разрешён ли повтор при наличии оставшихся попыток.

        Returns:
            True, если состояние задания обновлено; False при несовпадении токена.
        """
        message = safe_error(error)
        async with self._lock:
            return await asyncio.to_thread(self._nack_sync, claim, message, retry_at, retryable)

    def _nack_sync(
        self,
        claim: ClaimedJob[Any],
        error: str,
        retry_at: float | None,
        retryable: bool = True,
    ) -> bool:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                row = self._cas_sync(claim, now)
                if row is None:
                    self._conn.rollback()
                    return False
                attempts = int(row["attempts"]) + 1
                dead = (not retryable) or (attempts >= int(row["max_attempts"]))
                self._conn.execute(
                    """
                    UPDATE jobs SET attempts=?, last_error=?, retry_at=?, status=?, finished_at=?,
                        lease_token=NULL, lease_expires_at=NULL
                    WHERE job_id=?
                    """,
                    (
                        attempts,
                        error,
                        now if retry_at is None else retry_at,
                        "dead" if dead else "pending",
                        now if dead else None,
                        claim.job.job_id,
                    ),
                )
                if dead:
                    self._conn.execute(
                        "UPDATE dedup SET expires_at=? WHERE dedup_key=? AND job_id=?",
                        (now + self._dedup_ttl, row["dedup_key"], row["job_id"]),
                    )
                self._conn.commit()
                return True
            except BaseException:
                self._conn.rollback()
                raise

    async def _nack_legacy(self, claim: ClaimedJob[Any], error: str) -> bool:
        return await self.nack(claim, error)

    async def release(self, claim: ClaimedJob[Any], retry_at: float | None = None) -> bool:
        """Освобождает lease в SQLite без расходования попытки.

        Args:
            claim: Активный захват задания.
            retry_at: Unix-время возврата в готовность; None — немедленно.

        Returns:
            True, если lease освобождён; False при несовпадении токена.
        """
        async with self._lock:
            return await asyncio.to_thread(self._release_sync, claim, retry_at)

    def _release_sync(self, claim: ClaimedJob[Any], retry_at: float | None) -> bool:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                if self._cas_sync(claim, now) is None:
                    self._conn.rollback()
                    return False
                self._conn.execute(
                    "UPDATE jobs SET status='pending', retry_at=?, lease_token=NULL, "
                    "lease_expires_at=NULL WHERE job_id=?",
                    (now if retry_at is None else retry_at, claim.job.job_id),
                )
                self._conn.commit()
                return True
            except BaseException:
                self._conn.rollback()
                raise

    async def size(self) -> int:
        """Возвращает число незавершённых заданий в SQLite.

        Returns:
            Количество заданий в статусах `pending` или `processing`.
        """
        async with self._lock:
            size = await asyncio.to_thread(self._size_sync)
            self.metrics.set_pending_size(size)
            return size

    def _size_sync(self) -> int:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._recover(time.time())
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status IN ('pending', 'processing')"
                ).fetchone()
                self._conn.commit()
                return int(row[0])
            except BaseException:
                self._conn.rollback()
                raise

    async def dead_letters(self, limit: int = 100) -> list[DeadLetter[Any]]:
        """Возвращает терминально не выполненные задания из SQLite.

        Args:
            limit: Максимальное число возвращаемых записей.

        Returns:
            Список записей dead-letter, отсортированный по времени ошибки.
        """
        if limit <= 0:
            return []
        async with self._lock:
            return await asyncio.to_thread(self._dead_letters_sync, limit)

    def _dead_letters_sync(self, limit: int) -> list[DeadLetter[Any]]:
        with self._db_lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE status='dead' ORDER BY finished_at, job_id LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                DeadLetter(
                    job=decode_job(row["payload_json"]),
                    attempts=int(row["attempts"]),
                    last_error=row["last_error"],
                    failed_at=float(row["finished_at"] or 0.0),
                )
                for row in rows
            ]

    async def clear(self) -> None:
        """Полностью очищает таблицы заданий, дедупликации и legacy-захваты."""
        async with self._lock:
            await asyncio.to_thread(self._clear_sync)
            self._legacy_claims.clear()

    def _clear_sync(self) -> None:
        with self._db_lock:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute("DELETE FROM jobs")
                self._conn.execute("DELETE FROM dedup")
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    async def close(self) -> None:
        """Закрывает соединение с базой данных SQLite."""
        async with self._lock:
            await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        with self._db_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
