# Справочник API

Краткий справочник основных классов и модулей библиотеки `browser-stealth`.

---

## 1. Корневой фасад `browser_stealth`

Корневой пакет реэкспортирует наиболее распространённые адаптеры, модели генераторов, запуск nodriver, профили, прокси, crypto и read-only функции инспекции. Версия дистрибутива доступна как `browser_stealth.__version__` (в текущем релизе — `0.7.0`). Например:

--8<-- "examples/api_facade.py"

Корневой фасад **не** экспортирует `FingerprintSynthesizer`, `BrowserForgeProvider`, `SmartProxyResolver`, очереди и пулы `concurrency`, `MockPlaywrightPage`, `LocalTestServer` или `apply_antidetect_bidi`. Для них используйте конкретные подпакеты из разделов ниже; наличие модуля в `__all__` корня не следует предполагать.

| Группа | Примеры имён корневого фасада |
|---|---|
| Антидетект | `AntidetectConfig`, `apply_antidetect_playwright`, `apply_antidetect_nodriver`, `apply_antidetect_selenium`, `FlagPolicy`, `UnsupportedBrowserFlagError` |
| Поведение | `WindMouseGenerator`, `BezierCurveGenerator`, `VirtualCursor`, `click`, `async_type_text`, `estimate_typing_duration`, `ProfileWarmer` |
| Запуск | `launch_nodriver`, `nodriver_session`, `resolve_profile_dir`, `discover_active_cdp_endpoint` |
| Сессии | `BrowserSession`, `BrowserSessionConfig`, `BrowserSessionStatus`, `NavigationRequest`, `NavigationResult`, `RouteDecision` |
| Профили и прокси | `BrowserProfile`, `ProfileManager`, `ProxyConfig`, `ProxyPool`, `parse_proxy` |
| Инспекция и ошибки | `async_find_cascade`, `audit_selectors`, `collect_page_failure_context`, `InspectionError` |
| BiDi | `BiDiClient`, `BiDiSession`, `bidi_session`, `get_bidi_capability_report`; `apply_antidetect_bidi` доступен только из `browser_stealth.bidi` |
| Crypto | `encrypt_portable`, `decrypt_portable`, `inspect_portable_envelope` |

---

## 2. Подпакет `browser_stealth.antidetect`

| Имя | Описание |
|---|---|
| `AntidetectConfig` | Конфигурация экрана, WebGL, оборудования, locale и timezone |
| `apply_antidetect_playwright` | Добавление init script в Playwright `BrowserContext` до `new_page()` |
| `apply_antidetect_nodriver` | Применение антидетекта к вкладке Chromium через nodriver |
| `apply_antidetect_selenium` | Применение CDP-маскировки в Selenium WebDriver |
| `extract_clearance_cookies` | Извлечение cookies и User-Agent для авторизованных TLS-запросов |
| `get_browser_launch_args` | Набор обязательных аргументов командной строки Chromium для обхода детектов |
| `sanitize_browser_args` | Проверка и удаление неподдерживаемых флагов Chromium из списка аргументов |
| `find_unsupported_flags` | Диагностика: поиск опасных флагов Chromium без изменения списка |
| `raise_for_unsupported_flags` | Строгая валидация аргументов с выбросом `UnsupportedBrowserFlagError` |
| `FlagPolicy` | Политика обработки опасных флагов: `SANITIZE`, `ERROR`, `IGNORE` |
| `apply_clipboard_isolation` | Изоляция виртуального буфера обмена страницы/вкладки с общим токеном разрешения для её контекста |
| `copy_to_system_clipboard` | Явная запись текста в системный буфер ОС при наличии разрешения изоляции |
| `enable_system_copy_menu` | Включение контекстного меню копирования при выделенном тексте (требует изоляции) |
| `get_isolated_clipboard_text` | Чтение текста из виртуального буфера обмена без обращения к ОС |
| `get_context_menu_launch_args`, `NATIVE_COPY_MENU_ID` | Аргументы запуска и идентификатор MV3-расширения нативного меню копирования; `existing_args` объединяет списки расширений |
| `merge_extension_launch_args` | Объединение аргументов расширений Chromium в `context_menu_extension` без смешивания разрешённых и загружаемых списков |

