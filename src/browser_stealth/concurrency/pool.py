"""Пул асинхронных и синхронных воркеров для параллельной обработки задач."""

from __future__ import annotations

import asyncio
import inspect
import math
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, cast

from chutils.exceptions import BulkheadLimitExceeded

from browser_stealth.concurrency.reaper import IdleBrowserReaper
from browser_stealth.logging import get_logger as setup_logger

from .base import BaseTaskQueue, JobQueue
from .models import ClaimedJob, Job, ScrapingTask, retry_delay, safe_error

if TYPE_CHECKING:
    from .limiter import DomainRateLimiter


class _LeaseLostError(RuntimeError):
    """Воркер потерял владение заданием."""


@dataclass(slots=True)
class _WorkItem:
    value: ScrapingTask | Job[Any]
    claim: ClaimedJob[Any] | None
    legacy_task: ScrapingTask | None = None


class WorkerPool:
    """Пул воркеров с lease, retry и поддержкой sync/async-обработчиков."""

    def __init__(
        self,
        queue: BaseTaskQueue | JobQueue[Any],
        handler: Callable[[Any], Any],
        limiter: DomainRateLimiter | None = None,
        max_workers: int = 5,
        retry_backoff: float = 2.0,
    ) -> None:
        """Инициализирует пул воркеров.

        Args:
            queue: Очередь задач.
            handler: Синхронная или асинхронная функция-обработчик.
            limiter: Опциональный DomainRateLimiter для контроля нагрузки.
            max_workers: Количество параллельных воркеров.
            retry_backoff: Базовая задержка между попытками.
        """
        if max_workers < 1:
            raise ValueError("max_workers должен быть положительным")
        if not math.isfinite(retry_backoff) or retry_backoff < 0:
            raise ValueError("retry_backoff должен быть конечным и неотрицательным")
        self.queue = queue
        self.handler = handler
        self.limiter = limiter
        self.max_workers = max_workers
        self.retry_backoff = retry_backoff
        self._supports_claims = isinstance(self.queue, JobQueue)

        self._running = False
        self._workers: list[asyncio.Task[None]] = []
        self._active_workers_count = 0
        self._lock = asyncio.Lock()
        self._completed_count = 0
        self._failed_count = 0

    @property
    def completed_count(self) -> int:
        """Количество успешно выполненных задач."""
        return self._completed_count

    @property
    def failed_count(self) -> int:
        """Количество проваленных задач."""
        return self._failed_count

    async def _execute_handler(self, value: ScrapingTask | Job[Any]) -> None:
        is_async = inspect.iscoroutinefunction(self.handler)
        if (
            not is_async
            and not inspect.isfunction(self.handler)
            and not inspect.ismethod(self.handler)
        ):
            is_async = inspect.iscoroutinefunction(type(self.handler).__call__)
        if is_async:
            await self.handler(value)
        else:
            await asyncio.to_thread(self.handler, value)

    async def _next_item(self) -> _WorkItem | None:
        if not self._supports_claims:
            task = await cast(BaseTaskQueue, self.queue).pop()
            return _WorkItem(task, None, task) if task is not None else None
        claim = await cast(JobQueue[Any], self.queue).claim()
        if claim is None:
            return None
        payload = claim.job.payload
        if isinstance(payload, Mapping) and payload.get("kind") == "scraping_task":
            return _WorkItem(_scraping_task_from_job(claim), claim)
        return _WorkItem(claim.job, claim)

    async def _heartbeat_loop(
        self,
        claim: ClaimedJob[Any],
        stop: asyncio.Event,
        lost: asyncio.Event,
    ) -> None:
        queue = cast(JobQueue[Any], self.queue)
        interval = max(getattr(queue, "lease_ttl", 30.0) / 3.0, 0.01)
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except TimeoutError:
                pass
            try:
                owned = await queue.heartbeat(claim)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Ошибка heartbeat задания %s: %s", claim.job.job_id, safe_error(str(exc))
                )
            if not owned:
                lost.set()
                return

    async def _run_handler(self, item: _WorkItem, lost: asyncio.Event) -> None:
        handler_task = asyncio.create_task(self._execute_handler(item.value))
        lost_task = asyncio.create_task(lost.wait())
        try:
            done, _ = await asyncio.wait(
                {handler_task, lost_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if lost_task in done and lost.is_set():
                handler_task.cancel()
                await asyncio.gather(handler_task, return_exceptions=True)
                raise _LeaseLostError("Lease задания потерян")
            await handler_task
        finally:
            lost_task.cancel()
            await asyncio.gather(lost_task, return_exceptions=True)
            if not handler_task.done():
                handler_task.cancel()
                await asyncio.gather(handler_task, return_exceptions=True)

    async def _process_item(self, item: _WorkItem) -> str:
        acquired = False
        heartbeat: asyncio.Task[None] | None = None
        stop = asyncio.Event()
        lost = asyncio.Event()
        start_time = time.monotonic()
        status = "completed"
        try:
            if item.claim is not None:
                heartbeat = asyncio.create_task(self._heartbeat_loop(item.claim, stop, lost))
            url = item.value.url if isinstance(item.value, ScrapingTask) else ""
            if self.limiter is not None and url:
                await self.limiter.acquire(url)
                acquired = True
            if item.claim is not None:
                await self._run_handler(item, lost)
            else:
                await self._execute_handler(item.value)
            if item.claim is not None:
                completed = await cast(JobQueue[Any], self.queue).ack(item.claim)
            else:
                assert item.legacy_task is not None
                await cast(BaseTaskQueue, self.queue).complete(item.legacy_task)
                completed = True
            if completed:
                self._completed_count += 1
            else:
                status = "failed"
        except asyncio.CancelledError:
            status = "cancelled"
            if item.claim is not None:
                await asyncio.shield(cast(JobQueue[Any], self.queue).release(item.claim))
            raise
        except _LeaseLostError:
            status = "failed"
        except Exception as exc:
            from browser_stealth.exceptions import BrowserStealthError

            status = "failed"
            retryable = exc.retryable if isinstance(exc, BrowserStealthError) else True
            safe_reason = (
                f"{exc.code}: {exc.safe_message}"
                if isinstance(exc, BrowserStealthError)
                else safe_error(str(exc))
            )
            if item.claim is not None:
                delay = retry_delay(self.retry_backoff, item.claim.attempt)
                delay += random.uniform(0.0, delay * 0.1)
                queue_obj = cast(JobQueue[Any], self.queue)
                if retryable:
                    failed = await queue_obj.nack(
                        item.claim,
                        safe_reason,
                        retry_at=time.time() + delay,
                    )
                else:
                    try:
                        failed = await queue_obj.nack(
                            item.claim,
                            safe_reason,
                            retry_at=time.time() + delay,
                            retryable=False,
                        )
                    except TypeError:
                        failed = await queue_obj.nack(
                            item.claim,
                            safe_reason,
                            retry_at=time.time() + delay,
                        )
            else:
                assert item.legacy_task is not None
                await cast(BaseTaskQueue, self.queue).fail(item.legacy_task, safe_reason)
                failed = True
            if failed:
                self._failed_count += 1
        finally:
            stop.set()
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            if acquired and self.limiter is not None:
                url = item.value.url if isinstance(item.value, ScrapingTask) else ""
                if url:
                    self.limiter.release(url)
            duration = time.monotonic() - start_time
            metrics_collector = getattr(self.queue, "metrics", None)
            if metrics_collector:
                metrics_collector.observe_execution_duration(duration, status=status)
                metrics_collector.inc_tasks_processed(status=status)
        return status

    async def _worker_loop(self) -> None:
        while self._running:
            try:
                item = await self._next_item()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Ошибка claim задания: %s", safe_error(str(exc)))
                await asyncio.sleep(0.1)
                continue
            if item is None:
                await asyncio.sleep(random.uniform(0.04, 0.09))
                continue
            async with self._lock:
                self._active_workers_count += 1
                metrics_collector = getattr(self.queue, "metrics", None)
                if metrics_collector:
                    metrics_collector.set_active_workers(self._active_workers_count)
            try:
                await self._process_item(item)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(
                    "Ошибка обработки задания %s: %s",
                    item.claim.job.job_id
                    if item.claim is not None
                    else cast(ScrapingTask, item.value).task_id,
                    safe_error(str(exc)),
                )
            finally:
                async with self._lock:
                    self._active_workers_count -= 1
                    if metrics_collector:
                        metrics_collector.set_active_workers(self._active_workers_count)

    async def start(self) -> None:
        """Запускает фоновые задачи воркеров."""
        if self._running:
            return
        self._running = True
        self._workers = [asyncio.create_task(self._worker_loop()) for _ in range(self.max_workers)]

    async def stop(self) -> None:
        """Останавливает все воркеры и освобождает их leases."""
        self._running = False
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()

    async def run_until_complete(self, poll_interval: float = 0.05) -> None:
        """Запускает пул до опустошения очереди и завершения обработок.

        Args:
            poll_interval: Интервал опроса состояния очереди в секундах.
        """
        await self.start()
        try:
            while True:
                size = await self.queue.size()
                async with self._lock:
                    active = self._active_workers_count
                if size == 0 and active == 0:
                    break
                await asyncio.sleep(poll_interval)
        finally:
            await self.stop()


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


logger = setup_logger(__name__)

TKey = TypeVar("TKey")
TWorker = TypeVar("TWorker")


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
        """Захватывает блокировку и сообщает пулу об успешном захвате."""
        await super().acquire()
        if self._on_acquire is not None:
            self._on_acquire()
        return True

    def release(self) -> None:
        """Освобождает блокировку и уведомляет пул через колбэк."""
        super().release()
        self._on_release()


class BrowserProcessPool(Generic[TKey, TWorker]):
    """Супервизор браузерных воркеров с bounded backpressure и LRU."""

    def __init__(
        self,
        worker_factory: Callable[[TKey], Awaitable[TWorker]],
        worker_closer: Callable[[TWorker], Awaitable[None]] | None = None,
        max_parallel_workers: int = 2,
        idle_timeout_seconds: float = 120.0,
        scale_to_zero_seconds: float = 300.0,
        check_interval_seconds: float = 15.0,
        *,
        max_waiting: int = 32,
        acquire_timeout: float | None = None,
    ) -> None:
        """Инициализирует супервизор процессов браузера.

        Args:
            worker_factory: Асинхронная фабрика воркера по ключу.
            worker_closer: Опциональный асинхронный closer.
            max_parallel_workers: Максимальное число живых и создаваемых воркеров.
            idle_timeout_seconds: Таймаут простоя избыточных воркеров.
            scale_to_zero_seconds: Таймаут простоя до полного закрытия.
            check_interval_seconds: Периодичность reaper.
            max_waiting: Максимум запросов, ожидающих свободный слот.
            acquire_timeout: Таймаут ожидания слота; None — без таймаута.
        """
        if max_waiting < 0:
            raise ValueError("max_waiting не может быть отрицательным")
        if acquire_timeout is not None and acquire_timeout <= 0:
            raise ValueError("acquire_timeout должен быть положительным")
        self._worker_factory = worker_factory
        self._worker_closer = worker_closer
        self._max_parallel_workers = max(1, max_parallel_workers)
        self._max_waiting = max_waiting
        self._acquire_timeout = acquire_timeout
        self._workers: dict[TKey, TWorker] = {}
        self._worker_locks: dict[TKey, asyncio.Lock] = {}
        self._worker_last_used: dict[TKey, float] = {}
        self._reservations: dict[TKey, int] = {}
        self._creating: dict[TKey, asyncio.Task[TWorker]] = {}
        self._closing: set[TKey] = set()
        self._condition = asyncio.Condition()
        self._condition_notifications: set[asyncio.Task[None]] = set()
        self._waiting = 0
        self._closed = False
        self._idle_reaper = IdleBrowserReaper(
            close_worker_fn=self._close_worker_silently,
            is_worker_busy_fn=self.is_worker_busy,
            get_active_workers_fn=lambda: list(self._workers.keys()),
            get_last_used_fn=lambda key: self._worker_last_used.get(key, time.time()),
            idle_timeout_seconds=idle_timeout_seconds,
            scale_to_zero_seconds=scale_to_zero_seconds,
            check_interval_seconds=check_interval_seconds,
        )

    @property
    def workers(self) -> dict[TKey, TWorker]:
        """Словарь активных воркеров."""
        return self._workers

    @property
    def worker_locks(self) -> dict[TKey, asyncio.Lock]:
        """Словарь индивидуальных блокировок."""
        return self._worker_locks

    @property
    def worker_last_used(self) -> dict[TKey, float]:
        """Временные метки последнего использования."""
        return self._worker_last_used

    @property
    def max_parallel_workers(self) -> int:
        """Лимит одновременно живых воркеров."""
        return self._max_parallel_workers

    @max_parallel_workers.setter
    def max_parallel_workers(self, value: int) -> None:
        self._max_parallel_workers = max(1, value)

    def get_worker_lock(self, key: TKey) -> asyncio.Lock:
        """Возвращает индивидуальный lock воркера.

        Args:
            key: Идентификатор воркера.

        Returns:
            Экземпляр `asyncio.Lock` для указанного воркера.
        """
        if key not in self._worker_locks:
            self._worker_locks[key] = _WorkerLock(
                self._schedule_condition_notify,
                lambda: self._clear_reservations(key),
            )
        return self._worker_locks[key]

    def _schedule_condition_notify(self) -> None:
        task = asyncio.get_running_loop().create_task(self._notify_waiters())
        self._condition_notifications.add(task)
        task.add_done_callback(self._condition_notifications.discard)

    async def _notify_waiters(self) -> None:
        async with self._condition:
            self._condition.notify_all()

    def _is_lock_held(self, key: TKey) -> bool:
        """Проверяет, захвачен ли пользовательский lock воркера."""
        lock = self._worker_locks.get(key)
        return lock.locked() if lock is not None else False

    def _reserve_worker(self, key: TKey) -> None:
        """Резервирует воркер до захвата lock или следующего тика цикла.

        Args:
            key: Идентификатор воркера.
        """
        if key not in self._workers:
            return
        self._reservations[key] = self._reservations.get(key, 0) + 1
        loop = asyncio.get_running_loop()
        loop.call_soon(self._release_reservation, key)

    def _release_reservation(self, key: TKey) -> None:
        """Освобождает одну резервацию воркера и будит ожидающих."""
        count = self._reservations.get(key, 0)
        if count <= 1:
            if self._reservations.pop(key, None) is not None:
                self._schedule_condition_notify()
        else:
            self._reservations[key] = count - 1

    def _clear_reservations(self, key: TKey) -> None:
        """Снимает все резервации воркера после захвата его lock."""
        if self._reservations.pop(key, None) is not None:
            self._schedule_condition_notify()

    def is_worker_busy(self, key: TKey) -> bool:
        """Проверяет, занят ли воркер lock или активной резервацией.

        Args:
            key: Идентификатор воркера.

        Returns:
            True, если воркер в данный момент занят или зарезервирован; иначе False.
        """
        return self._is_lock_held(key) or self._reservations.get(key, 0) > 0

    def touch_worker(self, key: TKey) -> None:
        """Обновляет метку последнего использования.

        Args:
            key: Идентификатор воркера.
        """
        self._worker_last_used[key] = time.time()

    def _has_capacity(self) -> bool:
        return (
            len(self._workers) + len(self._creating) + len(self._closing)
            < self._max_parallel_workers
        )

    async def get_or_create_worker(self, key: TKey) -> TWorker:
        """Возвращает воркера или ждёт bounded-слот для его создания.

        Args:
            key: Идентификатор запрашиваемого воркера.

        Returns:
            Готовый к работе экземпляр воркера.

        Raises:
            BulkheadLimitExceeded: Если пул закрыт, очередь ожидания переполнена
                или истёк таймаут ожидания слота.
        """
        loop = asyncio.get_running_loop()
        deadline = None if self._acquire_timeout is None else loop.time() + self._acquire_timeout
        factory_waiter = False
        async with self._condition:
            if self._closed:
                raise BulkheadLimitExceeded("Пул браузерных воркеров закрыт")
            while True:
                if self._closed:
                    raise BulkheadLimitExceeded("Пул браузерных воркеров закрыт")
                if key in self._workers:
                    if not self._is_lock_held(key):
                        self.touch_worker(key)
                        worker = self._workers[key]
                        self._reserve_worker(key)
                        return worker
                    pending = None
                else:
                    pending = self._creating.get(key)
                    if pending is None:
                        if not self._has_capacity():
                            victim = self._lru_key_locked(key)
                            if victim is not None:
                                await self._evict_lru_locked(key)
                                continue
                        if self._has_capacity():
                            task = asyncio.create_task(self._create_worker(key))
                            self._creating[key] = task
                            task.add_done_callback(self._consume_creation_result)
                            break
                if self._waiting >= self._max_waiting:
                    raise BulkheadLimitExceeded(
                        f"Нет свободных слотов; ожидает уже {self._waiting} запросов"
                    )
                if deadline is not None and deadline <= loop.time():
                    raise BulkheadLimitExceeded("Таймаут ожидания слота")
                self._waiting += 1
                if pending is not None:
                    task = pending
                    factory_waiter = True
                    break
                try:
                    if deadline is None:
                        await self._condition.wait()
                    else:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            raise TimeoutError
                        await asyncio.wait_for(self._condition.wait(), remaining)
                except TimeoutError:
                    raise BulkheadLimitExceeded("Таймаут ожидания слота") from None
                finally:
                    self._waiting -= 1
                    self._condition.notify_all()
        if factory_waiter:
            try:
                if deadline is None:
                    worker = await asyncio.shield(task)
                else:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise BulkheadLimitExceeded("Таймаут ожидания слота")
                    worker = await asyncio.wait_for(asyncio.shield(task), remaining)
            except TimeoutError:
                raise BulkheadLimitExceeded("Таймаут ожидания слота") from None
            finally:
                async with self._condition:
                    self._waiting -= 1
                    self._condition.notify_all()
            self._reserve_worker(key)
            return worker
        worker_result = await asyncio.shield(task)
        self._reserve_worker(key)
        return worker_result

    @staticmethod
    def _consume_creation_result(task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            task.exception()

    async def _create_worker(self, key: TKey) -> TWorker:
        try:
            worker = await self._worker_factory(key)
            async with self._condition:
                self._workers[key] = worker
                self.touch_worker(key)
                self._creating.pop(key, None)
                self._worker_locks.setdefault(key, _WorkerLock(self._schedule_condition_notify))
                if not self._closed:
                    self.start_reaper()
                self._condition.notify_all()
            return worker
        except BaseException:
            async with self._condition:
                self._creating.pop(key, None)
                self._condition.notify_all()
            raise

    def _lru_key_locked(self, exclude_key: TKey | None) -> TKey | None:
        candidates = [
            (key, last_used)
            for key, last_used in self._worker_last_used.items()
            if key != exclude_key and key in self._workers and not self.is_worker_busy(key)
        ]
        return min(candidates, key=lambda item: item[1])[0] if candidates else None

    async def _evict_lru_locked(self, exclude_key: TKey | None) -> TKey | None:
        victim = self._lru_key_locked(exclude_key)
        if victim is None:
            return None
        await self._close_worker_internal(victim)
        return victim

    async def evict_lru_worker(self, exclude_key: TKey | None = None) -> TKey | None:
        """Вытесняет наименее недавно использованный свободный воркер.

        Args:
            exclude_key: Ключ воркера, который нельзя вытеснять.

        Returns:
            Ключ вытесненного воркера или None, если подходящих нет.
        """
        async with self._condition:
            return await self._evict_lru_locked(exclude_key)

    async def _close_worker_internal(self, key: TKey) -> bool:
        worker = self._workers.pop(key, None)
        if worker is None:
            return False
        self._closing.add(key)
        self._worker_last_used.pop(key, None)
        self._worker_locks.pop(key, None)
        try:
            if self._worker_closer is not None:
                await self._worker_closer(worker)
            else:
                close = getattr(worker, "close", None)
                if callable(close):
                    result = close()
                    if inspect.isawaitable(result):
                        await result
        except Exception as exc:
            logger.debug("Ошибка при закрытии воркера %s: %s", key, exc)
        finally:
            self._closing.discard(key)
        return True

    async def close_worker(self, key: TKey) -> bool:
        """Закрывает свободный воркер и уведомляет ожидающих.

        Args:
            key: Идентификатор закрываемого воркера.

        Returns:
            True, если воркер найден и закрыт; False, если он занят или отсутствует.
        """
        async with self._condition:
            if self.is_worker_busy(key):
                return False
            closed = await self._close_worker_internal(key)
            self._condition.notify_all()
            return closed

    async def _close_worker_silently(self, key: TKey) -> None:
        await self.close_worker(key)

    async def close_all(self) -> None:
        """Отменяет создания и закрывает все свободные воркеры."""
        async with self._condition:
            self._closed = True
            creating = list(self._creating.values())
            for task in creating:
                task.cancel()
            self._condition.notify_all()
        if creating:
            await asyncio.gather(*creating, return_exceptions=True)
        async with self._condition:
            for key in list(self._workers):
                if not self.is_worker_busy(key):
                    await self._close_worker_internal(key)
            self._condition.notify_all()
        await self.stop_reaper()
        async with self._condition:
            while self._waiting:
                await self._condition.wait()

    def start_reaper(self) -> None:
        """Запускает фоновый reaper простоя."""
        self._idle_reaper.start()

    async def stop_reaper(self) -> None:
        """Останавливает фоновый reaper."""
        await self._idle_reaper.stop()

    async def reap_idle_workers(self) -> int:
        """Выполняет одну итерацию reaper.

        Returns:
            Количество закрытых простаивающих воркеров.
        """
        return await self._idle_reaper.reap()


__all__ = ["BrowserProcessPool", "WorkerPool"]
