"""Контрактные тесты durable-очередей: lease, fencing, retry и миграция."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from browser_stealth.concurrency.base import JobQueue, QueueFullError
from browser_stealth.concurrency.models import (
    ClaimedJob,
    Job,
    Lease,
    encode_job,
    safe_error,
)
from browser_stealth.concurrency.queues import InMemoryTaskQueue, PersistentTaskQueue

QueueFactory = Callable[..., AsyncIterator[JobQueue[Any]]]


def _job(job_id: str, *, payload: Any = None, **kwargs: Any) -> Job[Any]:
    return Job(
        payload={"id": job_id} if payload is None else payload,
        job_id=job_id,
        **kwargs,
    )


def _require_claim(claim: ClaimedJob[Any] | None) -> ClaimedJob[Any]:
    assert claim is not None, "Готовое задание должно быть захвачено"
    return claim


@asynccontextmanager
async def _persistent_queue(db_path: Path, **kwargs: Any) -> AsyncIterator[PersistentTaskQueue]:
    queue = PersistentTaskQueue(db_path, enable_metrics=False, **kwargs)
    try:
        yield queue
    finally:
        await queue.close()


@pytest.fixture(params=["memory", "persistent"])
def queue_factory(request: pytest.FixtureRequest, tmp_path: Path) -> QueueFactory:
    """Создаёт независимую очередь каждого поддерживаемого локального backend."""

    @asynccontextmanager
    async def create(**kwargs: Any) -> AsyncIterator[JobQueue[Any]]:
        if request.param == "memory":
            queue: JobQueue[Any] = InMemoryTaskQueue(enable_metrics=False, **kwargs)
            yield queue
        else:
            async with _persistent_queue(tmp_path / "queue.db", **kwargs) as persistent:
                yield persistent

    return create


async def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 2.0,
) -> None:
    """Ждёт наблюдаемое состояние без фиксированных sleep и таймаутов состояния."""
    async with asyncio.timeout(timeout):
        while True:
            if await predicate():
                return
            await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_clear_resets_jobs_dead_letters_and_dedup(
    queue_factory: QueueFactory,
) -> None:
    """clear удаляет все категории состояния и разрешает тот же dedup_key снова."""
    async with queue_factory() as queue:
        dead_job = _job("dead", dedup_key="dead-key", max_attempts=1)
        completed_job = _job("completed", dedup_key="completed-key")
        assert await queue.enqueue(dead_job)
        assert await queue.nack(_require_claim(await queue.claim()), "terminal")
        assert await queue.enqueue(completed_job)
        assert await queue.ack(_require_claim(await queue.claim()))
        assert len(await queue.dead_letters()) == 1

        await queue.clear()

        assert await queue.size() == 0
        assert await queue.claim() is None
        assert list(await queue.dead_letters()) == []
        assert await queue.enqueue(replace(dead_job, job_id="dead-new"))
        assert await queue.enqueue(replace(completed_job, job_id="completed-new"))


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(
            {"nested": [1, "два", None, True]}, {"nested": [1, "два", None, True]}, id="dict"
        ),
        pytest.param(["строка", 2, False], ["строка", 2, False], id="list"),
        pytest.param("строка", "строка", id="string"),
        pytest.param(42, 42, id="number"),
        pytest.param(None, None, id="null"),
    ],
)
@pytest.mark.asyncio
async def test_generic_json_payload_and_job_fields_round_trip(
    queue_factory: QueueFactory, payload: Any, expected: Any
) -> None:
    """JSON payload не подменяется scraping-схемой и сохраняет все поля Job."""
    async with queue_factory() as queue:
        job = Job(
            payload=payload,
            priority=7,
            max_attempts=4,
            job_id="generic",
            dedup_key="generic-key",
            created_at=1_700_000_000.0,
        )
        assert await queue.enqueue(job)

        claim = _require_claim(await queue.claim())
        assert claim.job == job
        assert claim.job.payload == expected
        if isinstance(payload, (dict, list)):
            assert claim.job.payload is not payload
        assert claim.attempt == 1
        assert claim.last_error is None
        assert claim.lease.token
        assert claim.lease.expires_at > claim.job.created_at
        assert await queue.ack(claim)


@pytest.mark.asyncio
async def test_job_defaults_and_json_encoding_helpers() -> None:
    """Job по умолчанию дедуплицируется по job_id; JSON каноничен и не допускает NaN."""
    explicit = Job(payload={"b": 2, "a": 1}, job_id="explicit")
    defaulted = Job(payload="value", job_id="defaulted")
    assert explicit.dedup_key == "explicit"
    assert defaulted.dedup_key == "defaulted"
    assert encode_job(explicit) == encode_job(replace(explicit))
    with pytest.raises(ValueError):
        Job(payload={}, max_attempts=0)
    with pytest.raises(ValueError):
        encode_job(Job(payload=float("nan")))


@pytest.mark.asyncio
async def test_safe_error_is_single_line_bounded_and_sanitizes_separators() -> None:
    """Ошибка не переносит NUL, CR/LF/разделители строк и обрезается по границе."""
    assert safe_error(" \x00first\r\nsecond\u2028third\t end ") == "first second third end"
    assert safe_error("x" * 3000, max_length=32) == "x" * 32
    assert safe_error("") == ""


@pytest.mark.asyncio
async def test_priority_and_safe_error_survive_retry(queue_factory: QueueFactory) -> None:
    """Приоритет сохраняется, а retry получает sanitized last_error и новую попытку."""
    async with queue_factory() as queue:
        low = _job("low", priority=-1)
        high = _job("high", priority=10)
        assert await queue.enqueue(low)
        assert await queue.enqueue(high)

        first = _require_claim(await queue.claim())
        assert first.job == high
        error = " \x00timeout\r\n  details " + "x" * 2100
        assert await queue.nack(first, error)

        second = _require_claim(await queue.claim())
        assert second.job == high
        assert second.attempt == 2
        assert second.last_error == safe_error(error)
        assert await queue.ack(second)
        third = _require_claim(await queue.claim())
        assert third.job == low
        assert await queue.ack(third)


@pytest.mark.asyncio
async def test_size_counts_pending_processing_and_delayed_retry(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """size — число всех незавершённых Job, а не только готовых pending."""
    now = 10_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    async with queue_factory() as queue:
        jobs = [_job(f"size-{index}", dedup_key=f"size-key-{index}") for index in range(3)]
        assert await queue.enqueue(jobs[0])
        assert await queue.enqueue(jobs[1])
        assert await queue.size() == 2

        processing = _require_claim(await queue.claim())
        assert await queue.size() == 2
        retry_at = now + 100.0
        assert await queue.release(processing, retry_at=retry_at)
        assert await queue.size() == 2

        ready = _require_claim(await queue.claim())
        assert ready.job == jobs[1]
        assert await queue.nack(ready, "retry", retry_at=retry_at)
        assert await queue.size() == 2
        assert await queue.claim() is None

        now = retry_at
        first = _require_claim(await queue.claim())
        second = _require_claim(await queue.claim())
        assert await queue.ack(first)
        assert await queue.size() == 1
        assert await queue.ack(second)
        assert await queue.size() == 0


@pytest.mark.asyncio
async def test_nack_honors_retry_at_before_exposing_next_attempt(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отложенный retry не claim-ится до retry_at и не расходует лишних попыток."""
    now = 10_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    async with queue_factory() as queue:
        job = _job("retry", max_attempts=2)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())

        assert await queue.nack(first, "temporary", retry_at=now + 5.0)
        assert await queue.claim() is None
        assert await queue.size() == 1

        now += 5.0
        second = _require_claim(await queue.claim())
        assert second.job == job
        assert second.attempt == 2
        assert second.last_error == "temporary"
        assert second.lease.token != first.lease.token