---

## 3. Подпакет `browser_stealth.humanize`

| Имя | Описание |
|---|---|
| `WindMouseGenerator` | Физическая модель перемещения курсора (гравитация, шум ветра, замедление) |
| `BezierCurveGenerator` | Генератор кубических кривых Безье |
| `VirtualCursor` | Пассивная SVG-стрелка и след внутри страницы для Playwright Page и nodriver Tab |
| `JitterDelayGenerator` | Генератор случайных задержек по Гауссову распределению |
| `KeyboardTypoGenerator` | Генератор клавиатурных опечаток и промахов по соседним клавишам |
| `BehavioralProfile` | Поведенческий профиль (скорость реакции, темп набора, агрессивность) |
| `click`, `async_click` | Клик по элементу или координатам с предварительным наведением |
| `ClickResult`, `ClickStatus` | Результат opt-in hit-test перед физическим `async_click` |
| `ClickInterceptedError` | Отказ hit-test с координатами и безопасной диагностикой в `.result` |
| `type_text`, `async_type_text` | Печать текста с симуляцией опечаток и стиранием через Backspace |
| `estimate_typing_duration` | Оценка времени ввода в секундах для настройки внешних таймаутов |
| `scroll_to`, `async_scroll_to` | Плавная прокрутка страницы с переменной скоростью |
| `human_sleep`, `async_human_sleep` | Случайная пауза в заданном диапазоне |
| `async_touch_tap`, `async_touch_swipe` | Эмуляция мобильных тач-событий |
| `safe_dom_insert_text`, `async_safe_insert_text` | Вставка в controlled inputs React/Vue/Angular через нативный setter и InputEvent |
| `wait_for_page_ready`, `PageReadyResult` | Ожидание готовности SPA-страницы (`readyState`, непустой `body`, селекторы, тишина DOM по `quiet_ms`, антибот-проверка) |
| `dismiss_overlays`, `async_dismiss_overlays`, `OverlayPolicy`, `OverlayDismissResult` | Декларативное закрытие фоновых промо-диалогов и оверлеев с защитой целевых форм |
| `solve_cf_turnstile` | Поиск и решение интерактивного чекбокса Cloudflare Turnstile |
| `enable_auto_dialog_handler` | Автоматическая обработка нативных JS-диалогов (`alert`, `confirm`, `prompt`, `beforeunload`) в nodriver |

---

## 4. Запуск и управляемые сессии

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
| `BrowserSession` | Управляемая сессия с `launch / attach / auto`, ownership-safe close и rollback |
| `BrowserSessionConfig` | Валидированная конфигурация провайдера, режима, профиля, proxy и таймаутов |
| `BrowserSessionStatus` | Снимок состояния, ownership, endpoint, proxy и capabilities |
| `NavigationResult` | Нормализованный результат `goto()` с final URL и wait semantics |
| `RouteDecision` | Разрешение или запрет навигации из route guard |
| `verify_cdp_endpoint` | Проверка CDP через `/json/version` |
| `ChromiumProcessManager` | Управление процессом Chromium через nodriver; `preserve_session_tabs=True` сохраняет вкладки, делает резервную копию сессии (в `stop()` передавайте тот же `profile_path`, что в `launch()`) и восстанавливает её после очистки |

### BrowserSession

`BrowserSession` и связанные модели импортируются из `browser_stealth.session` или корневого фасада, а не из `browser_stealth.launchers`.

