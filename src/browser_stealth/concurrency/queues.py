"""Реализации очередей: InMemoryTaskQueue, PersistentTaskQueue, RedisTaskQueue."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, TypeVar, cast

from chutils.cache import InMemoryCacheBackend

from browser_stealth.exceptions import OptionalDependencyError

from .base import BaseTaskQueue, JobQueue, QueueFullError
from .metrics import QueueMetricsCollector
from .models import (
    ClaimedJob,
    DeadLetter,
    Job,
    Lease,
    ScrapingTask,
    decode_job,
    encode_job,
    safe_error,
)

T = TypeVar("T")


def _validate_options(lease_ttl: float, dedup_ttl: float, max_pending: int | None) -> None:
    if not math.isfinite(lease_ttl) or lease_ttl <= 0:
        raise ValueError("lease_ttl должен быть конечным и положительным")
    if not math.isfinite(dedup_ttl) or dedup_ttl <= 0:
        raise ValueError("dedup_ttl должен быть конечным и положительным")
    if max_pending is not None and max_pending < 1:
        raise ValueError("max_pending должен быть положительным")


def _job_to_task(job: Job[Any]) -> ScrapingTask:
    payload = cast(Mapping[str, Any], job.payload)
    return ScrapingTask(
        url=str(payload["url"]),
        priority=job.priority,
        payload=cast(dict[str, Any], payload.get("payload", {})),
        attempts=cast(int, payload.get("attempts", 0)),
        max_attempts=job.max_attempts,
        task_id=job.job_id,
        dedup_key=job.dedup_key,
        created_at=job.created_at,
        last_error=cast(str | None, payload.get("last_error")),
    )


def _task_to_job(task: ScrapingTask) -> Job[dict[str, Any]]:
    return Job(
        payload={
            "kind": "scraping_task",
            "url": task.url,
            "payload": task.payload,
            "attempts": task.attempts,
            "last_error": task.last_error,
        },
        priority=task.priority,
        max_attempts=task.max_attempts,
        job_id=task.task_id,
        dedup_key=task.dedup_key,
        created_at=task.created_at,
    )


class LegacyQueueAdapter(Generic[T]):
    """Совместимость ScrapingTask API с claim-based очередью."""

    def __init__(self) -> None:
        self._legacy_claims: dict[str, ClaimedJob[Any]] = {}

    def _remember(self, claim: ClaimedJob[Any]) -> ScrapingTask:
        now = time.time()
        expired = [
            token
            for token, remembered in self._legacy_claims.items()
            if remembered.lease.expires_at <= now
        ]
        for token in expired:
            self._legacy_claims.pop(token, None)
        task = _job_to_task(claim.job)
        task.attempts = claim.attempt - 1
        task.last_error = claim.last_error
        task._queue_token = claim.lease.token
        self._legacy_claims[claim.lease.token] = claim
        return task

    def _take(self, task: ScrapingTask) -> ClaimedJob[Any] | None:
        token = getattr(task, "_queue_token", None)
        if not isinstance(token, str):
            return None
        return self._legacy_claims.pop(token, None)

    async def _enqueue_legacy(self, job: Job[dict[str, Any]]) -> bool:
        raise NotImplementedError

    async def push(self, task: ScrapingTask) -> bool:
        return await self._enqueue_legacy(_task_to_job(task))

    async def pop(self) -> ScrapingTask | None:
        claim = await self._claim_legacy()
        return self._remember(claim) if claim is not None else None

    async def complete(self, task: ScrapingTask) -> None:
        claim = self._take(task)
        if claim is not None:
            await self._ack_legacy(claim)

    async def fail(self, task: ScrapingTask, error: str) -> None:
        claim = self._take(task)
        if claim is not None and await self._nack_legacy(claim, error):
            task.attempts = claim.attempt
            task.last_error = safe_error(error)

    async def _claim_legacy(self) -> ClaimedJob[Any] | None:
        raise NotImplementedError

    async def _ack_legacy(self, claim: ClaimedJob[Any]) -> bool:
        raise NotImplementedError

    async def _nack_legacy(self, claim: ClaimedJob[Any], error: str) -> bool:
        raise NotImplementedError


@dataclass(slots=True)
class _MemoryRecord:
    job: Job[Any]
    attempts: int
    status: str
    retry_at: float
    last_error: str | None
    lease_token: str | None = None
    lease_expires_at: float | None = None
    finished_at: float | None = None


class InMemoryTaskQueue(LegacyQueueAdapter[Any], JobQueue[Any], BaseTaskQueue):
    """Приоритетная очередь с lease и TTL-дедупликацией."""

    def __init__(
        self,
        name: str = "default",
        enable_metrics: bool = True,
        *,
        lease_ttl: float = 30.0,
        dedup_ttl: float = 3600.0,
        max_pending: int | None = 1000,
    ) -> None:
        _validate_options(lease_ttl, dedup_ttl, max_pending)
        super().__init__()
        self._lock = asyncio.Lock()
        self._records: dict[str, _MemoryRecord] = {}
        self._seen = InMemoryCacheBackend[str]()
        self._lease_ttl = lease_ttl
        self._dedup_ttl = dedup_ttl
        self._max_pending = max_pending
        self.metrics = QueueMetricsCollector(
            queue_name=name, queue_type="in_memory", enabled=enable_metrics
        )

    @staticmethod
    def _ready(record: _MemoryRecord, now: float) -> bool:
        return record.status == "pending" and record.retry_at <= now

    def _recover(self, now: float) -> None:
        for record in self._records.values():
            if record.status != "processing":
                continue
            if record.lease_expires_at is None or record.lease_expires_at > now:
                continue
            record.attempts += 1
            record.last_error = safe_error("lease истёк")
            record.lease_token = None
            record.lease_expires_at = None
            if record.attempts >= record.job.max_attempts:
                record.status = "dead"
                record.finished_at = now
                self._seen.set(record.job.dedup_key, record.job.job_id, ttl=self._dedup_ttl)
            else:
                record.status = "pending"

    def _next(self, now: float) -> _MemoryRecord | None:
        records = [record for record in self._records.values() if self._ready(record, now)]
        if not records:
            return None
        return min(
            records,
            key=lambda record: (
                -record.job.priority,
                record.retry_at,
                record.job.created_at,
                record.job.job_id,
            ),
        )

    def _owned(self, claim: ClaimedJob[Any], now: float) -> _MemoryRecord | None:
        record = self._records.get(claim.job.job_id)
        if (
            record is None
            or record.status != "processing"
            or record.lease_token != claim.lease.token
            or record.lease_expires_at is None
            or record.lease_expires_at <= now
        ):
            return None
        return record

    @property
    def lease_ttl(self) -> float:
        """Срок lease в секундах."""
        return self._lease_ttl

    def _prune(self, now: float) -> None:
        completed = [
            job_id
            for job_id, record in self._records.items()
            if record.status == "completed"
            and record.finished_at is not None
            and record.finished_at + self._dedup_ttl <= now
        ]
        for job_id in completed:
            self._records.pop(job_id, None)

    def _refresh_metrics(self) -> None:
        size = sum(record.status in {"pending", "processing"} for record in self._records.values())
        self.metrics.set_pending_size(size)

    def _dedup_exists(self, key: str, now: float) -> bool:
        if self._seen.exists(key):
            return True
        active = [
            record
            for record in self._records.values()
            if record.job.dedup_key == key and record.status not in {"completed", "dead"}
        ]
        if active:
            return True
        return any(
            record.job.dedup_key == key
            and record.status in {"completed", "dead"}
            and record.finished_at is not None
            and record.finished_at + self._dedup_ttl > now
            for record in self._records.values()
        )

    async def enqueue(self, job: Job[Any]) -> bool:
        raw = encode_job(job)
        decoded = decode_job(raw)
        async with self._lock:
            now = time.time()
            self._recover(now)
            self._prune(now)
            if self._dedup_exists(job.dedup_key, now):
                return False
            if self._max_pending is not None:
                active = sum(
                    record.status in {"pending", "processing"} for record in self._records.values()
                )
                if active >= self._max_pending and job.job_id not in self._records:
                    raise QueueFullError("Очередь заполнена")
            if job.job_id in self._records:
                raise ValueError("job_id уже существует")
            self._records[job.job_id] = _MemoryRecord(
                job=decoded,
                attempts=0,
                status="pending",
                retry_at=now,
                last_error=None,
            )
            self._refresh_metrics()
            return True

    async def _enqueue_legacy(self, job: Job[dict[str, Any]]) -> bool:
        return await self.enqueue(job)

    async def claim(self) -> ClaimedJob[Any] | None:
        async with self._lock:
            now = time.time()
            self._recover(now)
            self._prune(now)
            record = self._next(now)
            if record is None:
                return None
            token = str(uuid.uuid4())
            record.status = "processing"
            record.lease_token = token
            record.lease_expires_at = now + self._lease_ttl
            self._refresh_metrics()
            return ClaimedJob(
                job=decode_job(encode_job(record.job)),
                attempt=record.attempts + 1,
                lease=Lease(token, record.lease_expires_at),
                last_error=record.last_error,
            )

    async def _claim_legacy(self) -> ClaimedJob[Any] | None:
        return await self.claim()

    async def heartbeat(self, claim: ClaimedJob[Any]) -> bool:
        async with self._lock:
            record = self._owned(claim, time.time())
            if record is None:
                return False
            record.lease_expires_at = time.time() + self._lease_ttl
            return True

    async def ack(self, claim: ClaimedJob[Any]) -> bool:
        async with self._lock:
            record = self._owned(claim, time.time())
            if record is None:
                return False
            record.status = "completed"
            record.finished_at = time.time()
            record.lease_token = None
            record.lease_expires_at = None
            self._seen.set(record.job.dedup_key, record.job.job_id, ttl=self._dedup_ttl)
            self._refresh_metrics()
            return True

    async def _ack_legacy(self, claim: ClaimedJob[Any]) -> bool:
        return await self.ack(claim)

    async def nack(self, claim: ClaimedJob[Any], error: str, retry_at: float | None = None) -> bool:
        message = safe_error(error)
        async with self._lock:
            record = self._owned(claim, time.time())
            if record is None:
                return False
            record.attempts += 1
            record.last_error = message
            record.lease_token = None
            record.lease_expires_at = None
            if record.attempts >= record.job.max_attempts:
                record.status = "dead"
                record.finished_at = time.time()
                self._seen.set(record.job.dedup_key, record.job.job_id, ttl=self._dedup_ttl)
            else:
                record.status = "pending"
                record.retry_at = time.time() if retry_at is None else retry_at
            self._refresh_metrics()
            return True

    async def _nack_legacy(self, claim: ClaimedJob[Any], error: str) -> bool:
        return await self.nack(claim, error)

    async def release(self, claim: ClaimedJob[Any], retry_at: float | None = None) -> bool:
        async with self._lock:
            record = self._owned(claim, time.time())
            if record is None:
                return False
            record.status = "pending"
            record.retry_at = time.time() if retry_at is None else retry_at
            record.lease_token = None
            record.lease_expires_at = None
            self._refresh_metrics()
            return True

    async def size(self) -> int:
        async with self._lock:
            now = time.time()
            self._recover(now)
            self._prune(now)
            self._refresh_metrics()
            return sum(
                record.status in {"pending", "processing"} for record in self._records.values()
            )

    async def dead_letters(self, limit: int = 100) -> list[DeadLetter[Any]]:
        if limit <= 0:
            return []
        async with self._lock:
            records = sorted(
                (record for record in self._records.values() if record.status == "dead"),
                key=lambda record: record.finished_at or 0.0,
            )[:limit]
            return [
                DeadLetter(
                    job=decode_job(encode_job(record.job)),
                    attempts=record.attempts,
                    last_error=record.last_error,
                    failed_at=record.finished_at or 0.0,
                )
                for record in records
            ]

    async def clear(self) -> None:
        async with self._lock:
            self._records.clear()
            self._legacy_claims.clear()
            self._seen.clear()
            self._refresh_metrics()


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

    async def nack(self, claim: ClaimedJob[Any], error: str, retry_at: float | None = None) -> bool:
        message = safe_error(error)
        async with self._lock:
            return await asyncio.to_thread(self._nack_sync, claim, message, retry_at)

    def _nack_sync(self, claim: ClaimedJob[Any], error: str, retry_at: float | None) -> bool:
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
                dead = attempts >= int(row["max_attempts"])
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
        async with self._lock:
            await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        with self._db_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


_REDIS_ENQUEUE = """
local now = redis.call('TIME')
local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
local expires = redis.call('ZSCORE', KEYS[8], ARGV[3])
if expires and tonumber(expires) <= now_s then
    redis.call('HDEL', KEYS[7], ARGV[3])
    redis.call('ZREM', KEYS[8], ARGV[3])
