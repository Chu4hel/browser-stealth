# Справочник API

Краткий справочник основных классов и модулей библиотеки `browser-stealth`.

---

## 1. Модуль `browser_stealth.antidetect`

| Имя | Описание |
|---|---|
| `AntidetectConfig` | Конфигурационный класс антидетекта (navigator, WebGL, Audio, Screen, Plugins) |
| `apply_antidetect_playwright` | Внедрение CDP-скриптов и настроек в Playwright Page / Context |
| `apply_antidetect_nodriver` | Применение антидетекта к вкладке Chromium через nodriver |
| `apply_antidetect_selenium` | Применение CDP-маскировки в Selenium WebDriver |
| `extract_clearance_cookies` | Извлечение cookies и User-Agent для авторизованных TLS-запросов |
| `get_browser_launch_args` | Набор обязательных аргументов командной строки Chromium для обхода детектов |
| `sanitize_browser_args` | Проверка и удаление неподдерживаемых флагов Chromium из списка аргументов |
| `find_unsupported_flags` | Диагностика: поиск опасных флагов Chromium без изменения списка |
| `raise_for_unsupported_flags` | Строгая валидация аргументов с выбросом `UnsupportedBrowserFlagError` |
| `FlagPolicy` | Политика обработки опасных флагов: `SANITIZE`, `ERROR`, `IGNORE` |

---

## 2. Модуль `browser_stealth.humanize`

| Имя | Описание |
|---|---|
| `WindMouseGenerator` | Физическая модель перемещения курсора (гравитация, шум ветра, замедление) |
| `BezierCurveGenerator` | Генератор кубических кривых Безье |
| `JitterDelayGenerator` | Генератор случайных задержек по Гауссову распределению |
| `KeyboardTypoGenerator` | Генератор клавиатурных опечаток и промахов по соседним клавишам |
| `BehavioralProfile` | Поведенческий профиль (скорость реакции, темп набора, агрессивность) |
| `click`, `async_click` | Клик по элементу или координатам с предварительным наведением |
| `type_text`, `async_type_text` | Печать текста с симуляцией опечаток и стиранием через Backspace |
| `estimate_typing_duration` | Оценка времени ввода в секундах для настройки внешних таймаутов |
| `scroll_to`, `async_scroll_to` | Плавная прокрутка страницы с переменной скоростью |
| `human_sleep`, `async_human_sleep` | Случайная пауза в заданном диапазоне |
| `async_touch_tap`, `async_touch_swipe` | Эмуляция мобильных тач-событий |
| `safe_dom_insert_text`, `async_safe_insert_text` | Вставка в controlled inputs React/Vue/Angular через нативный setter и InputEvent |
| `solve_cf_turnstile` | Поиск и решение интерактивного чекбокса Cloudflare Turnstile |

---

## 3. Модуль `browser_stealth.launchers`

| Имя | Описание |
|---|---|
| `launch_nodriver` | Фабрика запуска nodriver с санитайзингом профиля и флагами маскировки |
| `nodriver_session` | Асинхронный контекстный менеджер безопасной сессии nodriver |
| `discover_active_cdp_endpoint` | Поиск CDP-эндпоинта Chromium, уже использующего каталог профиля |
| `cleanup_duplicate_empty_tabs` | Закрытие лишних пустых вкладок с сохранением рабочей страницы |
| `discover_browser_executable` | Поиск установленного Chrome, Edge/EdgeCore, Yandex Browser или Brave |
| `resolve_profile_dir` | Разрешение профиля и перенаправление UNC-путей на локальный диск |
| `close_tab` | Безопасное закрытие вкладки nodriver с таймаутом |
| `launch_camoufox` | Запуск антидетект-браузера Camoufox (Firefox) |

---

## 4. Модуль `browser_stealth.profiles`

| Имя | Описание |
|---|---|
| `ProfileManager` | Менеджер постоянных директорий профилей |
| `BrowserProfile` | Модель профиля с метаданными и путями к хранилищу |
| `is_profile_locked` | Проверка наличия блокирующих lock-файлов в директории профиля |
| `sanitize_profile` | Полная очистка lock-файлов, кэша шейдеров и крэш-маркеров |
| `sanitize_profile_crash_state` | Сброс статуса `Crashed` в JSON-файлах Preferences браузера |

