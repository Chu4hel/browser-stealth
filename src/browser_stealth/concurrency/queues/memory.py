"""Приоритетная очередь задач в памяти с lease и TTL-дедупликацией."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any

from chutils.cache import InMemoryCacheBackend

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
        """Добавляет задание в память очереди.

        Args:
            job: Задание для постановки в очередь.

        Returns:
            True, если задание добавлено; False при дедупликации.

        Raises:
            QueueFullError: Если достигнут лимит активных заданий `_max_pending`.
            ValueError: Если задание с таким `job_id` уже существует.
        """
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
        """Атомарно захватывает готовое задание из памяти.

        Returns:
            Захваченное задание с lease и fencing-токеном или None, если готовых нет.
        """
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
        """Продлевает lease активного захвата.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если lease продлён; False при несовпадении токена или истечении lease.
        """
        async with self._lock:
            record = self._owned(claim, time.time())
            if record is None:
                return False
            record.lease_expires_at = time.time() + self._lease_ttl
            return True

    async def ack(self, claim: ClaimedJob[Any]) -> bool:
        """Подтверждает успешное выполнение задания.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если задание завершено; False при устаревшем fencing-токене.
        """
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

    async def nack(
        self,
        claim: ClaimedJob[Any],
        error: str,
        retry_at: float | None = None,
        *,
        retryable: bool = True,
    ) -> bool:
        """Регистрирует ошибку выполнения и планирует retry или dead-letter.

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
            record = self._owned(claim, time.time())
            if record is None:
                return False
            record.attempts += 1
            record.last_error = message
            record.lease_token = None
            record.lease_expires_at = None
            if (not retryable) or record.attempts >= record.job.max_attempts:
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
        """Освобождает lease без расходования попытки.

        Args:
            claim: Активный захват задания.
            retry_at: Unix-время возврата в готовность; None — немедленно.

        Returns:
            True, если lease освобождён; False при несовпадении токена.
        """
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
        """Возвращает число незавершённых заданий.

        Returns:
            Количество заданий в статусах `pending` или `processing`.
        """
        async with self._lock:
            now = time.time()
            self._recover(now)
            self._prune(now)
            self._refresh_metrics()
            return sum(
                record.status in {"pending", "processing"} for record in self._records.values()
            )

    async def dead_letters(self, limit: int = 100) -> list[DeadLetter[Any]]:
        """Возвращает терминально не выполненные задания.

        Args:
            limit: Максимальное число возвращаемых записей.

        Returns:
            Список записей dead-letter, отсортированный по времени ошибки.
        """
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
        """Полностью очищает задания, кэш дедупликации и legacy-захваты."""
        async with self._lock:
            self._records.clear()
            self._legacy_claims.clear()
            self._seen.clear()
            self._refresh_metrics()