| API | Контракт |
|---|---|
| `BrowserSession.open(...)` | Валидирует конфигурацию без запуска браузера; основные группы параметров — провайдер/режим, профиль, proxy, таймауты и ownership |
| `await session.start()`, `async with` | Открывает сессию; при ошибке выполняет rollback; повторный успешный `start()` безопасен |
| `await session.new_page()` | Создаёт provider-native страницу и делает её текущей для `goto()`; требует `capabilities.new_page` |
| `await session.pages()` | Возвращает кортеж текущих provider-native страниц; требует `capabilities.pages` |
| `session.native`, `session.context` | Read-only свойства для `ready`; требуют `native` и `native_context` соответственно и не создают и не закрывают ресурсы |
| `await session.goto(...)` | Применяет route guards и возвращает `NavigationResult` с безопасными URL и семантикой ожидания |
| `await session.status()` | Кэшированный `BrowserSessionStatus` без сетевого запроса |
| `await session.refresh()` | Явная проверка связи без reconnect; подтверждённая потеря переводит сессию в `disconnected`, после которого доступны только `close()` и attached `detach()` |
| `await session.detach()` | Завершает только attached-сессию, не завершая внешний браузер |
| `await session.close()` | Идемпотентно освобождает owned-ресурсы; attached-браузер не завершается |

Все встроенные провайдеры объявляют `new_page` и `pages`; возвращаемые объекты остаются provider-native (вкладки, страницы, window handles или BiDi contexts). `native` доступен всем провайдерам, `context` — Playwright и Camoufox.

`NavigationResult.wait_exact` показывает, дождался ли провайдер запрошенного `wait_until` по-настоящему. У nodriver `tab.get()` возвращается сразу после `Page.navigate`, поэтому адаптер дополнительно поллит `document.readyState`: поддерживаются `domcontentloaded` и `load`, по истечении `timeout` выбрасывается `BrowserSessionTimeoutError`. Режим `network_idle` у nodriver не поддержан и отклоняется проверкой возможностей.

`NavigationResult.final_url` — адрес, который вкладка фактически загрузила: провайдер читает его из `TargetInfo`/`Page.url`, а если значение пустое или отстало от навигации, дочитывает `window.location.href`. Пустая строка в `final_url` и `BrowserSessionStatus.current_url` не возвращается: при недоступности адреса поле равно `None`. У nodriver `TargetInfo` обновляется асинхронно, поэтому после `goto()` дополнительно выполняется ограниченный ре-поллинг `update_targets`, не удлиняющий навигацию при уже свежем адресе.

`BrowserSessionStatus` содержит `state` (`new`, `opening`, `ready`, `disconnected`, `closing`, `closed`, `failed`), `connection_mode`, `ownership`, endpoint без секретов, proxy без credentials, capabilities, warnings и отчёты. `close_timeout` задаёт общий дедлайн cleanup. После закрытия `cleanup_issues` перечисляет структурированные сбои, `cleanup_complete=False` означает незавершённый cleanup (таймаут или отмену), а `possible_resource_leak=True` предупреждает о возможной утечке; обычные ошибки могут присутствовать и при `cleanup_complete=True`.

### Матрица провайдеров

| Возможность | Playwright | nodriver | Selenium | Camoufox | BiDi |
|---|---|---|---|---|---|
| Owned launch | да | да | да | да | нет |
| Attach | CDP | CDP | driver | нет | endpoint/driver |
| Persistent profile | да | да | да | да | нет |
| Proxy при launch | да | да | да | да | нет |
| Новые страницы | да | да | да | да | да |
| Текущие страницы | `Page` | `Tab` | window handles | `Page` | context records |
| Нативный context | да | нет | нет | да | нет |
| Native escape hatch | да | да | да | да | да |
| Rollback | да | да | да | да | да |

