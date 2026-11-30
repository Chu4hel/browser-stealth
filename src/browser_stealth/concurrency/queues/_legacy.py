"""Совместимость ScrapingTask API с claim-based очередью."""

from __future__ import annotations

import math
import time
from collections.abc import Mapping
from typing import Any, Generic, TypeVar, cast

from ..models import ClaimedJob, Job, ScrapingTask, safe_error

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
        """Добавляет задачу в очередь (legacy-адаптер).

        Args:
            task: Задача скрапинга для постановки в очередь.

        Returns:
            True, если задача добавлена; False, если задача дедуплицирована.
        """
        return await self._enqueue_legacy(_task_to_job(task))

    async def pop(self) -> ScrapingTask | None:
        """Извлекает следующую готовую задачу из очереди (legacy-адаптер).

        Returns:
            Экземпляр `ScrapingTask` или None, если готовых задач нет.
        """
        claim = await self._claim_legacy()
        return self._remember(claim) if claim is not None else None

    async def complete(self, task: ScrapingTask) -> None:
        """Подтверждает успешное выполнение задачи (legacy-адаптер).

        Args:
            task: Выполненная задача скрапинга.
        """
        claim = self._take(task)
        if claim is not None:
            await self._ack_legacy(claim)

    async def fail(self, task: ScrapingTask, error: str) -> None:
        """Регистрирует ошибку выполнения задачи (legacy-адаптер).

        Args:
            task: Задача скрапинга, завершившаяся с ошибкой.
            error: Текст сообщения об ошибке.
        """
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
