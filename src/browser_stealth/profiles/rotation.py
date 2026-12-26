"""Универсальные алгоритмы и стратегии ротации профилей браузера."""

from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from typing import Generic, TypeVar

TProfile = TypeVar("TProfile")


class ProfileRotationStrategy(ABC, Generic[TProfile]):
    """Абстрактный базовый класс стратегии ротации профилей."""

    @abstractmethod
    def select(
        self,
        profiles: Sequence[TProfile],
        *,
        exclude: set[str] | None = None,
        key_fn: Callable[[TProfile], str] | None = None,
        session_id: str | None = None,
    ) -> TProfile | None:
        """Выбирает наиболее подходящий профиль из списка кандидатов.

        Args:
            profiles: Список доступных профилей.
            exclude: Опциональное множество идентификаторов профилей, исключаемых из выбора.
            key_fn: Функция извлечения уникального строкового ключа (имени) профиля.
            session_id: Опциональный идентификатор пользовательской сессии/задачи для affinity.

        Returns:
            Выбранный профиль или None, если кандидатов нет.
        """
        ...


class RoundRobinRotation(ProfileRotationStrategy[TProfile]):
    """Циклическая стратегия ротации профилей (Round-Robin)."""

    def __init__(self) -> None:
        # Храним ключ последнего выбранного профиля, а не индекс в
        # отфильтрованном списке: при исключениях индекс указывал на чужой
        # элемент и давал повторы/пропуски.
        self._last_key: str | None = None

    def select(
        self,
        profiles: Sequence[TProfile],
        *,
        exclude: set[str] | None = None,
        key_fn: Callable[[TProfile], str] | None = None,
        session_id: str | None = None,
    ) -> TProfile | None:
        """Выбирает следующий профиль по кругу, пропуская исключенные.

        Args:
            profiles: Список доступных профилей.
            exclude: Идентификаторы профилей, исключаемых из выбора.
            key_fn: Функция извлечения уникального ключа профиля.
            session_id: Идентификатор сессии (не используется данной стратегией).

        Returns:
            Выбранный профиль или None, если кандидатов нет.
        """
        k_fn = key_fn or str
        candidates = [p for p in profiles if not exclude or k_fn(p) not in exclude]
        if not candidates:
            return None

        index = 0
        if self._last_key is not None:
            keys = [k_fn(candidate) for candidate in candidates]
            if self._last_key in keys:
                index = (keys.index(self._last_key) + 1) % len(candidates)
        chosen = candidates[index]
        self._last_key = k_fn(chosen)
        return chosen


class LeastUsedRotation(ProfileRotationStrategy[TProfile]):
    """Стратегия выбора наименее используемого профиля (Least Recently / Frequently Used)."""

    def __init__(
        self,
        score_fn: Callable[[TProfile], tuple[object, ...]] | None = None,
    ) -> None:
        """Инициализирует стратегию.

        Args:
            score_fn: Функция вычисления веса профиля (чем меньше значение, тем выше приоритет выбора).
                      По умолчанию: `(getattr(p, 'success_count', 0), getattr(p, 'last_used_at', 0.0))`.
        """
        self._score_fn = score_fn or (
            lambda p: (
                getattr(p, "success_count", 0),
                getattr(p, "last_used_at", 0.0),
            )
        )

    def select(
        self,
        profiles: Sequence[TProfile],
        *,
        exclude: set[str] | None = None,
        key_fn: Callable[[TProfile], str] | None = None,
        session_id: str | None = None,
    ) -> TProfile | None:
        """Выбирает профиль с наименьшим весом score_fn среди кандидатов.

        Args:
            profiles: Список доступных профилей.
            exclude: Идентификаторы профилей, исключаемых из выбора.
            key_fn: Функция извлечения уникального ключа профиля.
            session_id: Идентификатор сессии (не используется данной стратегией).

        Returns:
            Профиль с минимальным весом или None, если кандидатов нет.
        """
        k_fn = key_fn or str
        candidates = [p for p in profiles if not exclude or k_fn(p) not in exclude]
        if not candidates:
            return None

        candidates.sort(key=self._score_fn)
        return candidates[0]