---

## 5. Модуль `browser_stealth.proxy`

| Имя | Описание |
|---|---|
| `parse_proxy` | Парсер различных строковых и словарных форматов прокси |
| `ProxyConfig` | Pydantic-модель конфигурации прокси |
| `SmartProxyResolver` | Активный анализатор протоколов (HTTP/SOCKS5) с дисковым кэшем |
| `ProxyPool` | Пул адресов прокси со стратегиями ротации |
| `AsyncProxyTunnel` | Локальный TCP-туннель для маршрутизации трафика |

---

## 6. Модуль `browser_stealth.fingerprint`

| Имя | Описание |
|---|---|
| `FingerprintSynthesizer` | Процедурный генератор непротиворечивых аппаратных профилей |
| `FingerprintProfile` | Структурированная модель цифровой личности |
| `BrowserForgeProvider` | Интеграция с ML-генератором `browserforge` |

---

## 7. Модуль `browser_stealth.inspect`

Read-only инспекция страницы для ИИ-агентов и отладки. Подробнее — [Инспекция страницы](inspection.md).

| Имя | Описание |
|---|---|
| `snapshot` | Компактный снимок страницы с безопасными defaults: значения полей скрыты, URL и распознанные секреты редактируются |
| `find` | Поиск по исходным значениям с редактированием возвращаемых описаний; поддерживает `redaction_policy` |
| `screenshot` | Снимок экрана (в том числе всей страницы) в файл или base64 |
| `frames` | Плоское дерево фреймов с `id`, `parent_id`, `url` и глубиной |
| `async_find_cascade` | Атомарный поиск по списку CSS-селекторов и текстовым маркерам |
| `audit_selectors` | Selector Doctor: отчёт `ok`/`fallback`/`missing` с latency |
| `collect_page_failure_context` | URL, заголовок, модалки, капча и архивный маркер при сбое |
| `capture_page_snapshot_mhtml` | Сырые байты MHTML-снимка без записи файла |
| `InspectionError` | Общее исключение чтения страницы (вкладка недоступна, CDP-ошибка, неверный ответ) |

---

## 8. Модуль `browser_stealth.redaction`

Общие helpers для secret-safe диагностики, снимков и артефактов.

| Имя | Описание |
|---|---|
| `RedactionPolicy` | Неизменяемая политика: `enabled`, `field_mode`, `sensitive_keys`, placeholders и `max_depth` |
| `redact` | Немутирующая рекурсивная обработка mapping/dict/list/tuple/BaseModel |
| `safe_url` | Удаление userinfo/fragment и маскирование чувствительных query-параметров |
| `safe_message` | Best-effort редактирование исключений, структур, URL, Authorization/Bearer, JWT и известных API-key форматов |

Режимы `field_mode`: `hidden` (по умолчанию), `redacted` (обычные значения видны)
и `all` (явный небезопасный доступ к значениям полей). `enabled=False` отключает
редактирование. Произвольный текст нельзя гарантированно очистить от секретов.

---

## 9. Модуль `browser_stealth.concurrency`

Очереди, пулы и ограничители нагрузки. Подробнее — [Конкурентность и пулы](concurrency.md).

| Имя | Описание |
|---|---|
| `ScrapingTask` | Dataclass legacy-задачи: URL, приоритет, payload, попытки, `dedup_key` |
| `Job`, `Lease`, `ClaimedJob`, `DeadLetter` | Generic-модели durable-очереди с lease и fencing-токеном |
| `JobQueue` | Атомарный контракт `enqueue`/`claim`/`heartbeat`/`ack`/`nack`/`release` с гарантией at-least-once |
| `QueueFullError` | Исключение при достижении `max_pending` |
| `BaseTaskQueue` | Legacy-интерфейс очереди (`push`/`pop`/`complete`/`fail`) |
| `InMemoryTaskQueue` | Приоритетная очередь в памяти с lease/recovery и TTL dedup |
| `PersistentTaskQueue` | Durable-очередь SQLite с атомарным claim/CAS и миграцией |
| `RedisTaskQueue` | Распределённая durable-очередь на Redis Lua/HASH/ZSET (extra `redis`) |
| `WorkerPool` | Пул воркеров с heartbeat, sync/async-обработчиком, backoff и fencing |
| `BrowserProcessPool` | Супервизор браузерных процессов с LRU, scale-to-zero и bounded backpressure |
| `SessionTabPool`, `TabSession` | Пул сессионных вкладок с TTL и LRU |
| `DomainRateLimiter` | Лимит частоты и параллельности по домену |
| `IdleReaper`, `IdleBrowserReaper` | Фоновое закрытие простаивающих воркеров |
| `IdleReaperConfig`, `IdleBrowserReaperConfig` | Настройки порогов простоя |