end
if redis.call('HEXISTS', KEYS[7], ARGV[3]) == 1 then return 0 end
if redis.call('EXISTS', KEYS[4] .. ARGV[2]) == 1 then
    return redis.error_reply('DUPLICATE_JOB')
end
for _, id in ipairs(redis.call('ZRANGE', KEYS[6], 0, -1)) do
    local status = redis.call('HGET', KEYS[4] .. id, 'status')
    if not status or (status ~= 'pending' and status ~= 'processing') then
        redis.call('ZREM', KEYS[6], id)
    end
end
local limit = tonumber(ARGV[4])
if limit >= 0 and redis.call('ZCARD', KEYS[6]) >= limit then
    return redis.error_reply('QUEUE_FULL')
end
local decoded = cjson.decode(ARGV[1])
local member = string.format('%.6f', now_s) .. ':' .. string.format('%.6f', decoded['created_at']) .. ':' .. ARGV[2]
redis.call('HSET', KEYS[4] .. ARGV[2],
    'job', ARGV[1], 'attempts', 0, 'status', 'pending', 'retry_at', now_s,
    'last_error', '', 'token', '', 'lease_expires_at', 0, 'finished_at', 0)
redis.call('HSET', KEYS[7], ARGV[3], ARGV[2])
redis.call('ZADD', KEYS[6], now_s, ARGV[2])
redis.call('ZADD', KEYS[1], -tonumber(decoded['priority']), member)
return 1
"""

_REDIS_RECOVERY = """
local function recover(keys, error_message, dedup_ttl)
    local now = redis.call('TIME')
    local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
    local expired = redis.call('ZRANGEBYSCORE', keys[3], '-inf', now_s)
    for _, id in ipairs(expired) do
        local key = keys[4] .. id
        if redis.call('HGET', key, 'status') == 'processing' then
            local attempts = redis.call('HINCRBY', key, 'attempts', 1)
            local decoded = cjson.decode(redis.call('HGET', key, 'job'))
            redis.call('HSET', key, 'last_error', error_message, 'token', '', 'lease_expires_at', 0)
            if attempts >= tonumber(decoded['max_attempts']) then
                redis.call('HSET', key, 'status', 'dead', 'finished_at', now_s)
                redis.call('ZREM', keys[3], id)
                redis.call('ZREM', keys[6], id)
                redis.call('ZADD', keys[5], now_s, id)
                redis.call('HSET', keys[7], decoded['dedup_key'], id)
                redis.call('ZADD', keys[8], now_s + tonumber(dedup_ttl), decoded['dedup_key'])
            else
                redis.call('HSET', key, 'status', 'pending', 'retry_at', now_s)
                redis.call('ZREM', keys[3], id)
                redis.call('ZADD', keys[2], now_s, id)
            end
        else
            redis.call('ZREM', keys[3], id)
        end
    end
    for _, id in ipairs(redis.call('ZRANGE', keys[6], 0, -1)) do
        local status = redis.call('HGET', keys[4] .. id, 'status')
        if not status or (status ~= 'pending' and status ~= 'processing') then
            redis.call('ZREM', keys[6], id)
        end
    end
    return now_s