class RandomRotation(ProfileRotationStrategy[TProfile]):
    """Стратегия случайного выбора профиля."""

    def select(
        self,
        profiles: Sequence[TProfile],
        *,
        exclude: set[str] | None = None,
        key_fn: Callable[[TProfile], str] | None = None,
        session_id: str | None = None,
    ) -> TProfile | None:
        """Выбирает случайный профиль из списка кандидатов.

        Args:
            profiles: Список доступных профилей.
            exclude: Идентификаторы профилей, исключаемых из выбора.
            key_fn: Функция извлечения уникального ключа профиля.
            session_id: Идентификатор сессии (не используется данной стратегией).

        Returns:
            Случайный профиль или None, если кандидатов нет.
        """
        k_fn = key_fn or str
        candidates = [p for p in profiles if not exclude or k_fn(p) not in exclude]
        if not candidates:
            return None
        return random.choice(candidates)


class StickyAffinityRotation(ProfileRotationStrategy[TProfile]):
    """Стратегия привязки профиля к сессии (Session Affinity) с fallback на базовую стратегию."""

    def __init__(
        self,
        fallback_strategy: ProfileRotationStrategy[TProfile] | None = None,
        ttl_seconds: float = 3600.0,
    ) -> None:
        self._fallback_strategy = fallback_strategy or RoundRobinRotation[TProfile]()
        self._ttl_seconds = ttl_seconds
        self._affinity_map: dict[str, tuple[str, float]] = {}

    def _prune_expired(self, now: float) -> None:
        """Удаляет просроченные привязки, чтобы карта не росла бесконечно."""
        expired = [
            session_id
            for session_id, (_, bound_time) in self._affinity_map.items()
            if now - bound_time > self._ttl_seconds
        ]
        for session_id in expired:
            self._affinity_map.pop(session_id, None)

    def bind(self, session_id: str, profile_key: str) -> None:
        """Явно закрепляет сессию за профилем.

        Args:
            session_id: Идентификатор пользовательской сессии.
            profile_key: Уникальный ключ профиля, закрепляемого за сессией.
        """
        now = time.time()
        self._prune_expired(now)
        self._affinity_map[session_id] = (profile_key, now)

    def unbind(self, session_id: str) -> None:
        """Снимает закрепление сессии.

        Args:
            session_id: Идентификатор пользовательской сессии.
        """
        self._affinity_map.pop(session_id, None)

    def select(
        self,
        profiles: Sequence[TProfile],
        *,
        exclude: set[str] | None = None,
        key_fn: Callable[[TProfile], str] | None = None,
        session_id: str | None = None,
    ) -> TProfile | None:
        """Возвращает закрепленный за сессией профиль или выбирает новый через fallback.

        Args:
            profiles: Список доступных профилей.
            exclude: Идентификаторы профилей, исключаемых из выбора.
            key_fn: Функция извлечения уникального ключа профиля.
            session_id: Идентификатор сессии для поиска закрепления.

        Returns:
            Закрепленный или выбранный fallback-стратегией профиль, либо None.
        """
        k_fn = key_fn or str
        now = time.time()
        self._prune_expired(now)

        if session_id and session_id in self._affinity_map:
            bound_key, bound_time = self._affinity_map[session_id]
            if now - bound_time <= self._ttl_seconds:
                if not exclude or bound_key not in exclude:
                    for p in profiles:
                        if k_fn(p) == bound_key:
                            # Обновляем timestamp использования привязки
                            self._affinity_map[session_id] = (bound_key, now)
                            return p
            else:
                self.unbind(session_id)

        # Выбираем новый профиль через fallback
        chosen = self._fallback_strategy.select(
            profiles,
            exclude=exclude,
            key_fn=key_fn,
            session_id=session_id,
        )
        if chosen and session_id:
            self.bind(session_id, k_fn(chosen))
        return chosen


__all__ = [
    "LeastUsedRotation",
    "ProfileRotationStrategy",
    "RandomRotation",
    "RoundRobinRotation",
    "StickyAffinityRotation",
]