- **nodriver и Playwright**: owned launch и CDP attach; `auto` использует явный endpoint, затем profile-scoped discovery и только затем owned launch.
- **Selenium**: `auto` с переданным `driver` означает borrowed attach, без driver — owned launch; `launch` с driver отклоняется, `attach` требует driver.
- **Camoufox**: `auto` и `launch` выполняют owned launch; `attach` не поддерживается.
- **BiDi**: не запускает браузерный процесс; `auto`/`attach` подключаются к существующей pre-associated `/session/{id}` или Selenium driver. `launch` и непривязанный `/session` отклоняются; close закрывает только свой WebSocket.

### Структурированные диагностические контракты

| Модель | Где находится и что содержит |
|---|---|
| `SafeCause` | `browser_stealth.errors`: версия схемы, код, категорию, retryability, безопасное сообщение, операцию и тип ошибки; используется в `status.last_error` |
| `CapabilityReport` | `browser_stealth.errors`: provider, operation, supported, required и missing; доступен как `.capabilities` у `UnsupportedProviderCapabilityError` |
| `CleanupIssue` | `browser_stealth.errors`: label, code, безопасное сообщение, error_type и retryable для одного сбоя cleanup |
| `AntidetectPlan` | `browser_stealth.antidetect.plan`: источник (`fingerprint`/`explicit`), итоговый config, launch/context options, init scripts, post-launch checks, required capabilities и warnings |
| `AntidetectApplyReport` | `browser_stealth.antidetect.plan`: `applied`/`skipped`/`failed`, warnings и reason; находится в `status.antidetect_report` |
| `ProfileApplicationReport` | `browser_stealth.profiles.models`: статусы категорий cookies/storage/headers без их значений; находится в `status.profile_report` |

`BrowserStealthError.to_dict()` сериализует безопасную диагностику схемы 1 с необязательными `cause` и `capabilities`; сырые backend-исключения остаются только в `__cause__`. `build_antidetect_plan(...)` принимает либо `fingerprint`, либо `antidetect`, но не оба одновременно.

---

## 5. Подпакет `browser_stealth.profiles`

| Имя | Описание |
|---|---|
| `ProfileManager` | Статический фасад экспорта/импорта cookies и storage, сохранения и загрузки `.chprofile`, проверки совместимости и миграции |
| `BrowserProfile` | Переносимая модель: `version`, `engine_origin`, `cookies`, `storage`, `headers`, `metadata`; не содержит пути user-data-dir |
| `is_profile_locked` | Проверка наличия блокирующих lock-файлов в директории профиля |
| `sanitize_profile` | Полная очистка lock-файлов, кэша шейдеров и крэш-маркеров |
| `sanitize_profile_crash_state` | Сброс статуса `Crashed` в JSON-файлах Preferences браузера |

---

## 6. Подпакет `browser_stealth.proxy`

| Имя | Описание |
|---|---|
| `parse_proxy` | Парсер различных строковых и словарных форматов прокси |
| `ProxyConfig` | Pydantic-модель конфигурации прокси |
| `SmartProxyResolver` | Активный анализатор протоколов (HTTP/SOCKS5) с дисковым кэшем |
| `ProxyPool` | Пул адресов прокси со стратегиями ротации |
| `AsyncProxyTunnel` | Локальный TCP-туннель для маршрутизации трафика |
| `resolve_proxy_geo_online` | Кэшируемое онлайн GeoIP-определение страны и часового пояса прокси (параллельный опрос провайдеров) |
| `align_proxy_with_antidetect` | Выравнивание `locale` и `timezone` в `AntidetectConfig` под географию прокси |

---

## 7. Подпакет `browser_stealth.fingerprint`