---

## 10. Модуль `browser_stealth.crypto`

Портативное шифрование строк детерминированным ключом. Подробнее — [Портативное шифрование](crypto.md).

| Имя | Описание |
|---|---|
| `encrypt_portable` | Шифрует строку ключом, выведенным из seed |
| `decrypt_portable` | Расшифровывает токен; при ошибке `None` или исключение |

---

## 11. Модуль `browser_stealth.testing`

Моки, фикстуры и запись сценариев. Подробнее — [Автотестирование и моки](testing.md).

| Имя | Описание |
|---|---|
| `LocalTestServer` | Локальный HTTP-сервер для тестовых страниц |
| `MockNodriverTab`, `MockPlaywrightPage`, `MockSeleniumDriver` | Моки браузерных объектов |
| `SnapshotRecorder` | Сохранение и загрузка HTML-снапшотов |
| `use_html_snapshot` | Контекстный менеджер/декоратор подмены страницы снапшотом |
| `DOMActionRecorder`, `DOMActionRecorderHUD` | Запись действий пользователя и HUD-чек-лист |
| `LiveBrowserSession` | Изолированная сессия реального браузера с гарантированной очисткой |
| `assert_extraction_complete`, `assert_schema_match`, `assert_valid_url`, `assert_valid_price` | Проверки полноты и формата извлечённых данных |

---

## 12. Модуль `browser_stealth.connection`

Диагностика WebSocket, процесса и состояния CDP-сессии.

| Имя | Описание |
|---|---|
| `check_browser_alive` | Проверка локального процесса и удалённого CDP-подключения |
| `is_ws_closed` | Проверка закрытия WebSocket для websockets >= 14 и старых версий |
| `is_browser_connection_error` | Классификация ошибок `BrokenPipe`, `target closed`, `session closed` |
| `get_browser_main_tab` | Безопасное получение `main_tab` без `StopIteration` |
| `ping_browser_tab` | Быстрый CDP-пинг вкладки |
| `extract_cdp_endpoint` | Извлечение `host` и `port` из объекта браузера |
| `detach_for_restart` | Закрытие WebSocket без завершения процесса Chromium |

---

## 13. Модуль `browser_stealth.env`

Защита локальных CDP-адресов от системного прокси.

| Имя | Описание |
|---|---|
| `ensure_local_no_proxy` | Добавляет `127.0.0.1`, `localhost`, `::1` в `NO_PROXY` и `no_proxy` |
| `LOCAL_NO_PROXY_HOSTS` | Кортеж loopback-адресов, исключаемых из проксирования |

---

## 14. Модуль `browser_stealth.forms`

Извлечение и стелс-заполнение Google Forms, Яндекс.Форм, Typeform, Tally и обычных форм.

| Имя | Описание |
|---|---|
| `extract_form_questions` | Извлечение вопросов с типами `text`, `textarea`, `choice`, `number`, `select` |
| `fill_form` | Заполнение формы ответами с нативными событиями `input`/`change` |
| `FormQuestion` | Модель вопроса: текст, тип, обязательность, ответ и селектор |
| `build_fill_form_js` | JS-скрипт заполнения для собственных сценариев |

---

## 15. Модуль `browser_stealth.captcha`

Снимок графической капчи без повторного HTTP-запроса и HITL-ожидание.

| Имя | Описание |
|---|---|
| `detect_hh_captcha` | Определение капчи HH.ru и её состояния (`image`/`container`/`absent`) |
| `captcha_snapshot` | Canvas PNG, base64, SHA-256 и `captcha_key` |
| `save_captcha_snapshot` | Сохранение PNG-снимка капчи на диск |
| `wait_for_manual_captcha_resolution` | Ожидание ручного решения с sync/async колбэком |
| `CaptchaSnapshot` | Модель снимка: байты, размеры, `src`, `sha256` |
