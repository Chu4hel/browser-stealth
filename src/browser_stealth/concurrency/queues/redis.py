"""Распределённая атомарная очередь задач на Redis."""

from __future__ import annotations

import uuid
from typing import Any

from browser_stealth.exceptions import OptionalDependencyError

from ..base import BaseTaskQueue, JobQueue, QueueFullError
from ..metrics import QueueMetricsCollector
from ..models import (
    ClaimedJob,
    DeadLetter,
    Job,
    Lease,
    decode_job,
    encode_job,
    safe_error,
)
from ._legacy import LegacyQueueAdapter, _validate_options

_REDIS_ENQUEUE = """
local now = redis.call('TIME')
local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
local expires = redis.call('ZSCORE', KEYS[8], ARGV[3])
if expires and tonumber(expires) <= now_s then
    redis.call('HDEL', KEYS[7], ARGV[3])
    redis.call('ZREM', KEYS[8], ARGV[3])
end
if redis.call('HEXISTS', KEYS[7], ARGV[3]) == 1 then return 0 end
if redis.call('EXISTS', KEYS[4] .. ARGV[2]) == 1 then
    return redis.error_reply('DUPLICATE_JOB')
end
for _, id in ipairs(redis.call('ZRANGE', KEYS[6], 0, -1)) do
    local status = redis.call('HGET', KEYS[4] .. id, 'status')
    if not status or (status ~= 'pending' and status ~= 'processing') then
        redis.call('ZREM', KEYS[6], id)
    end
end
local limit = tonumber(ARGV[4])
if limit >= 0 and redis.call('ZCARD', KEYS[6]) >= limit then
    return redis.error_reply('QUEUE_FULL')
end
local decoded = cjson.decode(ARGV[1])
local member = string.format('%.6f', now_s) .. ':' .. string.format('%.6f', decoded['created_at']) .. ':' .. ARGV[2]
redis.call('HSET', KEYS[4] .. ARGV[2],
    'job', ARGV[1], 'attempts', 0, 'status', 'pending', 'retry_at', now_s,
    'last_error', '', 'token', '', 'lease_expires_at', 0, 'finished_at', 0)
redis.call('HSET', KEYS[7], ARGV[3], ARGV[2])
redis.call('ZADD', KEYS[6], now_s, ARGV[2])
redis.call('ZADD', KEYS[1], -tonumber(decoded['priority']), member)
return 1
"""

_REDIS_RECOVERY = """
local function recover(keys, error_message, dedup_ttl)
    local now = redis.call('TIME')
    local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
    local expired = redis.call('ZRANGEBYSCORE', keys[3], '-inf', now_s)
    for _, id in ipairs(expired) do
        local key = keys[4] .. id
        if redis.call('HGET', key, 'status') == 'processing' then
            local attempts = redis.call('HINCRBY', key, 'attempts', 1)
            local decoded = cjson.decode(redis.call('HGET', key, 'job'))
            redis.call('HSET', key, 'last_error', error_message, 'token', '', 'lease_expires_at', 0)
            if attempts >= tonumber(decoded['max_attempts']) then
                redis.call('HSET', key, 'status', 'dead', 'finished_at', now_s)
                redis.call('ZREM', keys[3], id)
                redis.call('ZREM', keys[6], id)
                redis.call('ZADD', keys[5], now_s, id)
                redis.call('HSET', keys[7], decoded['dedup_key'], id)
                redis.call('ZADD', keys[8], now_s + tonumber(dedup_ttl), decoded['dedup_key'])
            else
                redis.call('HSET', key, 'status', 'pending', 'retry_at', now_s)
                redis.call('ZREM', keys[3], id)
                redis.call('ZADD', keys[2], now_s, id)
            end
        else
            redis.call('ZREM', keys[3], id)
        end
    end
    for _, id in ipairs(redis.call('ZRANGE', keys[6], 0, -1)) do
        local status = redis.call('HGET', keys[4] .. id, 'status')
        if not status or (status ~= 'pending' and status ~= 'processing') then
            redis.call('ZREM', keys[6], id)
        end
    end
    return now_s
end
"""