| Имя | Описание |
|---|---|
| `FingerprintSynthesizer` | Процедурный генератор непротиворечивых аппаратных профилей; импорт из `browser_stealth.fingerprint` |
| `FingerprintProfile` | Структурированная модель цифровой личности |
| `BrowserForgeProvider` | Опциональный ML-провайдер (`browserforge` 1.x и 2.x); импорт только из `browser_stealth.fingerprint.external`, не из `browser_stealth.fingerprint` |
| `seed_to_chromium_int` | Преобразование строкового/числового `seed` в положительный `int32` для `--fingerprint` |
| `build_fingerprint_chromium_args` | Генерация CLI-аргументов запуска для нативной сборки `adryfish/fingerprint-chromium` |
| `discover_fingerprint_chromium_executable` | Автопоиск бинарника `fingerprint-chromium` в системе, `FINGERPRINT_CHROMIUM_PATH` и стандартных каталогах |
| `get_default_fingerprint_chromium_dir` | Путь к общему каталогу установки `fingerprint-chromium` на устройстве |
| `install_fingerprint_chromium` | Автоустановка последнего релиза `adryfish/fingerprint-chromium` с GitHub Releases в версионированный каталог `<каталог>/<tag>` |
| `list_fingerprint_chromium_installations` | Список установленных сборок (`Installation`) без сетевых запросов |
| `update_fingerprint_chromium` | Единственная операция с доступом к GitHub: проверка релиза и версионированная установка (`min_update`, `target_tag`, prerelease отфильтрованы) |
| `auto_update_fingerprint_chromium_if_due` | Автообновление при `FINGERPRINT_CHROMIUM_AUTO_UPDATE=true`, не чаще раза в 24 часа (метка в `manifest.json`) |
| `prune_fingerprint_chromium` | Удаление старых сборок с сохранением `keep` самых новых; `PruneResult` с пропущенными занятыми каталогами |
| `uninstall_fingerprint_chromium` | Удаление одной сборки по тегу; возвращает `False`, если файлы заняты процессом |

---

## 8. Подпакет `browser_stealth.inspect`

Read-only инспекция страницы для ИИ-агентов и отладки. Подробнее — [Инспекция страницы](inspection.md).

| Имя | Описание |
|---|---|
| `snapshot` | Компактный снимок страницы с безопасными defaults: значения полей скрыты, URL и распознанные секреты редактируются |
| `find` | Поиск по исходным значениям с редактированием возвращаемых описаний; поддерживает `redaction_policy` |
| `screenshot` | Снимок экрана с обрезкой по `selector`/`clip`, заморозкой анимаций и масштабом: в файл или base64 |
| `burst` | Серия кадров одной области через интервал — для canvas-капч и анимаций |
| `frames` | Плоское дерево фреймов с `id`, `parent_id`, `url` и глубиной |
| `async_find_cascade` | Атомарный поиск по списку CSS-селекторов и текстовым маркерам |
| `audit_selectors` | Selector Doctor: отчёт `ok`/`fallback`/`missing` с latency |
| `collect_page_failure_context` | URL, заголовок, модалки, капча и архивный маркер при сбое |
| `capture_page_snapshot_mhtml` | Сырые байты MHTML-снимка без записи файла |

`InspectionError` определяется в `browser_stealth.exceptions` и реэкспортируется корневым фасадом: `from browser_stealth import InspectionError`. В `browser_stealth.inspect.__all__` его нет.

---

## 9. Подпакет `browser_stealth.redaction`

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

## 10. Подпакет `browser_stealth.concurrency`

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

## 11. Подпакет `browser_stealth.crypto`

Портативное шифрование строк детерминированным ключом. Подробнее — [Портативное шифрование](crypto.md).

| Имя | Описание |
|---|---|
| `encrypt_portable` | Шифрует строку ключом, выведенным из seed |
| `decrypt_portable` | Расшифровывает токен; при ошибке `None` или исключение |

---

## 12. Подпакет `browser_stealth.testing`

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

## 13. Подпакет `browser_stealth.connection`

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

## 14. Подпакет `browser_stealth.env`

Защита локальных CDP-адресов от системного прокси.