@pytest.mark.asyncio
async def test_release_preserves_attempt_even_with_max_attempts_one(
    queue_factory: QueueFactory,
) -> None:
    """release возвращает Job без инкремента attempts и без dead-letter."""
    async with queue_factory() as queue:
        job = _job("release", max_attempts=1)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())
        retry_at = 4_102_444_800.0

        assert await queue.release(first, retry_at=retry_at)
        assert await queue.release(first, retry_at=retry_at) is False
        assert await queue.size() == 1
        assert await queue.claim() is None
        assert list(await queue.dead_letters()) == []


@pytest.mark.asyncio
async def test_release_immediately_reclaims_with_same_attempt(
    queue_factory: QueueFactory,
) -> None:
    """Обычный release делает Job готовым немедленно, сохраняя номер попытки."""
    async with queue_factory() as queue:
        job = _job("release-now", max_attempts=1)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())

        assert await queue.release(first)
        second = _require_claim(await queue.claim())
        assert second.job == job
        assert second.attempt == first.attempt == 1
        assert second.last_error is None
        assert second.lease.token != first.lease.token
        assert await queue.ack(first) is False
        assert await queue.ack(second) is True
        assert list(await queue.dead_letters()) == []


@pytest.mark.asyncio
async def test_terminal_nack_sanitizes_error_and_emits_dead_letter(
    queue_factory: QueueFactory,
) -> None:
    """Последняя попытка создаёт DeadLetter с bounded safe_error и меткой времени."""
    async with queue_factory() as queue:
        job = _job("dead", max_attempts=1, dedup_key="dead-key")
        assert await queue.enqueue(job)
        claim = _require_claim(await queue.claim())
        raw = " \x00fatal\n\tfailure " + "x" * 2100
        started = time.time() - 10.0

        assert await queue.nack(claim, raw)
        assert await queue.size() == 0
        assert await queue.claim() is None
        letters = list(await queue.dead_letters())
        assert len(letters) == 1
        dead = letters[0]
        assert dead.job == job
        assert dead.attempts == 1
        assert dead.last_error == safe_error(raw)
        assert len(dead.last_error or "") <= 2048
        assert dead.failed_at > started
        assert await queue.ack(claim) is False


