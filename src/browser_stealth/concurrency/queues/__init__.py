"""Реализации очередей: InMemoryTaskQueue, PersistentTaskQueue, RedisTaskQueue."""

import time as time

from ._legacy import LegacyQueueAdapter
from .memory import InMemoryTaskQueue
from .persistent import PersistentTaskQueue
from .redis import RedisTaskQueue

__all__ = [
    "InMemoryTaskQueue",
    "LegacyQueueAdapter",
    "PersistentTaskQueue",
    "RedisTaskQueue",
]