end
"""

_REDIS_CLAIM = (
    _REDIS_RECOVERY
    + """
local now_s = recover(KEYS, ARGV[1], ARGV[2])
for _, id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', now_s)) do
    local key = KEYS[4] .. id
    if redis.call('HGET', key, 'status') == 'pending' then
        local decoded = cjson.decode(redis.call('HGET', key, 'job'))
        local retry_at = tonumber(redis.call('HGET', key, 'retry_at'))
        local member = string.format('%.6f', retry_at) .. ':' .. string.format('%.6f', decoded['created_at']) .. ':' .. id
        redis.call('ZREM', KEYS[2], id)
        redis.call('ZADD', KEYS[1], -tonumber(decoded['priority']), member)
    else
        redis.call('ZREM', KEYS[2], id)
    end
end
while true do
    local item = redis.call('ZPOPMIN', KEYS[1])
    if #item == 0 then return nil end
    local id = string.match(item[1], '^[^:]+:[^:]+:(.*)$')
    local key = KEYS[4] .. id
    local status = redis.call('HGET', key, 'status')
    local retry_at = tonumber(redis.call('HGET', key, 'retry_at'))
    if status == 'pending' and retry_at and retry_at <= now_s then
        local token = ARGV[3]
        local expires = now_s + tonumber(ARGV[4])
        redis.call('HSET', key, 'status', 'processing', 'token', token, 'lease_expires_at', expires)
        redis.call('ZADD', KEYS[3], expires, id)
        return {
            redis.call('HGET', key, 'job'), id, token, expires,
            redis.call('HGET', key, 'last_error'),
            tonumber(redis.call('HGET', key, 'attempts')) + 1
        }
    elseif status == 'pending' then
        redis.call('ZADD', KEYS[2], retry_at or now_s, id)
    else
        redis.call('ZREM', KEYS[6], id)
    end