@pytest.mark.asyncio
async def test_max_attempts_allows_exactly_n_handler_attempts(
    queue_factory: QueueFactory,
) -> None:
    """Job с max_attempts=N получает ровно N claim и затем dead-letter."""
    async with queue_factory() as queue:
        job = _job("attempts", max_attempts=3)
        assert await queue.enqueue(job)
        for attempt in (1, 2, 3):
            claim = _require_claim(await queue.claim())
            assert claim.attempt == attempt
            assert await queue.nack(claim, f"failure-{attempt}")
        assert await queue.claim() is None
        dead = list(await queue.dead_letters())
        assert len(dead) == 1
        assert dead[0].attempts == 3
        assert dead[0].last_error == "failure-3"


@pytest.mark.asyncio
async def test_max_pending_counts_processing_and_raises_queue_full(
    queue_factory: QueueFactory,
) -> None:
    """Ёмкость учитывает processing, а QueueFullError не создаёт новую запись."""
    async with queue_factory(max_pending=1) as queue:
        first_job = _job("capacity-first")
        assert await queue.enqueue(first_job)
        claim = _require_claim(await queue.claim())
        with pytest.raises(QueueFullError):
            await queue.enqueue(_job("capacity-second"))
        assert await queue.size() == 1

        assert await queue.ack(claim)
        assert await queue.enqueue(_job("capacity-second"))
        assert await queue.size() == 1


@pytest.mark.parametrize(
    ("ttl_option", "value"),
    [("lease_ttl", 0.0), ("lease_ttl", -1.0), ("dedup_ttl", 0.0), ("max_pending", 0)],
)
def test_invalid_queue_time_and_capacity_options(
    tmp_path: Path, ttl_option: str, value: float
) -> None:
    """Невалидные TTL и ёмкость отклоняются до создания подключения к БД."""
    with pytest.raises(ValueError):
        InMemoryTaskQueue(**{ttl_option: value})
    with pytest.raises(ValueError):
        PersistentTaskQueue(tmp_path / "invalid.db", **{ttl_option: value})


