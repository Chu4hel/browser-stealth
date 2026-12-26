"""Внутренние структуры пула воркеров (вынесены из pool.py)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from .models import ClaimedJob, Job, ScrapingTask


class _LeaseLostError(RuntimeError):
    """Воркер потерял владение заданием."""


@dataclass(slots=True)
class _WorkItem:
    value: ScrapingTask | Job[Any]
    claim: ClaimedJob[Any] | None
    legacy_task: ScrapingTask | None = None


def _scraping_task_from_job(claim: ClaimedJob[Any]) -> ScrapingTask:
    job = claim.job
    payload = cast(Mapping[str, Any], job.payload)
    return ScrapingTask(
        url=str(payload["url"]),
        priority=job.priority,
        payload=cast(dict[str, Any], payload.get("payload", {})),
        attempts=claim.attempt - 1,
        max_attempts=job.max_attempts,
        task_id=job.job_id,
        dedup_key=job.dedup_key,
        created_at=job.created_at,
        last_error=claim.last_error,
    )


class _WorkerLock(asyncio.Lock):
    """Асинхронный lock воркера с колбэками при захвате и освобождении."""

    def __init__(
        self,
        on_release: Callable[[], None],
        on_acquire: Callable[[], None] | None = None,
    ) -> None:
        """Инициализирует lock воркера.

        Args:
            on_release: Колбэк, вызываемый после освобождения блокировки.
            on_acquire: Колбэк, вызываемый после успешного захвата блокировки.
        """
        super().__init__()
        self._on_release = on_release
        self._on_acquire = on_acquire

    async def acquire(self) -> Literal[True]:
        """Захватывает блокировку и сообщает пулу об успешном захвате.

        Returns:
            ``True`` после успешного захвата блокировки.
        """
        await super().acquire()
        if self._on_acquire is not None:
            self._on_acquire()
        return True

    def release(self) -> None:
        """Освобождает блокировку и уведомляет пул через колбэк."""
        super().release()
        self._on_release()


__all__ = [
    "_LeaseLostError",
    "_WorkItem",
    "_WorkerLock",
    "_scraping_task_from_job",
]