end
"""
)

_REDIS_FINISH = """
local key = KEYS[4] .. ARGV[1]
local now = redis.call('TIME')
local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
if redis.call('HGET', key, 'status') ~= 'processing'
    or redis.call('HGET', key, 'token') ~= ARGV[2]
    or tonumber(redis.call('HGET', key, 'lease_expires_at')) <= now_s then
    return 0
end
local action = ARGV[3]
local decoded = cjson.decode(redis.call('HGET', key, 'job'))
local retry_at = tonumber(ARGV[6]) or now_s
if action == 'ack' then
    redis.call('HSET', key, 'status', 'completed', 'finished_at', now_s, 'token', '', 'lease_expires_at', 0)
    redis.call('ZREM', KEYS[3], ARGV[1])
    redis.call('ZREM', KEYS[6], ARGV[1])
    redis.call('HSET', KEYS[7], decoded['dedup_key'], ARGV[1])
    redis.call('ZADD', KEYS[8], now_s + tonumber(ARGV[4]), decoded['dedup_key'])
elseif action == 'nack' then
    local attempts = redis.call('HINCRBY', key, 'attempts', 1)
    redis.call('HSET', key, 'last_error', ARGV[5], 'token', '', 'lease_expires_at', 0)
    redis.call('ZREM', KEYS[3], ARGV[1])
    if attempts >= tonumber(decoded['max_attempts']) then
        redis.call('HSET', key, 'status', 'dead', 'finished_at', now_s)
        redis.call('ZREM', KEYS[6], ARGV[1])
        redis.call('ZADD', KEYS[5], now_s, ARGV[1])
        redis.call('HSET', KEYS[7], decoded['dedup_key'], ARGV[1])
        redis.call('ZADD', KEYS[8], now_s + tonumber(ARGV[4]), decoded['dedup_key'])
    else
        redis.call('HSET', key, 'status', 'pending', 'retry_at', retry_at)
        redis.call('ZADD', KEYS[2], retry_at, ARGV[1])
    end
