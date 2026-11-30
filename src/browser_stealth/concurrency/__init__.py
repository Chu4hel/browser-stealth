"""
Модуль chutils.scraping.concurrency: Умная очередь задач, распределение нагрузки и воркеры.
"""

from .base import BaseTaskQueue, JobQueue, QueueFullError
from .limiter import DomainRateLimiter
from .models import ClaimedJob, DeadLetter, Job, Lease, ScrapingTask
from .pool import BrowserProcessPool, WorkerPool
from .queues import InMemoryTaskQueue, PersistentTaskQueue, RedisTaskQueue
from .reaper import (
    IdleBrowserReaper,
    IdleBrowserReaperConfig,
    IdleReaper,
    IdleReaperConfig,
)
from .tabs import SessionTabPool, TabSession

__all__ = [
    "BaseTaskQueue",
    "BrowserProcessPool",
    "ClaimedJob",
    "DeadLetter",
    "DomainRateLimiter",
    "IdleBrowserReaper",
    "IdleBrowserReaperConfig",
    "IdleReaper",
    "IdleReaperConfig",
    "InMemoryTaskQueue",
    "Job",
    "JobQueue",
    "Lease",
    "PersistentTaskQueue",
    "QueueFullError",
    "RedisTaskQueue",
    "ScrapingTask",
    "SessionTabPool",
    "TabSession",
    "WorkerPool",
]
