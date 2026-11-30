"""Объект активной аренды ``ProfileLease`` и контекстная операция ``_AcquireOp``."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from browser_stealth.exceptions import ProfileLeaseLostError
from browser_stealth.profiles._registry_models import ProfileLeaseRecord, ProfileRef

if TYPE_CHECKING:
    from browser_stealth.profiles.registry import ProfileRegistry


class ProfileLease:
    """Активная аренда профиля с fencing_token и поддержкой async with."""

    def __init__(
        self,
        registry: ProfileRegistry,
        record: ProfileLeaseRecord,
        profile_dir: Path,
        *,
        ttl: float,
    ) -> None:
        """Инициализирует объект активной аренды профиля.

        Args:
            registry: Экземпляр ``ProfileRegistry``.
            record: Запись аренды из БД.
            profile_dir: Каталог профиля.
            ttl: Исходное время жизни аренды в секундах.
        """
        self._registry = registry
        self._record = record
        self._profile_dir = profile_dir
        self._ttl = ttl
        self._released = False

    @property
    def profile_id(self) -> str:
        """Идентификатор арендованного профиля."""
        return self._record.profile_id

    @property
    def owner_id(self) -> str:
        """Идентификатор владельца аренды."""
        return self._record.owner_id

    @property
    def lease_token(self) -> str:
        """Уникальный токен текущей аренды."""
        return self._record.lease_token

    @property
    def fencing_token(self) -> int:
        """Монотонный fencing_token для защиты от устаревших воркеров."""
        return self._record.fencing_token

    @property
    def record(self) -> ProfileLeaseRecord:
        """Текущая запись аренды."""
        return self._record

    @property
    def profile_ref(self) -> ProfileRef:
        """Безопасная ссылка на арендованный профиль для BrowserSession."""
        return ProfileRef(
            profile_id=self._record.profile_id,
            profile_dir=self._profile_dir,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
            registry_db_path=self._registry.db_path,
        )

    async def heartbeat(self, *, ttl: float | None = None) -> ProfileLeaseRecord:
        """Продлевает срок действия аренды с проверкой token/fencing_token.

        Args:
            ttl: Новое время жизни аренды в секундах; None — использовать исходный TTL.

        Returns:
            Обновлённая запись аренды ``ProfileLeaseRecord``.
        """
        updated = await self._registry.heartbeat(
            self._record.profile_id,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
            ttl=self._ttl if ttl is None else ttl,
        )
        self._record = updated
        return updated

    async def commit_usage(self) -> None:
        """Фиксирует обновление last_used_at, если lease не был reclaimed."""
        await self._registry.commit_usage(
            self._record.profile_id,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
        )

    async def release(self) -> ProfileLeaseRecord:
        """Освобождает аренду с проверкой token/fencing_token.

        Returns:
            Итоговая запись аренды ``ProfileLeaseRecord`` после освобождения.
        """
        if self._released:
            return self._record
        released = await self._registry.release(
            self._record.profile_id,
            lease_token=self._record.lease_token,
            fencing_token=self._record.fencing_token,
        )
        self._record = released
        self._released = True
        return released

    async def __aenter__(self) -> Self:
        """Возвращает активную аренду при входе в ``async with``."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Освобождает аренду при выходе из контекста, не маскируя исключения."""
        if not self._released:
            try:
                await self.release()
            except ProfileLeaseLostError:
                if exc_val is None:
                    raise


class _AcquireOp:
    """Поддерживает как ``await registry.acquire(...)``, так и ``async with registry.acquire(...)``."""

    def __init__(self, coro_factory: Callable[[], Coroutine[Any, Any, ProfileLease]]) -> None:
        self._factory = coro_factory
        self._lease: ProfileLease | None = None

    def __await__(self) -> Any:
        return self._factory().__await__()

    async def __aenter__(self) -> ProfileLease:
        self._lease = await self._factory()
        return self._lease

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._lease is not None:
            await self._lease.__aexit__(exc_type, exc_val, exc_tb)


__all__ = ["ProfileLease", "_AcquireOp"]