elseif action == 'release' then
    redis.call('HSET', key, 'status', 'pending', 'retry_at', retry_at, 'token', '', 'lease_expires_at', 0)
    redis.call('ZREM', KEYS[3], ARGV[1])
    redis.call('ZADD', KEYS[2], retry_at, ARGV[1])
else
    return redis.error_reply('INVALID_ACTION')
end
return 1
"""

_REDIS_HEARTBEAT = """
local key = KEYS[4] .. ARGV[1]
local now = redis.call('TIME')
local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
if redis.call('HGET', key, 'status') ~= 'processing'
    or redis.call('HGET', key, 'token') ~= ARGV[2]
    or tonumber(redis.call('HGET', key, 'lease_expires_at')) <= now_s then
    return 0
end
local expires = now_s + tonumber(ARGV[3])
redis.call('HSET', key, 'lease_expires_at', expires)
redis.call('ZADD', KEYS[3], expires, ARGV[1])
return 1
"""

_REDIS_SIZE = (
    _REDIS_RECOVERY
    + """
recover(KEYS, ARGV[1], ARGV[2])
return redis.call('ZCARD', KEYS[6])
"""
)

_REDIS_CLEAR = """
local cursor = '0'
repeat
    local result = redis.call('SCAN', cursor, 'MATCH', ARGV[1], 'COUNT', 100)
    for _, key in ipairs(result[2]) do
        redis.call('DEL', key)
    end
    cursor = result[1]