_REDIS_CLAIM = (
    _REDIS_RECOVERY
    + """
local now_s = recover(KEYS, ARGV[1], ARGV[2])
for _, id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', now_s)) do
    local key = KEYS[4] .. id
    if redis.call('HGET', key, 'status') == 'pending' then
        local decoded = cjson.decode(redis.call('HGET', key, 'job'))
        local retry_at = tonumber(redis.call('HGET', key, 'retry_at'))
        local member = string.format('%.6f', retry_at) .. ':' .. string.format('%.6f', decoded['created_at']) .. ':' .. id
        redis.call('ZREM', KEYS[2], id)
        redis.call('ZADD', KEYS[1], -tonumber(decoded['priority']), member)
    else
        redis.call('ZREM', KEYS[2], id)
    end
end
while true do
    local item = redis.call('ZPOPMIN', KEYS[1])
    if #item == 0 then return nil end
    local id = string.match(item[1], '^[^:]+:[^:]+:(.*)$')
    local key = KEYS[4] .. id
    local status = redis.call('HGET', key, 'status')
    local retry_at = tonumber(redis.call('HGET', key, 'retry_at'))
    if status == 'pending' and retry_at and retry_at <= now_s then
        local token = ARGV[3]
        local expires = now_s + tonumber(ARGV[4])
        redis.call('HSET', key, 'status', 'processing', 'token', token, 'lease_expires_at', expires)
        redis.call('ZADD', KEYS[3], expires, id)
        return {
            redis.call('HGET', key, 'job'), id, token, expires,
            redis.call('HGET', key, 'last_error'),
            tonumber(redis.call('HGET', key, 'attempts')) + 1
        }
    elseif status == 'pending' then
        redis.call('ZADD', KEYS[2], retry_at or now_s, id)
    else
        redis.call('ZREM', KEYS[6], id)
    end
end
"""
)

_REDIS_FINISH = """
local key = KEYS[4] .. ARGV[1]
local now = redis.call('TIME')
local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
if redis.call('HGET', key, 'status') ~= 'processing'
    or redis.call('HGET', key, 'token') ~= ARGV[2]
    or tonumber(redis.call('HGET', key, 'lease_expires_at')) <= now_s then
    return 0
end
local action = ARGV[3]
local decoded = cjson.decode(redis.call('HGET', key, 'job'))
local retry_at = tonumber(ARGV[6]) or now_s
local retryable = ARGV[7] ~= '0'
if action == 'ack' then
    redis.call('HSET', key, 'status', 'completed', 'finished_at', now_s, 'token', '', 'lease_expires_at', 0)
    redis.call('ZREM', KEYS[3], ARGV[1])
    redis.call('ZREM', KEYS[6], ARGV[1])
    redis.call('HSET', KEYS[7], decoded['dedup_key'], ARGV[1])
    redis.call('ZADD', KEYS[8], now_s + tonumber(ARGV[4]), decoded['dedup_key'])
elseif action == 'nack' then
    local attempts = redis.call('HINCRBY', key, 'attempts', 1)
    redis.call('HSET', key, 'last_error', ARGV[5], 'token', '', 'lease_expires_at', 0)
    redis.call('ZREM', KEYS[3], ARGV[1])
    if (not retryable) or attempts >= tonumber(decoded['max_attempts']) then
        redis.call('HSET', key, 'status', 'dead', 'finished_at', now_s)
        redis.call('ZREM', KEYS[6], ARGV[1])
        redis.call('ZADD', KEYS[5], now_s, ARGV[1])
        redis.call('HSET', KEYS[7], decoded['dedup_key'], ARGV[1])
        redis.call('ZADD', KEYS[8], now_s + tonumber(ARGV[4]), decoded['dedup_key'])
    else
        redis.call('HSET', key, 'status', 'pending', 'retry_at', retry_at)
        redis.call('ZADD', KEYS[2], retry_at, ARGV[1])
    end
elseif action == 'release' then
    redis.call('HSET', key, 'status', 'pending', 'retry_at', retry_at, 'token', '', 'lease_expires_at', 0)
    redis.call('ZREM', KEYS[3], ARGV[1])
    redis.call('ZADD', KEYS[2], retry_at, ARGV[1])
else
    return redis.error_reply('INVALID_ACTION')
end
return 1
"""

_REDIS_HEARTBEAT = """
local key = KEYS[4] .. ARGV[1]
local now = redis.call('TIME')
local now_s = tonumber(now[1]) + tonumber(now[2]) / 1000000
if redis.call('HGET', key, 'status') ~= 'processing'
    or redis.call('HGET', key, 'token') ~= ARGV[2]
    or tonumber(redis.call('HGET', key, 'lease_expires_at')) <= now_s then
    return 0
end
local expires = now_s + tonumber(ARGV[3])
redis.call('HSET', key, 'lease_expires_at', expires)
redis.call('ZADD', KEYS[3], expires, ARGV[1])
return 1
"""

