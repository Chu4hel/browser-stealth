"""Монотонное управление единым дедлайном для resolve и action pipeline."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass

ClockFn = Callable[[], float]


@dataclass(frozen=True, slots=True)
class Deadline:
    """Единый монотонный дедлайн, передаваемый через весь pipeline без сброса.

    Attributes:
        deadline_at: Момент истечения бюджета по ``clock()``.
        started_at: Момент старта операции по ``clock()``.
        clock: Функция монотонного времени (по умолчанию ``time.monotonic``).
    """

    deadline_at: float
    started_at: float
    clock: ClockFn = time.monotonic

    @classmethod
    def from_timeout(cls, timeout: float, *, clock: ClockFn = time.monotonic) -> Deadline:
        """Создаёт дедлайн от текущего времени и положительного бюджета.

        Args:
            timeout: Бюджет времени в секундах (> 0).
            clock: Монотонные часы.

        Returns:
            Экземпляр ``Deadline``.

        Raises:
            ValueError: Если ``timeout`` не положителен или не конечен.
        """
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout должен быть конечным положительным числом")
        now = clock()
        return cls(deadline_at=now + timeout, started_at=now, clock=clock)

    def remaining(self) -> float:
        """Возвращает оставшееся время в секундах (не меньше 0.0).

        Returns:
            Оставшееся время в секундах (``>= 0.0``).
        """
        return max(0.0, self.deadline_at - self.clock())

    def expired(self) -> bool:
        """Проверяет, истёк ли дедлайн.

        Returns:
            ``True``, если текущее время достигло или превысило дедлайн.
        """
        return self.clock() >= self.deadline_at

    def elapsed_ms(self) -> float:
        """Возвращает прошедшее с момента старта время в миллисекундах.

        Returns:
            Прошедшее время в миллисекундах (``>= 0.0``).
        """
        return max(0.0, (self.clock() - self.started_at) * 1000.0)

    def slice_window(self, max_window: float) -> float:
        """Возвращает окно опроса, ограниченное оставшимся бюджетом.

        Args:
            max_window: Желаемая максимальная длительность шага в секундах.

        Returns:
            Минимум из ``max_window`` и ``remaining()``.
        """
        if max_window <= 0:
            return 0.0
        return min(max_window, self.remaining())


__all__ = ["ClockFn", "Deadline"]