until cursor == '0'
return 1
"""


class RedisTaskQueue(LegacyQueueAdapter[Any], JobQueue[Any], BaseTaskQueue):
    """Распределённая атомарная очередь на Redis."""

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379/0",
        queue_name: str = "scraping_queue",
        enable_metrics: bool = True,
        *,
        lease_ttl: float = 30.0,
        dedup_ttl: float = 3600.0,
        max_pending: int | None = 1000,
        redis_client: Any = None,
    ) -> None:
        _validate_options(lease_ttl, dedup_ttl, max_pending)
        if not queue_name or any(char in queue_name for char in "{}*?[]\\"):
            raise ValueError("queue_name содержит недопустимые символы")
        super().__init__()
        if redis_client is None:
            try:
                import redis.asyncio as redis_async
            except ImportError:
                raise OptionalDependencyError(
                    "Библиотека redis не установлена.",
                    dependency="redis",
                    hint="Установите её с помощью 'pip install \"browser-stealth[redis]\"'.",
                )
            redis_client = redis_async.from_url(redis_url)
        self._client = redis_client
        self.redis_url = redis_url
        self.queue_name = queue_name
        self._lease_ttl = lease_ttl
        self._dedup_ttl = dedup_ttl
        self._max_pending = max_pending
        self._prefix = f"browser_stealth:{{{queue_name}}}:"
        self._keys = [
            self._prefix + name
            for name in (
                "ready",
                "delayed",
                "processing",
                "job:",
                "dead",
                "jobs",
                "dedup",
                "dedup_ttl",
            )
        ]
        self._enqueue_script = redis_client.register_script(_REDIS_ENQUEUE)
        self._claim_script = redis_client.register_script(_REDIS_CLAIM)
        self._finish_script = redis_client.register_script(_REDIS_FINISH)
        self._heartbeat_script = redis_client.register_script(_REDIS_HEARTBEAT)
        self._size_script = redis_client.register_script(_REDIS_SIZE)
        self._clear_script = redis_client.register_script(_REDIS_CLEAR)
        self.metrics = QueueMetricsCollector(
            queue_name=queue_name, queue_type="redis", enabled=enable_metrics
        )

    @property
    def lease_ttl(self) -> float:
        """Срок lease в секундах."""
        return self._lease_ttl

    def _run_script(self, script: Any, args: list[str]) -> Any:
        return script(keys=self._keys, args=args)

    async def enqueue(self, job: Job[Any]) -> bool:
        raw = encode_job(job)
        try:
            result = await self._run_script(
                self._enqueue_script,
                [
                    raw,
                    job.job_id,
                    job.dedup_key,
                    "-1" if self._max_pending is None else str(self._max_pending),
                ],
            )
        except Exception as exc:
            message = str(exc)
            if "QUEUE_FULL" in message:
                raise QueueFullError("Очередь заполнена") from exc
            if "DUPLICATE_JOB" in message:
                raise ValueError("job_id уже существует") from exc
            raise
        added = bool(result)
        await self.size()
        return added

    async def _enqueue_legacy(self, job: Job[dict[str, Any]]) -> bool:
        return await self.enqueue(job)

    async def claim(self) -> ClaimedJob[Any] | None:
        token = str(uuid.uuid4())
        result = await self._run_script(
            self._claim_script,
            [
                "lease истёк",
                str(self._dedup_ttl),
                token,
                str(self._lease_ttl),
            ],
        )
        if not result:
            await self.size()
            return None
        raw, _job_id, returned_token, expires, last_error, attempt = result
        claim = ClaimedJob(
            job=decode_job(_text(raw)),
            attempt=int(attempt),
            lease=Lease(_text(returned_token), float(expires)),
            last_error=_text(last_error) or None,
        )
        await self.size()
        return claim

    async def _claim_legacy(self) -> ClaimedJob[Any] | None:
        return await self.claim()

    async def heartbeat(self, claim: ClaimedJob[Any]) -> bool:
        result = await self._run_script(
            self._heartbeat_script,
            [claim.job.job_id, claim.lease.token, str(self._lease_ttl)],
        )
        return bool(result)

    async def ack(self, claim: ClaimedJob[Any]) -> bool:
        return await self._finish(claim, "ack")

    async def _ack_legacy(self, claim: ClaimedJob[Any]) -> bool:
        return await self.ack(claim)

    async def nack(self, claim: ClaimedJob[Any], error: str, retry_at: float | None = None) -> bool:
        return await self._finish(claim, "nack", safe_error(error), retry_at)

    async def _nack_legacy(self, claim: ClaimedJob[Any], error: str) -> bool:
        return await self.nack(claim, error)

    async def release(self, claim: ClaimedJob[Any], retry_at: float | None = None) -> bool:
        return await self._finish(claim, "release", retry_at=retry_at)

    async def _finish(
        self,
        claim: ClaimedJob[Any],
        action: str,
        error: str = "",
        retry_at: float | None = None,
    ) -> bool:
        result = await self._run_script(
            self._finish_script,
            [
                claim.job.job_id,
                claim.lease.token,
                action,
                str(self._dedup_ttl),
                error,
                "" if retry_at is None else str(retry_at),
            ],
        )
        finished = bool(result)
        await self.size()
        return finished

    async def size(self) -> int:
        active = await self._run_script(
            self._size_script,
            ["lease истёк", str(self._dedup_ttl)],
        )
        size = int(active)
        self.metrics.set_pending_size(size)
        return size

    async def dead_letters(self, limit: int = 100) -> list[DeadLetter[Any]]:
        if limit <= 0:
            return []
        ids = await self._client.zrange(self._keys[4], 0, limit - 1)
        result: list[DeadLetter[Any]] = []
        for job_id in ids:
            raw = await self._client.hget(self._keys[3] + _text(job_id), "job")
            if raw is None:
                continue
            data = await self._client.hgetall(self._keys[3] + _text(job_id))
            job = decode_job(_text(raw))
            result.append(
                DeadLetter(
                    job=job,
                    attempts=int(_text(data.get(b"attempts", data.get("attempts"))) or 0),
                    last_error=_text(data.get(b"last_error", data.get("last_error"))) or None,
                    failed_at=float(
                        _text(data.get(b"finished_at", data.get("finished_at"))) or 0.0
                    ),
                )
            )
        return result

    async def clear(self) -> None:
        await self._run_script(self._clear_script, [self._prefix + "*"])
        self._legacy_claims.clear()
        self.metrics.set_pending_size(0)

    async def close(self) -> None:
        close = getattr(self._client, "aclose", None)
        if close is not None:
            await close()


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)