_REDIS_SIZE = (
    _REDIS_RECOVERY
    + """
recover(KEYS, ARGV[1], ARGV[2])
return redis.call('ZCARD', KEYS[6])
"""
)

_REDIS_CLEAR = """
local cursor = '0'
repeat
    local result = redis.call('SCAN', cursor, 'MATCH', ARGV[1], 'COUNT', 100)
    for _, key in ipairs(result[2]) do
        redis.call('DEL', key)
    end
    cursor = result[1]
until cursor == '0'
return 1
"""


class RedisTaskQueue(LegacyQueueAdapter[Any], JobQueue[Any], BaseTaskQueue):
    """Распределённая атомарная очередь на Redis."""

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379/0",
        queue_name: str = "scraping_queue",
        enable_metrics: bool = True,
        *,
        lease_ttl: float = 30.0,
        dedup_ttl: float = 3600.0,
        max_pending: int | None = 1000,
        redis_client: Any = None,
    ) -> None:
        _validate_options(lease_ttl, dedup_ttl, max_pending)
        if not queue_name or any(char in queue_name for char in "{}*?[]\\"):
            raise ValueError("queue_name содержит недопустимые символы")
        super().__init__()
        if redis_client is None:
            try:
                import redis.asyncio as redis_async
            except ImportError:
                raise OptionalDependencyError(
                    "Библиотека redis не установлена.",
                    dependency="redis",
                    hint="Установите её с помощью 'pip install \"browser-stealth[redis]\"'.",
                )
            redis_client = redis_async.from_url(redis_url)
        self._client = redis_client
        self.redis_url = redis_url
        self.queue_name = queue_name
        self._lease_ttl = lease_ttl
        self._dedup_ttl = dedup_ttl
        self._max_pending = max_pending
        self._prefix = f"browser_stealth:{{{queue_name}}}:"
        self._keys = [
            self._prefix + name
            for name in (
                "ready",
                "delayed",
                "processing",
                "job:",
                "dead",
                "jobs",
                "dedup",
                "dedup_ttl",
            )
        ]
        self._enqueue_script = redis_client.register_script(_REDIS_ENQUEUE)
        self._claim_script = redis_client.register_script(_REDIS_CLAIM)
        self._finish_script = redis_client.register_script(_REDIS_FINISH)
        self._heartbeat_script = redis_client.register_script(_REDIS_HEARTBEAT)
        self._size_script = redis_client.register_script(_REDIS_SIZE)
        self._clear_script = redis_client.register_script(_REDIS_CLEAR)
        self.metrics = QueueMetricsCollector(
            queue_name=queue_name, queue_type="redis", enabled=enable_metrics
        )

    @property
    def lease_ttl(self) -> float:
        """Срок lease в секундах."""
        return self._lease_ttl

    def _run_script(self, script: Any, args: list[str]) -> Any:
        return script(keys=self._keys, args=args)

    async def enqueue(self, job: Job[Any]) -> bool:
        """Добавляет задание в Redis-очередь.

        Args:
            job: Задание для постановки в очередь.

        Returns:
            True, если задание добавлено; False при дедупликации.

        Raises:
            QueueFullError: Если достигнут лимит активных заданий `_max_pending`.
            ValueError: Если задание с таким `job_id` уже существует.
        """
        raw = encode_job(job)
        try:
            result = await self._run_script(
                self._enqueue_script,
                [
                    raw,
                    job.job_id,
                    job.dedup_key,
                    "-1" if self._max_pending is None else str(self._max_pending),
                ],
            )
        except Exception as exc:
            message = str(exc)
            if "QUEUE_FULL" in message:
                raise QueueFullError("Очередь заполнена") from exc
            if "DUPLICATE_JOB" in message:
                raise ValueError("job_id уже существует") from exc
            raise
        added = bool(result)
        await self.size()
        return added

    async def _enqueue_legacy(self, job: Job[dict[str, Any]]) -> bool:
        return await self.enqueue(job)

    async def claim(self) -> ClaimedJob[Any] | None:
        """Атомарно захватывает готовое задание из Redis-очереди.

        Returns:
            Захваченное задание с lease и fencing-токеном или None, если готовых нет.
        """
        token = str(uuid.uuid4())
        result = await self._run_script(
            self._claim_script,
            [
                "lease истёк",
                str(self._dedup_ttl),
                token,
                str(self._lease_ttl),
            ],
        )
        if not result:
            await self.size()
            return None
        raw, _job_id, returned_token, expires, last_error, attempt = result
        claim = ClaimedJob(
            job=decode_job(_text(raw)),
            attempt=int(attempt),
            lease=Lease(_text(returned_token), float(expires)),
            last_error=_text(last_error) or None,
        )
        await self.size()
        return claim

    async def _claim_legacy(self) -> ClaimedJob[Any] | None:
        return await self.claim()

    async def heartbeat(self, claim: ClaimedJob[Any]) -> bool:
        """Продлевает lease активного захвата в Redis.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если lease продлён; False при несовпадении токена или истечении lease.
        """
        result = await self._run_script(
            self._heartbeat_script,
            [claim.job.job_id, claim.lease.token, str(self._lease_ttl)],
        )
        return bool(result)

    async def ack(self, claim: ClaimedJob[Any]) -> bool:
        """Подтверждает успешное выполнение задания в Redis.

        Args:
            claim: Активный захват задания.

        Returns:
            True, если задание завершено; False при устаревшем fencing-токене.
        """
        return await self._finish(claim, "ack")

    async def _ack_legacy(self, claim: ClaimedJob[Any]) -> bool:
        return await self.ack(claim)

    async def nack(
        self,
        claim: ClaimedJob[Any],
        error: str,
        retry_at: float | None = None,
        *,
        retryable: bool = True,
    ) -> bool:
        """Регистрирует ошибку выполнения и планирует retry или dead-letter в Redis.

        Args:
            claim: Активный захват задания.
            error: Текст сообщения об ошибке.
            retry_at: Unix-время следующей попытки; None — немедленно.
            retryable: Разрешён ли повтор; при False задание сразу уходит в dead-letter.

        Returns:
            True, если состояние задания обновлено; False при несовпадении токена.
        """
        return await self._finish(
            claim,
            "nack",
            safe_error(error),
            retry_at,
            retryable=retryable,
        )

    async def _nack_legacy(self, claim: ClaimedJob[Any], error: str) -> bool:
        return await self.nack(claim, error)

    async def release(self, claim: ClaimedJob[Any], retry_at: float | None = None) -> bool:
        """Освобождает lease в Redis без расходования попытки.

        Args:
            claim: Активный захват задания.
            retry_at: Unix-время возврата в готовность; None — немедленно.

        Returns:
            True, если lease освобождён; False при несовпадении токена.
        """
        return await self._finish(claim, "release", retry_at=retry_at)

    async def _finish(
        self,
        claim: ClaimedJob[Any],
        action: str,
        error: str = "",
        retry_at: float | None = None,
        retryable: bool = True,
    ) -> bool:
        result = await self._run_script(
            self._finish_script,
            [
                claim.job.job_id,
                claim.lease.token,
                action,
                str(self._dedup_ttl),
                error,
                "" if retry_at is None else str(retry_at),
                "1" if retryable else "0",
            ],
        )
        finished = bool(result)
        await self.size()
        return finished

    async def size(self) -> int:
        """Возвращает число незавершённых заданий в Redis.

        Returns:
            Количество заданий в ожидании или обработке.
        """
        active = await self._run_script(
            self._size_script,
            ["lease истёк", str(self._dedup_ttl)],
        )
        size = int(active)
        self.metrics.set_pending_size(size)
        return size

    async def dead_letters(self, limit: int = 100) -> list[DeadLetter[Any]]:
        """Возвращает терминально не выполненные задания из Redis.

        Args:
            limit: Максимальное число возвращаемых записей.

        Returns:
            Список записей dead-letter.
        """
        if limit <= 0:
            return []
        ids = await self._client.zrange(self._keys[4], 0, limit - 1)
        result: list[DeadLetter[Any]] = []
        for job_id in ids:
            raw = await self._client.hget(self._keys[3] + _text(job_id), "job")
            if raw is None:
                continue
            data = await self._client.hgetall(self._keys[3] + _text(job_id))
            job = decode_job(_text(raw))
            result.append(
                DeadLetter(
                    job=job,
                    attempts=int(_text(data.get(b"attempts", data.get("attempts"))) or 0),
                    last_error=_text(data.get(b"last_error", data.get("last_error"))) or None,
                    failed_at=float(
                        _text(data.get(b"finished_at", data.get("finished_at"))) or 0.0
                    ),
                )
            )
        return result

    async def clear(self) -> None:
        """Очищает ключи очереди в Redis, legacy-захваты и метрики."""
        await self._run_script(self._clear_script, [self._prefix + "*"])
        self._legacy_claims.clear()
        self.metrics.set_pending_size(0)

    async def close(self) -> None:
        """Закрывает клиентское соединение Redis при наличии `aclose`."""
        close = getattr(self._client, "aclose", None)
        if close is not None:
            await close()


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)
