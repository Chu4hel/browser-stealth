"""
Базовый абстрактный класс очереди задач скрапинга.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from .models import ClaimedJob, DeadLetter, Job, ScrapingTask

T = TypeVar("T")


class QueueFullError(RuntimeError):
    """Очередь достигла лимита ожидающих заданий."""


class JobQueue(ABC, Generic[T]):
    """Атомарная очередь с lease и fencing-токенами.

    Гарантия доставки — at-least-once: обработчик должен быть идемпотентным.
    """

    @abstractmethod
    async def enqueue(self, job: Job[T]) -> bool:
        """Добавляет задание в очередь.

        Args:
            job: Задание для постановки в очередь.

        Returns:
            True, если задание добавлено; False при дедупликации.
        """

    @abstractmethod
    async def claim(self) -> ClaimedJob[T] | None:
        """Атомарно захватывает готовое задание.

        Returns:
            Захваченное задание с lease и fencing-токеном или None, если готовых нет.
        """

    @abstractmethod
    async def heartbeat(self, claim: ClaimedJob[T]) -> bool:
        """Продлевает lease текущего владельца.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если lease продлён; False, если токен устарел или задание не найдено.
        """

    @abstractmethod
    async def ack(self, claim: ClaimedJob[T]) -> bool:
        """Завершает задание при совпадении fencing-токена.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если задание успешно подтверждено; иначе False.
        """

    @abstractmethod
    async def nack(
        self,
        claim: ClaimedJob[T],
        error: str,
        retry_at: float | None = None,
        *,
        retryable: bool = True,
    ) -> bool:
        """Регистрирует ошибку и планирует retry или dead-letter.

        Args:
            claim: Активный захват задания.
            error: Текст ошибки выполнения.
            retry_at: Unix-время следующей попытки; None — немедленно или по политике.
            retryable: Можно ли повторять задание при наличии оставшихся попыток.

        Returns:
            True, если состояние задания обновлено; False при несовпадении токена.
        """

    @abstractmethod
    async def release(self, claim: ClaimedJob[T], retry_at: float | None = None) -> bool:
        """Освобождает lease без расходования попытки.

        Args:
            claim: Активный захват задания.
            retry_at: Unix-время возврата в готовность; None — немедленно.

        Returns:
            True, если lease освобождён; False при несовпадении токена.
        """

    @abstractmethod
    async def size(self) -> int:
        """Возвращает число незавершённых заданий.

        Returns:
            Количество заданий в ожидании или обработке.
        """

    @abstractmethod
    async def dead_letters(self, limit: int = 100) -> Sequence[DeadLetter[T]]:
        """Возвращает терминально не выполненные задания.

        Args:
            limit: Максимальное число возвращаемых записей.

        Returns:
            Последовательность записей dead-letter.
        """

    @abstractmethod
    async def clear(self) -> None:
        """Очищает задания, dead-letter и dedup-историю."""


class BaseTaskQueue(ABC):
    """Абстрактная очередь задач скрапинга."""

    @abstractmethod
    async def push(self, task: ScrapingTask) -> bool:
        """Добавляет задачу в очередь.

        Args:
            task: Задача для добавления.

        Returns:
            True, если задача добавлена; False, если задача дедуплицирована.
        """

    @abstractmethod
    async def pop(self) -> ScrapingTask | None:
        """Извлекает задачу с наибольшим приоритетом из очереди.

        Returns:
            Экземпляр ScrapingTask или None, если очередь пуста.
        """

    @abstractmethod
    async def complete(self, task: ScrapingTask) -> None:
        """Помечает задачу как успешно выполненную.

        Args:
            task: Выполненная задача.
        """

    @abstractmethod
    async def fail(self, task: ScrapingTask, error: str) -> None:
        """Обрабатывает ошибку выполнения задачи.

        Args:
            task: Сбойная задача.
            error: Текст ошибки.
        """

    @abstractmethod
    async def size(self) -> int:
        """Возвращает количество элементов в очереди.

        Returns:
            Размер очереди.
        """

    @abstractmethod
    async def clear(self) -> None:
        """Очищает очередь и сбрасывает историю дедупликации."""