@pytest.mark.asyncio
async def test_heartbeat_extends_ownership_past_original_expiry(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heartbeat текущего токена продлевает lease и сохраняет право на ack."""
    now = 20_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    async with queue_factory(lease_ttl=5.0) as queue:
        assert await queue.enqueue(_job("heartbeat"))
        first = _require_claim(await queue.claim())
        original_expiry = first.lease.expires_at

        now = original_expiry - 1.0
        assert await queue.heartbeat(first)
        now = original_expiry + 1.0
        assert await queue.heartbeat(first)
        assert first.lease.expires_at == original_expiry
        assert await queue.heartbeat(first)
        assert await queue.ack(first)


@pytest.mark.asyncio
async def test_foreign_and_expired_tokens_cannot_mutate_job(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fencing запрещает heartbeat/ack/nack/release чужим или просроченным токеном."""
    now = 30_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    async with queue_factory(lease_ttl=5.0) as queue:
        assert await queue.enqueue(_job("fencing"))
        claim = _require_claim(await queue.claim())
        forged = replace(
            claim,
            lease=Lease(token="foreign", expires_at=claim.lease.expires_at + 100.0),
        )
        for operation in (
            queue.heartbeat(forged),
            queue.ack(forged),
            queue.nack(forged, "foreign"),
            queue.release(forged),
        ):
            assert await operation is False
        assert await queue.size() == 1

        now = claim.lease.expires_at
        assert await queue.heartbeat(claim) is False
        assert await queue.ack(claim) is False
        assert await queue.nack(claim, "late") is False
        assert await queue.release(claim) is False
        assert list(await queue.dead_letters()) == []


@pytest.mark.asyncio
async def test_expired_lease_reclaim_is_at_least_once_and_fences_old_owner(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Истёкший lease возвращает тот же Job новым токеном; старый владелец отсечён."""
    now = 40_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    async with queue_factory(lease_ttl=5.0) as queue:
        job = _job("reclaim", max_attempts=3)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())

        now = first.lease.expires_at
        second = _require_claim(await queue.claim())
        assert second.job == job
        assert second.attempt == 2
        assert second.last_error == "lease истёк"
        assert second.lease.token != first.lease.token
        assert await queue.ack(first) is False
        assert await queue.nack(first, "stale") is False
        assert await queue.release(first) is False
        assert await queue.heartbeat(first) is False
        assert await queue.ack(second) is True


@pytest.mark.asyncio
async def test_expired_lease_consumes_attempt_and_can_dead_letter(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Каждое восстановление просроченного lease учитывается как попытка."""
    now = 50_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    async with queue_factory(lease_ttl=5.0) as queue:
        job = _job("expired-dead", max_attempts=2)
        assert await queue.enqueue(job)
        first = _require_claim(await queue.claim())
        now = first.lease.expires_at
        second = _require_claim(await queue.claim())
        assert second.attempt == 2

        now = second.lease.expires_at
        assert await queue.claim() is None
        assert await queue.size() == 0
        dead = list(await queue.dead_letters())
        assert len(dead) == 1
        assert dead[0].job == job
        assert dead[0].attempts == 2
        assert dead[0].last_error == "lease истёк"
        assert await queue.ack(second) is False


@pytest.mark.asyncio
async def test_dedup_ttl_expires_after_ack_and_dead_letter(
    queue_factory: QueueFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dedup живёт TTL после ack/dead и не блокирует новый Job после истечения."""
    now = 60_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    for terminal in ("ack", "dead"):
        now = 60_000.0
        async with queue_factory(dedup_ttl=10.0) as queue:
            original = _job(f"original-{terminal}", dedup_key=f"shared-{terminal}", max_attempts=1)
            assert await queue.enqueue(original)
            assert await queue.enqueue(replace(original, job_id=f"active-{terminal}")) is False
            claim = _require_claim(await queue.claim())
            if terminal == "ack":
                assert await queue.ack(claim)
            else:
                assert await queue.nack(claim, "dead", retry_at=now + 1000.0)

            assert await queue.enqueue(replace(original, job_id=f"terminal-{terminal}")) is False
            now += 10.01
            replacement = replace(original, job_id=f"replacement-{terminal}")
            assert await queue.enqueue(replacement)
            reclaimed = _require_claim(await queue.claim())
            assert reclaimed.job == replacement
            assert reclaimed.attempt == 1
            assert await queue.ack(reclaimed)


@pytest.mark.asyncio
async def test_in_memory_snapshot_payload_is_immutable() -> None:
    """Изменение исходного payload не меняет сохранённый и выданный Job InMemory."""
    queue = InMemoryTaskQueue(enable_metrics=False)
    payload = {"nested": {"items": [1, 2]}}
    job = _job("snapshot", payload=payload)
    assert await queue.enqueue(job)

    payload["nested"]["items"].append(3)
    first = _require_claim(await queue.claim())
    assert first.job.payload == {"nested": {"items": [1, 2]}}

    first.job.payload["nested"]["items"].append(4)
    assert await queue.release(first)
    second = _require_claim(await queue.claim())
    assert second.job.payload == {"nested": {"items": [1, 2]}}
    assert await queue.ack(second)


@pytest.mark.asyncio
async def test_in_memory_concurrent_enqueue_and_claim_are_atomic() -> None:
    """Параллельные enqueue/claim InMemory не теряют и не выдают Job дважды."""
    queue = InMemoryTaskQueue(enable_metrics=False, max_pending=100)
    jobs = [_job(f"memory-{index}") for index in range(30)]

    async def produce_and_claim() -> tuple[list[ClaimedJob[Any]], int]:
        added = await asyncio.gather(*(queue.enqueue(job) for job in jobs))
        results = await asyncio.gather(*(queue.claim() for _ in range(60)))
        claims = [claim for claim in results if claim is not None]
        return claims, sum(added)

    batches = await asyncio.gather(*(produce_and_claim() for _ in range(4)))
    claims = [claim for batch, _ in batches for claim in batch]
    assert sum(added for _, added in batches) == len(jobs)
    ids = [claim.job.job_id for claim in claims]
    assert len(ids) == len(set(ids)) == len(jobs)
    assert set(ids) == {job.job_id for job in jobs}
    assert all(await asyncio.gather(*(queue.ack(claim) for claim in claims)))


@pytest.mark.asyncio
async def test_persistent_concurrent_enqueue_and_claim_across_instances(
    tmp_path: Path,
) -> None:
    """Два SQLite-экземпляра атомарно дедуплицируют enqueue и распределяют claim."""
    db_path = tmp_path / "shared.db"
    async with (
        _persistent_queue(db_path, max_pending=50) as first,
        _persistent_queue(db_path, max_pending=50) as second,
    ):
        jobs = [_job(f"shared-{index}", dedup_key=f"shared-key-{index}") for index in range(25)]
        added = await asyncio.gather(
            *((first if index % 2 else second).enqueue(job) for index, job in enumerate(jobs))
        )
        assert sum(added) == len(jobs)
        assert await first.size() == len(jobs)

        results = await asyncio.gather(*(queue.claim() for queue in [first, second] * len(jobs)))
        claims = [claim for claim in results if claim is not None]
        ids = [claim.job.job_id for claim in claims]
        assert len(ids) == len(set(ids)) == len(jobs)
        assert set(ids) == {job.job_id for job in jobs}
        assert all(claim.attempt == 1 for claim in claims)
        assert await asyncio.gather(
            *(
                first.ack(claim) if index % 2 else second.ack(claim)
                for index, claim in enumerate(claims)
            )
        )
        assert await first.size() == 0
        assert await second.size() == 0


def test_persistent_claim_is_atomic_across_os_threads(tmp_path: Path) -> None:
    """BEGIN IMMEDIATE/CAS не выдают один Job двум независимым SQLite-соединениям."""
    db_path = tmp_path / "threads.db"
    queues = [PersistentTaskQueue(db_path, enable_metrics=False) for _ in range(4)]
    barrier = threading.Barrier(len(queues))

    def claim_one(queue: PersistentTaskQueue) -> str | None:
        barrier.wait(timeout=5.0)
        claim = asyncio.run(queue.claim())
        return claim.job.job_id if claim is not None else None

    try:
        assert asyncio.run(queues[0].enqueue(_job("threaded")))
        with ThreadPoolExecutor(max_workers=len(queues)) as executor:
            ids = list(executor.map(claim_one, queues))
        assert [job_id for job_id in ids if job_id is not None] == ["threaded"]
    finally:
        for queue in queues:
            asyncio.run(queue.close())


@pytest.mark.asyncio
async def test_persistent_reopen_recovers_expired_processing_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Processing переживает reopen, истёкший lease возвращается с новым токеном."""
    now = 70_000.0
    monkeypatch.setattr("browser_stealth.concurrency.queues.time.time", lambda: now)
    db_path = tmp_path / "reopen.db"
    async with _persistent_queue(db_path, lease_ttl=5.0) as first:
        job = _job("reopen", max_attempts=2)
        assert await first.enqueue(job)
        original = _require_claim(await first.claim())

    now = original.lease.expires_at
    async with _persistent_queue(db_path, lease_ttl=5.0) as reopened:
        assert await reopened.size() == 1
        recovered = _require_claim(await reopened.claim())
        assert recovered.job == job
        assert recovered.attempt == 2
        assert recovered.last_error == "lease истёк"
        assert recovered.lease.token != original.lease.token
        assert await reopened.ack(original) is False
        assert await reopened.ack(recovered)


@pytest.mark.asyncio
async def test_persistent_reinitialization_is_idempotent(tmp_path: Path) -> None:
    """Повторная инициализация сохраняет Job, dedup, lease и user_version=2."""
    db_path = tmp_path / "idempotent.db"
    async with _persistent_queue(db_path, lease_ttl=30.0) as first:
        job = _job("idempotent", dedup_key="idempotent-key")
        assert await first.enqueue(job)
        claim = _require_claim(await first.claim())

    async with _persistent_queue(db_path, lease_ttl=30.0) as second:
        assert await second.size() == 1
        assert await second.enqueue(replace(job, job_id="duplicate")) is False
        assert await second.ack(claim)
        assert await second.size() == 0

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"jobs", "dedup"} <= tables


def _create_exact_legacy_schema(db_path: Path) -> None:
    """Создаёт точную tasks/seen-схему из предыдущей версии PersistentTaskQueue."""
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE seen (
                dedup_key TEXT PRIMARY KEY
            );
            CREATE TABLE tasks (
                task_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                priority INT NOT NULL,
                payload_json TEXT NOT NULL,
                attempts INT NOT NULL,
                max_attempts INT NOT NULL,
                dedup_key TEXT NOT NULL,
                created_at REAL NOT NULL,
                last_error TEXT,
                status TEXT NOT NULL
            );
            """
        )


@pytest.mark.asyncio
async def test_sqlite_migrates_exact_legacy_schema_and_preserves_old_tables(
    tmp_path: Path,
) -> None:
    """user_version=2 мигрирует tasks/seen, не удаляя их и преобразуя статусы."""
    db_path = tmp_path / "legacy.db"
    _create_exact_legacy_schema(db_path)
    created_at = 80_000.0
    legacy_rows = [
        ("pending", "pending", "https://legacy.test/pending", {"n": 1}, 0, 3, "pending-key", None),
        (
            "processing",
            "processing",
            "https://legacy.test/processing",
            {"n": 2},
            1,
            3,
            "processing-key",
            "old",
        ),
        ("failed", "failed", "https://legacy.test/failed", {"n": 3}, 2, 3, "failed-key", "boom"),
        (
            "completed",
            "completed",
            "https://legacy.test/completed",
            {"n": 4},
            1,
            3,
            "completed-key",
            None,
        ),
    ]
    with sqlite3.connect(db_path) as connection:
        connection.executemany(
            """
            INSERT INTO tasks (
                task_id, url, priority, payload_json, attempts, max_attempts,
                dedup_key, created_at, last_error, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    f"legacy-{job_id}",
                    url,
                    index,
                    json.dumps(payload, ensure_ascii=False),
                    attempts,
                    max_attempts,
                    dedup_key,
                    created_at + index,
                    error,
                    status,
                )
                for index, (
                    job_id,
                    status,
                    url,
                    payload,
                    attempts,
                    max_attempts,
                    dedup_key,
                    error,
                ) in enumerate(legacy_rows)
            ],
        )
        connection.executemany(
            "INSERT INTO seen (dedup_key) VALUES (?)",
            [(f"legacy-{job_id}",) for job_id, *_ in legacy_rows] + [("seen-only",)],
        )

    async with _persistent_queue(db_path) as queue:
        with sqlite3.connect(db_path) as connection:
            statuses = dict(connection.execute("SELECT job_id, status FROM jobs").fetchall())
            assert statuses["legacy-processing"] == "pending"
            assert statuses["legacy-failed"] == "dead"
            assert statuses["legacy-completed"] == "completed"
        assert await queue.size() == 2
        pending = _require_claim(await queue.claim())
        recovered = _require_claim(await queue.claim())
        claims = [pending, recovered]
        assert {claim.job.job_id for claim in claims} == {
            "legacy-pending",
            "legacy-processing",
        }
        recovered = next(claim for claim in claims if claim.job.job_id == "legacy-processing")
        assert recovered.job.payload == {
            "kind": "scraping_task",
            "url": "https://legacy.test/processing",
            "payload": {"n": 2},
            "attempts": 1,
            "last_error": "old",
        }
        assert recovered.attempt == 2
        assert recovered.last_error == "old"
        for claim in claims:
            assert await queue.ack(claim)

        dead = list(await queue.dead_letters())
        assert len(dead) == 1
        assert dead[0].job.job_id == "legacy-failed"
        assert dead[0].attempts == 2
        assert dead[0].last_error == "boom"
        assert await queue.enqueue(_job("seen-only-duplicate", dedup_key="seen-only")) is False

        with sqlite3.connect(db_path) as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert {"tasks", "seen", "jobs", "dedup"} <= tables
            assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 4
            assert connection.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 5
            statuses = dict(connection.execute("SELECT job_id, status FROM jobs").fetchall())
            assert statuses["legacy-processing"] == "completed"
            assert statuses["legacy-failed"] == "dead"