| Имя | Описание |
|---|---|
| `ensure_local_no_proxy` | Добавляет `127.0.0.1`, `localhost`, `::1` в `NO_PROXY` и `no_proxy` |
| `LOCAL_NO_PROXY_HOSTS` | Кортеж loopback-адресов, исключаемых из проксирования |

---

## 15. Подпакет `browser_stealth.forms`

Извлечение и стелс-заполнение Google Forms, Яндекс.Форм, Typeform, Tally и обычных форм.

| Имя | Описание |
|---|---|
| `extract_form_questions` | Извлечение вопросов с типами `text`, `textarea`, `choice`, `number`, `select` |
| `fill_form` | Заполнение формы ответами с нативными событиями `input`/`change` |
| `FormQuestion` | Модель вопроса: текст, тип, обязательность, ответ и селектор |
| `build_fill_form_js` | JS-скрипт заполнения для собственных сценариев |

---

## 16. Подпакет `browser_stealth.captcha`

Снимок графической капчи без повторного HTTP-запроса и HITL-ожидание.

| Имя | Описание |
|---|---|
| `detect_hh_captcha` | Определение капчи HH.ru и её состояния (`image`/`container`/`absent`) |
| `captcha_snapshot` | Canvas PNG, base64, SHA-256 и `captcha_key` |
| `save_captcha_snapshot` | Сохранение PNG-снимка капчи на диск |
| `wait_for_manual_captcha_resolution` | Ожидание ручного решения с sync/async колбэком |
| `CaptchaSnapshot` | Модель снимка: байты, размеры, `src`, `sha256` |

---

## 17. Подпакет `browser_stealth.bidi`

Асинхронное управление W3C WebDriver BiDi. Полное руководство — [WebDriver BiDi](bidi.md).

| Имя | Описание |
|---|---|
| `BiDiClient` | Stateful WebSocket-клиент: один клиент работает максимум с одной привязанной сессией; предоставляет домены `session`, `browsing_context`, `script` и шину `events` |
| `BiDiTransport`, `BiDiTransportFactory` | Протокол и фабрика асинхронного транспорта для `BiDiClient` |
| `BiDiSession` | Высокоуровневый lifecycle, контексты, навигация, JavaScript и preload scripts |
| `bidi_session` | Асинхронный контекстный менеджер `BiDiSession` |
| `extract_bidi_url` | Извлечение и проверка BiDi URL из строки или Selenium WebDriver |
| `BiDiEndpoint` | Неизменяемая модель endpoint с `url`, `session_id` и `is_pre_associated` |
| `parse_bidi_url` | Строгая проверка стандартных путей `/session` и `/session/{sessionId}` |
| `resolve_bidi_endpoint` | Разрешение endpoint из Selenium capabilities, `bidi_connection` или строки |
| `get_bidi_capability_report` | Безопасный отчёт о фактической поддержке операций конкретным браузером |
| `BiDiCapabilityReport`, `BiDiOperationReport` | Неизменяемые Pydantic v2-модели отчёта |
| `apply_antidetect_bidi` | Регистрация антидетект-маскировки как BiDi preload script |

### Endpoint semantics

`/session/{sessionId}` — pre-associated endpoint: после успешного WebSocket handshake сессия считается привязанной, `session.new` не вызывается. `/session` требует явного `session.new`; идентификатор берётся из `result.sessionId`. Исходящие команды используют стандартный конверт `{id, method, params}` без добавления `sessionId`. CDP-пути `/devtools/browser` и `/devtools/page` отклоняются, fallback на CDP не выполняется.

Для Selenium приоритет источников: `capabilities["webSocketUrl"]`, затем `bidi_connection` как строка либо объект с `.url`/`.ws_url`. При наличии `webSocketUrl` его ошибка валидации не маскируется другим источником. Идентификатор endpoint сверяется с `driver.session_id`, если оба доступны. Формат sessionId зависит от backend: допускаются UUID и opaque-идентификаторы из букв, цифр, `_` и `-`, включая 32-символьные ID ChromeDriver.

