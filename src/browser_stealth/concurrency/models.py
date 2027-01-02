"""
Модели данных для модуля chutils.scraping.concurrency.
"""

from __future__ import annotations

import json
import math
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from browser_stealth.redaction import safe_message

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Job(Generic[T]):
    """Задание с произвольным JSON-совместимым payload."""

    payload: T
    priority: int = 0
    max_attempts: int = 3
    job_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    dedup_key: str = ""
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts должен быть положительным")
        if not self.dedup_key:
            object.__setattr__(self, "dedup_key", self.job_id)


@dataclass(frozen=True, slots=True)
class Lease:
    """Владение заданием до указанного срока."""

    token: str
    expires_at: float


@dataclass(frozen=True, slots=True)
class ClaimedJob(Generic[T]):
    """Задание, захваченное воркером с fencing-токеном."""

    job: Job[T]
    attempt: int
    lease: Lease
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class DeadLetter(Generic[T]):
    """Терминально не выполненное задание."""

    job: Job[T]
    attempts: int
    last_error: str | None
    failed_at: float


@dataclass
class ScrapingTask:
    """Модель задачи скрапинга.

    Attributes:
        url: Целевой URL.
        priority: Числовой приоритет (чем выше, тем раньше выполняется).
        payload: Произвольный словарь пользовательских данных.
        attempts: Количество предпринятых попыток выполнения.
        max_attempts: Максимально допустимое количество попыток.
        task_id: Уникальный идентификатор задачи.
        dedup_key: Ключ для дедупликации (по умолчанию совпадает с url).
        created_at: Временная метка создания задачи.
        last_error: Сообщение о последней возникшей ошибке.
    """

    url: str
    priority: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    max_attempts: int = 3
    task_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    dedup_key: str = ""
    created_at: float = field(default_factory=time.time)
    last_error: str | None = None
    _queue_token: str | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.dedup_key:
            self.dedup_key = self.url


def encode_job(job: Job[Any]) -> str:
    """Сериализует задание в канонический JSON.

    Args:
        job: Задание для сериализации.

    Returns:
        Компактная JSON-строка с отсортированными ключами.
    """
    return json.dumps(
        {
            "job_id": job.job_id,
            "payload": job.payload,
            "priority": job.priority,
            "max_attempts": job.max_attempts,
            "dedup_key": job.dedup_key,
            "created_at": job.created_at,
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def decode_job(raw: str) -> Job[Any]:
    """Восстанавливает задание из канонического JSON.

    Args:
        raw: JSON-строка, полученная из `encode_job`.

    Returns:
        Восстановленный экземпляр `Job`.
    """
    data = json.loads(raw)
    return Job(
        job_id=data["job_id"],
        payload=data["payload"],
        priority=data["priority"],
        max_attempts=data["max_attempts"],
        dedup_key=data["dedup_key"],
        created_at=data["created_at"],
    )


def safe_error(error: str, *, max_length: int = 2048) -> str:
    """Оставляет только безопасную однострочную часть сообщения об ошибке.

    Args:
        error: Исходный текст ошибки (возможно, с traceback и управляющими символами).
        max_length: Максимальная длина итоговой строки.

    Returns:
        Очищенная однострочная строка ошибки не длиннее `max_length` символов.
    """
    redacted = safe_message(error)
    message = redacted.split("Traceback (most recent call last):", 1)[0]
    cleaned = "".join(
        char for char in message if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_length]


def retry_delay(base: float, attempt: int, jitter: float = 0.0) -> float:
    """Вычисляет ограниченную экспоненциальную задержку.

    Args:
        base: Базовая задержка в секундах.
        attempt: Номер попытки (начиная с 1).
        jitter: Коэффициент дополнительного случайного разброса (>= 0.0).

    Returns:
        Задержка в секундах с учётом экспоненциального роста и jitter.
    """
    exponent = min(max(attempt - 1, 0), 16)
    multiplier = math.ldexp(1.0, exponent)
    delay = base * multiplier
    if jitter > 0.0:
        delay += jitter * delay
    return delay
