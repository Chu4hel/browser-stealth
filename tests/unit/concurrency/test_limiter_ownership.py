"""Тесты владения semaphore и задержкой в DomainRateLimiter."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import pytest

from browser_stealth.concurrency.limiter import DomainRateLimiter

URL = "https://example.com/resource"
_REAL_SLEEP = asyncio.sleep


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await _REAL_SLEEP(0)


@pytest.mark.parametrize("cancel_during", ["semaphore", "delay", "domain_lock"])
@pytest.mark.asyncio
async def test_cancelled_acquire_never_over_releases_semaphore(
    cancel_during: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отмена на любом этапе acquire возвращает только приобретённый permit."""
    limiter = DomainRateLimiter(
        default_delay=10.0 if cancel_during == "delay" else 0.0,
        max_domain_concurrency={"example.com": 1},
    )
    domain_lock: asyncio.Lock | None = None
    if cancel_during == "semaphore":
        await limiter.acquire(URL)
    elif cancel_during == "domain_lock":
        await limiter.acquire(URL)
        limiter.release(URL)
        domain_lock = limiter._domain_locks["example.com"]
        await domain_lock.acquire()
    else:
        limiter._last_request_time["example.com"] = time.monotonic()
        entered = asyncio.Event()

        async def blocked_sleep(delay: float) -> None:
            assert delay > 0
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr("browser_stealth.concurrency.limiter.asyncio.sleep", blocked_sleep)

    waiter = asyncio.create_task(limiter.acquire(URL))
    if cancel_during == "semaphore":
        await _wait_until(lambda: len(limiter._semaphores["example.com"]._waiters or ()) > 0)
    elif cancel_during == "domain_lock":
        assert domain_lock is not None
        await _wait_until(lambda: len(domain_lock._waiters or ()) > 0)
    else:
        await asyncio.wait_for(entered.wait(), timeout=1.0)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    if cancel_during == "semaphore":
        limiter.release(URL)
    elif cancel_during == "domain_lock":
        assert domain_lock is not None
        domain_lock.release()
    assert limiter._active_connections.get("example.com", 0) == 0
    assert limiter._semaphores["example.com"]._value == 1


@pytest.mark.asyncio
async def test_extra_release_does_not_inflate_future_capacity() -> None:
    """Лишний release игнорируется и не превращает max_concurrency=1 в неограниченный."""
    limiter = DomainRateLimiter(
        default_delay=0.0,
        max_domain_concurrency={"example.com": 1},
    )
    await limiter.acquire(URL)
    limiter.release(URL)
    limiter.release(URL)
    assert limiter._semaphores["example.com"]._value == 1

    await limiter.acquire(URL)
    assert limiter._active_connections["example.com"] == 1
    assert limiter._semaphores["example.com"]._value == 0
    limiter.release(URL)
    assert limiter._active_connections.get("example.com", 0) == 0
    assert limiter._semaphores["example.com"]._value == 1


@pytest.mark.asyncio
async def test_successful_acquire_and_release_preserve_semaphore_ownership() -> None:
    """После успешного acquire release возвращает ровно один semaphore permit."""
    limiter = DomainRateLimiter(
        default_delay=0.0,
        max_domain_concurrency={"example.com": 2},
    )
    await limiter.acquire(URL)
    await limiter.acquire(URL)
    assert limiter._semaphores["example.com"]._value == 0
    assert limiter._active_connections["example.com"] == 2

    limiter.release(URL)
    assert limiter._semaphores["example.com"]._value == 1
    limiter.release(URL)
    limiter.release(URL)
    assert limiter._semaphores["example.com"]._value == 2
    assert limiter._active_connections.get("example.com", 0) == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_domain_concurrency": {"example.com": 0}},
        {"default_delay": -1.0},
        {"domain_rules": {"example.com": -1.0}},
    ],
)
def test_invalid_limits_rejected(kwargs: dict[str, object]) -> None:
    """Отрицательные задержки и неположительные лимиты недопустимы."""
    with pytest.raises(ValueError):
        DomainRateLimiter(**kwargs)