### Lifecycle

`BiDiClient` различает состояния `new`, `connecting`, `connected`, `ready`, `closing` и `closed`. В `connected` клиент непривязан: команды, требующие сессии, блокируются, а штатный сценарий — `client.session.status()` и `client.session.new()`. В `ready` доступны остальные команды доменов `session`, `browsing_context` и `script`. Повторный `session.new()` на привязанном клиенте запрещён. `session.end()` снимает привязку и переводит клиент в `closing`; закрытый клиент нельзя переподключить.

`BiDiSession(endpoint_or_driver, *, auto_create_session=False)` и `bidi_session(...)` имеют тот же параметр режима:

- `/session` с `auto_create_session=True` создаёт owned BiDi-only сессию; `close()` отправляет `session.end`;
- Selenium driver или `/session/{sessionId}` с `auto_create_session=False` даёт borrowed-сессию; `close()` закрывает только свой WebSocket и не завершает классическую WebDriver-сессию;
- `/session` без создания сессии и pre-associated endpoint с `auto_create_session=True` отклоняются с `BiDiSessionError`.

`BiDiSession.start()` подтверждает привязку через `browsingContext.getTree(max_depth=0)`. Пустой список допустим; ошибка команды приводит к cleanup и неуспешному старту. `BiDiClient.close()` сам не отправляет `session.end`.

### Исключения

| Исключение | Назначение |
|---|---|
| `BiDiError` | Базовый класс ошибок подсистемы |
| `BiDiConnectionError` | Ошибка подключения, обрыв транспорта или закрытый клиент |
| `BiDiTimeoutError` | Превышение timeout команды |
| `BiDiSessionError` | Нарушение lifecycle или отсутствие подтверждённой привязки |
| `BiDiProtocolError` | Некорректный ответ либо отсутствующий обязательный идентификатор |
| `BiDiCommandError` | Ошибка команды от браузера; поля `error_code`, `message`, `data` |

### Capability report

```text
report = await get_bidi_capability_report(
    session,  # активный BiDiSession или BiDiClient
    probe_side_effects=False,
    timeout=5.0,
)
```

По умолчанию выполняются только безопасные проверки `session.status`, `browsingContext.getTree` и JavaScript `1 + 1` при наличии контекста. `probe_side_effects=True` разрешает временные вкладки, навигацию, подписки и preload scripts. `session.new` не вызывается как проба: успех подтверждается lifecycle-фактом, а ошибка уже выполненного вызова сохраняется как `unsupported`/`failed`. `session.end` как проба не используется.

Статусы разделены:

- `supported` — операция успешно выполнена или подтверждена lifecycle;
- `unsupported` — только явные `unknown command`/`unsupported operation`;
- `unknown` — проверка не проводилась из-за безопасности, отсутствия контекста или prerequisite;
- `failed` — проверка проводилась, но завершилась ошибкой аргументов, frame/session, timeout, disconnect или протокола.

`invalid argument`, `no such frame` и `invalid session id` не означают `unsupported`. Отчёт не содержит сырой WebSocket URL, `sessionId`, credentials, query, fragment, stacktrace и произвольных capabilities; declared metadata ограничена `browserName`, `browserVersion`, `platformName`.

## 18. Подпакет `browser_stealth.expect`

Действие с наблюдением результата: «нажатие сработало?». Полное руководство — [Наблюдение за результатом](expect.md).

| Имя | Описание |
|---|---|
| `change` | Снимок отпечатка → действие → быстрое слежение (`MutationObserver` + кадры) → `{changed, what, transient, duration_ms}` |
| `ChangeResult` | Итог наблюдения: метки изменений, откат, длительность, журнал событий |
| `ChangeEvent` | Одно событие журнала: тип, узел, атрибут, значения «до/после» |
| `ChangeObservationError` | Наблюдатель не установился или вкладка недоступна |
