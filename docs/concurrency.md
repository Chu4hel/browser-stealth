# Конкурентность и пулы (concurrency)

Модуль `browser_stealth.concurrency` предоставляет durable-очереди заданий,
пул воркеров, пул браузерных процессов и сессионных вкладок, ограничитель
частоты запросов и фоновый reaper простаивающих браузеров.

## 1. Контракт JobQueue

`JobQueue[T]` — общий интерфейс для произвольных JSON-совместимых заданий.
Встроенные очереди реализуют его одновременно со старым `BaseTaskQueue`.

| Модель | Назначение |
|---|---|
| `Job[T]` | Неизменяемое задание: `payload`, `job_id`, `priority`, `dedup_key`, `max_attempts`, `created_at` |
| `Lease` | Непрозрачный fencing-токен и срок владения заданием |
| `ClaimedJob[T]` | Задание, номер попытки, lease и последняя безопасная ошибка |
| `DeadLetter[T]` | Терминально не выполненное задание, число попыток, ошибка и время отказа |

Гарантия доставки — **at-least-once**, а не exactly-once. После падения воркера
задание может быть обработано повторно, поэтому handler обязан быть
идемпотентным. Fencing-токен запрещает устаревшему владельцу изменить состояние
очереди, но не отменяет уже выполненные внешние побочные эффекты.

Основные методы:

- `enqueue(job)` добавляет задание; `False` означает только дедупликацию;
- `claim()` атомарно захватывает готовое задание;
- `heartbeat(claim)` продлевает lease текущего владельца;
- `ack(claim)` завершает задание при совпадении токена и непросроченного lease;
- `nack(claim, error, retry_at)` планирует retry или создаёт dead-letter;
- `release(claim, retry_at)` возвращает задание без расходования попытки;
- `size()` считает pending, processing и отложенные retry;
- `dead_letters(limit)` возвращает терминальные отказы;
- `clear()` удаляет задания, dead-letter и dedup-историю.

Номер попытки начинается с 1. Истечение lease расходует попытку и возвращает
задание с новым токеном. Ошибка очищается от control characters и traceback,
сжимается в одну строку и ограничивается 2048 символами.

Общие настройки бэкендов:

--8<-- "examples/concurrency_persistent_queue.py"

Dedup-ключ удерживается до terminal state (`completed` или `dead`), затем живёт
`dedup_ttl`. При переполнении `enqueue` выбрасывает `QueueFullError`.

### Ручной claim с heartbeat

Для долгой обработки heartbeat нужно вызывать периодически, примерно раз в
`lease_ttl / 3`. `WorkerPool` делает это автоматически.

--8<-- "examples/concurrency_claim.py"

При отмене обработчика используйте `release`, чтобы не расходовать попытку.
Не вызывайте `ack` повторно после успешного завершения: CAS отклонит устаревший
токен.

## 2. Бэкенды очередей

| Очередь | Хранение | Особенности |
|---|---|---|
| `InMemoryTaskQueue(name="default")` | память | Приоритеты, lease/recovery и TTL dedup; состояние теряется при перезапуске |
| `PersistentTaskQueue(db_path="scraping_queue.db")` | SQLite | WAL, атомарный claim/CAS, миграция старой схемы до `user_version=2` |
| `RedisTaskQueue(redis_url=..., queue_name="scraping_queue")` | Redis | Атомарные Lua-скрипты, canonical HASH и ZSET-индексы, подходит для нескольких consumers |

SQLite использует стандартную библиотеку `sqlite3`; синхронные операции
выполняются через `asyncio.to_thread`. Старые таблицы `tasks` и `seen` при
миграции сохраняются: `processing` возвращается в `pending`, `failed` — в
`dead`.

Для Redis установите optional extra:

```bash
uv add "browser-stealth[redis]"
```

Все ключи одной очереди находятся в одном Redis Cluster hash tag. Время lease
и retry берётся из Redis `TIME`. Live-тесты не входят в unit suite и запускаются
только при явно указанном адресе:

```bash
uv run pytest tests/integration -q --redis-url redis://127.0.0.1:6379/0
```

### Старый API ScrapingTask

Старые методы сохранены через адаптеры над claim API:

--8<-- "examples/concurrency_legacy_queue.py"

Адаптер регистрирует lease-токен в возвращённом `ScrapingTask`. Неизвестный или
устаревший токен не изменяет задачу. Legacy `pop()` сам не запускает heartbeat;
для долгой обработки используйте `WorkerPool` или новый `JobQueue` API.

## 3. Пул воркеров

`WorkerPool` забирает задания через `claim`, запускает heartbeat, вызывает
sync/async-обработчик и выполняет ACK/NACK/release. Ошибки повторяются с
ограниченным экспоненциальным backoff и джиттером.

--8<-- "examples/concurrency_worker_pool.py"

Для generic `Job` handler получает `Job`; для legacy `ScrapingTask` получает
`ScrapingTask`. `completed_count` увеличивается только при успешном ACK,
`failed_count` — при принятом NACK.

Sync handler выполняется через `asyncio.to_thread`. Отмена asyncio-task не
останавливает уже запущенный поток: lease будет освобождён, но внешняя работа
может продолжиться. Это ещё одна причина требовать идемпотентность.

## 4. Пул браузерных процессов

`BrowserProcessPool` — супервизор тяжёлых воркеров: по одному на ключ, с
LRU-вытеснением свободных воркеров и интеграцией с `IdleBrowserReaper`.

--8<-- "examples/concurrency_browser_pool.py"

Инвариант `живые + создаваемые + закрываемые <= max_parallel_workers`
соблюдается reservation слота до вызова фабрики. Параллельные запросы одного
ключа коалесцируются в одну фабрику. Занятый воркер не возвращается второму
потребителю и не вытесняется LRU.

По умолчанию допускается 32 ожидающих запроса. Следующий получает
`BulkheadLimitExceeded`; `max_waiting` настраивается, а `acquire_timeout`
ограничивает время ожидания. Отмена waiter не отменяет общую фабрику.
`close_all()` закрывает только свободные процессы; занятые остаются живыми до
явного `close_worker()`.

## 5. Пул сессионных вкладок

`SessionTabPool` удерживает вкладки по `session_id` с TTL и LRU-вытеснением:

--8<-- "examples/concurrency_tab_pool.py"

Метод `is_tab_alive` проверяет отзывчивость вкладки, `close_all_sessions` —
закрывает всё при завершении.

## 6. Ограничитель частоты

`DomainRateLimiter` ограничивает частоту и параллельность по домену:

--8<-- "examples/concurrency_rate_limiter.py"

Semaphore освобождается только после успешного `acquire`; отмена во время
ожидания не увеличивает capacity следующих запросов.

## 7. Reaper простоя

`IdleBrowserReaper` в фоне закрывает лишние воркеры после `idle_timeout_seconds`
и все воркеры после `scale_to_zero_seconds`. Используется внутри
`BrowserProcessPool`, но может подключаться отдельно:

--8<-- "examples/concurrency_idle_reaper.py"

`QueueMetricsCollector` собирает размер очереди, активных воркеров и длительность
обработки, если `enable_metrics=True`.
