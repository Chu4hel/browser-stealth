"""Live-тесты атомарного RedisTaskQueue; требуют --redis-url и extra redis."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest

from browser_stealth.concurrency.base import QueueFullError
from browser_stealth.concurrency.models import ClaimedJob, Job, Lease, ScrapingTask, safe_error
from browser_stealth.concurrency.queues import RedisTaskQueue

pytestmark = [pytest.mark.asyncio, pytest.mark.redis_integration]

QueueFactory = Callable[..., AsyncIterator[RedisTaskQueue]]


def _job(job_id: str, **kwargs: Any) -> Job[Any]:
    return Job(payload={"id": job_id}, job_id=job_id, **kwargs)


def _require_claim(claim: ClaimedJob[Any] | None) -> ClaimedJob[Any]:
    assert claim is not None, "Готовое задание должно быть захвачено"
    return claim


@pytest.fixture
def redis_url(request: pytest.FixtureRequest) -> str:
    value = request.config.getoption("--redis-url")
    if not value:
        pytest.skip("Для live-теста укажите --redis-url")
    return str(value)


@pytest.fixture
def queue_factory(redis_url: str) -> QueueFactory:
    @asynccontextmanager
    async def create(**kwargs: Any) -> AsyncIterator[RedisTaskQueue]:
        queue = RedisTaskQueue(
            redis_url,
            queue_name=f"test-{uuid.uuid4()}",
            enable_metrics=False,
            **kwargs,
        )
        try:
            await queue.clear()
            yield queue
        finally:
            await queue.clear()
            await queue.close()

    return create


async def test_generic_payload_priority_and_script_flush(
    queue_factory: QueueFactory,
) -> None:
    """После SCRIPT FLUSH enqueue/claim повторно регистрируют Lua и сохраняют Job."""
    async with queue_factory() as queue:
        await queue._client.script_flush()
        low = _job("low", priority=-1)
        high = Job(
            payload=["generic", {"nested": True}],
            job_id="high",
            priority=10,
            dedup_key="high-key",
            max_attempts=4,
            created_at=1_700_000_000.0,
        )
        assert await queue.enqueue(low)
        assert await queue.enqueue(high)

        first = _require_claim(await queue.claim())
        assert first.job == high
        assert first.attempt == 1
        assert first.last_error is None
        assert await queue.ack(first)
        second = _require_claim(await queue.claim())
        assert second.job == low
        assert await queue.ack(second)
        assert await queue.size() == 0


async def test_retry_at_attempts_and_safe_dead_letter(
    queue_factory: QueueFactory,
) -> None:
    """Отложенный retry получает новый token/attempt, а terminal error безопасен."""
    async with queue_factory() as queue:
        job = _job("retry", max_attempts=2)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())
        retry_at = time.time() + 0.25
        raw_error = " \x00temporary\r\nfailure " + "x" * 2100

        assert await queue.nack(first, raw_error, retry_at=retry_at)
        assert await queue.size() == 1
        assert await queue.claim() is None
        await asyncio.sleep(0.3)

        second = _require_claim(await queue.claim())
        assert second.job == job
        assert second.attempt == 2
        assert second.last_error == safe_error(raw_error)
        assert second.lease.token != first.lease.token
        assert await queue.ack(first) is False
        assert await queue.nack(second, "terminal\x00error")
        assert await queue.size() == 0

        dead = await queue.dead_letters()
        assert len(dead) == 1
        assert dead[0].job == job
        assert dead[0].attempts == 2
        assert dead[0].last_error == "terminalerror"
        assert dead[0].failed_at > 0
        assert await queue.dead_letters(0) == []


async def test_capacity_counts_processing_and_duplicate_ids(
    queue_factory: QueueFactory,
) -> None:
    """processing занимает ёмкость, а повторный job_id не перезаписывает состояние."""
    async with queue_factory(max_pending=1) as queue:
        first_job = _job("first")
        assert await queue.enqueue(first_job)
        with pytest.raises(ValueError, match="job_id"):
            await queue.enqueue(replace(first_job, dedup_key="different-key"))
        claim = _require_claim(await queue.claim())
        with pytest.raises(QueueFullError):
            await queue.enqueue(_job("second"))
        assert await queue.size() == 1
        assert await queue.ack(claim)
        assert await queue.enqueue(_job("second"))


async def test_dedup_ttl_expires_after_ack_and_dead_letter(
    queue_factory: QueueFactory,
) -> None:
    """Dedup удерживается после terminal state и освобождается по Redis TIME."""
    async with queue_factory(dedup_ttl=0.2) as queue:
        for terminal in ("ack", "dead"):
            original = _job(
                f"original-{terminal}",
                dedup_key=f"shared-{terminal}",
                max_attempts=1,
            )
            assert await queue.enqueue(original)
            assert await queue.enqueue(replace(original, job_id=f"duplicate-{terminal}")) is False
            claim = _require_claim(await queue.claim())
            if terminal == "ack":
                assert await queue.ack(claim)
            else:
                assert await queue.nack(claim, "dead")
            assert await queue.enqueue(replace(original, job_id=f"terminal-{terminal}")) is False

            replacement = replace(original, job_id=f"replacement-{terminal}")
            async with asyncio.timeout(2.0):
                while not await queue.enqueue(replacement):
                    await asyncio.sleep(0.02)
            reclaimed = _require_claim(await queue.claim())
            assert reclaimed.job == replacement
            assert reclaimed.attempt == 1
            assert await queue.ack(reclaimed)


async def test_heartbeat_extends_lease_and_fences_old_owner(
    queue_factory: QueueFactory,
) -> None:
    """Heartbeat продлевает право на ack; просроченный token не меняет задание."""
    async with queue_factory(lease_ttl=0.25) as queue:
        job = _job("lease", max_attempts=3)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())
        original_expiry = first.lease.expires_at
        await asyncio.sleep(0.18)
        assert await queue.heartbeat(first)
        await asyncio.sleep(0.18)
        assert time.time() > original_expiry
        assert await queue.heartbeat(first)

        forged = replace(first, lease=Lease("foreign", first.lease.expires_at + 10))
        assert await queue.heartbeat(forged) is False
        assert await queue.ack(forged) is False
        assert await queue.nack(forged, "foreign") is False
        assert await queue.release(forged) is False
        assert await queue.ack(first)


async def test_expired_lease_reclaim_and_terminal_recovery(
    queue_factory: QueueFactory,
) -> None:
    """Истечение lease расходует попытку, создаёт новый token и может привести в dead."""
    async with queue_factory(lease_ttl=0.15) as queue:
        job = _job("recover", max_attempts=2)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())
        await asyncio.sleep(0.2)

        second = _require_claim(await queue.claim())
        assert second.job == job
        assert second.attempt == 2
        assert second.last_error == "lease истёк"
        assert second.lease.token != first.lease.token
        assert await queue.ack(first) is False
        assert await queue.nack(first, "stale") is False
        assert await queue.release(first) is False
        assert await queue.heartbeat(first) is False

        await asyncio.sleep(0.2)
        assert await queue.claim() is None
        dead = await queue.dead_letters()
        assert len(dead) == 1
        assert dead[0].attempts == 2
        assert dead[0].last_error == "lease истёк"
        assert await queue.ack(second) is False


async def test_concurrent_consumers_claim_each_job_once(redis_url: str) -> None:
    """Два Redis-клиента распределяют задания без двойного claim и потери dedup."""
    name = f"test-{uuid.uuid4()}"
    first = RedisTaskQueue(redis_url, queue_name=name, enable_metrics=False)
    second = RedisTaskQueue(redis_url, queue_name=name, enable_metrics=False)
    try:
        await first.clear()
        jobs = [_job(f"shared-{index}", dedup_key=f"key-{index}") for index in range(20)]
        added = await asyncio.gather(
            *((first if index % 2 else second).enqueue(job) for index, job in enumerate(jobs))
        )
        assert sum(added) == len(jobs)
        assert await first.size() == len(jobs)

        results = await asyncio.gather(
            *((first if index % 2 else second).claim() for index in range(40))
        )
        claims = [claim for claim in results if claim is not None]
        ids = [claim.job.job_id for claim in claims]
        assert len(ids) == len(set(ids)) == len(jobs)
        assert set(ids) == {job.job_id for job in jobs}
        assert all(claim.attempt == 1 for claim in claims)
        assert all(
            await asyncio.gather(
                *((first if index % 2 else second).ack(claim) for index, claim in enumerate(claims))
            )
        )
        assert await first.size() == 0
        assert await second.size() == 0
    finally:
        await first.clear()
        await second.close()


async def test_clear_removes_canonical_orphan_index_and_dedup_keys(
    queue_factory: QueueFactory,
) -> None:
    """clear удаляет canonical HASH и осиротевшие индексы только своего префикса."""
    async with queue_factory() as queue:
        assert await queue.enqueue(_job("canonical", dedup_key="canonical-key"))
        job_key = queue._keys[3] + "canonical"
        await queue._client.hset(job_key, mapping={"job": "orphan", "status": "pending"})
        await queue._client.zadd(queue._keys[0], {"orphan:0:missing": 0})
        await queue._client.zadd(queue._keys[1], {"orphan-delayed": 0})
        await queue._client.zadd(queue._keys[2], {"orphan-processing": 0})
        await queue._client.zadd(queue._keys[4], {"orphan-dead": 0})
        await queue._client.zadd(queue._keys[5], {"orphan-job": 0})
        unrelated = f"browser_stealth:other-{uuid.uuid4()}:ready"
        await queue._client.set(unrelated, "keep")

        await queue.clear()

        assert await queue._client.exists(job_key) == 0
        remaining = [key async for key in queue._client.scan_iter(match=queue._prefix + "*")]
        assert remaining == []
        assert await queue._client.get(unrelated) == b"keep"
        assert await queue.size() == 0
        assert await queue.dead_letters() == []
        assert await queue.enqueue(_job("canonical", dedup_key="canonical-key"))
        await queue._client.delete(unrelated)


async def test_legacy_adapter_uses_claim_token_and_rejects_stale_completion(
    queue_factory: QueueFactory,
) -> None:
    """Старый ScrapingTask API сохраняет retry metadata и fencing через token."""
    async with queue_factory() as queue:
        task = ScrapingTask(url="https://example.test/legacy", priority=5)
        assert await queue.push(task)
        popped = await queue.pop()
        assert popped is not None
        assert popped.task_id == task.task_id
        assert popped._queue_token
        assert await queue.complete(popped) is None
        assert await queue.complete(popped) is None
        assert await queue.size() == 0

        failed = ScrapingTask(url="https://example.test/failed", max_attempts=1)
        assert await queue.push(failed)
        popped = await queue.pop()
        assert popped is not None
        assert await queue.fail(popped, "legacy\x00failure") is None
        dead = await queue.dead_letters()
        assert len(dead) == 1
        assert dead[0].last_error == "legacyfailure"
