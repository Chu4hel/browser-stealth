# Быстрый старт

## Установка

Библиотека разделена на опциональные группы зависимостей в зависимости от используемого браузерного стека.

```bash
# Базовая установка (математические генераторы WindMouse, парсер прокси, модели)
pip install browser-stealth
# Для работы с Playwright
pip install "browser-stealth[playwright]"

# Для работы с nodriver
pip install "browser-stealth[nodriver]"

# Для работы с Selenium
pip install "browser-stealth[selenium]"

# Для работы с Camoufox (Firefox-антидетект)
pip install "browser-stealth[camoufox]"

# Установка всех интеграций
pip install "browser-stealth[all]"
```

Базовые зависимости фиксируют `chutils>=4.0.0,<4.2.0`: в `chutils` 4.2.0 fallback
`TLSAsyncClient`/`TLSSession` не передаёт `default_headers` на абсолютные URL.

Текущий релиз — **0.8.0**: изоляция буфера обмена и нативное меню копирования,
сохранение и восстановление сессионных вкладок профиля, поддержка `browserforge` 2.x.
При обновлении с 0.7.0: `pip install -U browser-stealth`. В 0.8.0 профили с
`paste_mode="cdp_paste"` для Selenium должны использовать `"dom"` или `"cdp_insert"` —
`cdp_paste` завершается `ValueError` до ввода текста.

---

## Управляемая сессия браузера

`BrowserSession` управляет lifecycle браузера для nodriver, Playwright, Selenium, Camoufox и BiDi. Импорт доступен из `browser_stealth` или `browser_stealth.session`; BiDi управляет протокольной сессией, а не запускает браузерный процесс.

`BrowserSession.open(...)` только валидирует конфигурацию. `async with` вызывает `start()` при входе и `close()` при выходе; ошибка запуска выполняет rollback, а повторный `close()` идемпотентен.

--8<-- "examples/quickstart_browser_session.py"

В состоянии `ready` свойства `session.native` и `session.context` возвращают provider-native объект только при соответствующей capability. Они доступны только для чтения и не создают и не закрывают ресурсы. `await session.new_page()` создаёт страницу, а `await session.pages()` возвращает кортеж страниц; оба метода также требуют capability (см. [API](api.md)).

Для nodriver и Playwright `auto` предсказуемо выбирает режим:

1. явный `endpoint` — attach без discovery;
2. иначе при `allow_discovery=True` и заданном `profile_dir` — поиск CDP только для этого профиля;
3. подтверждённый endpoint — attach, неоднозначный результат — ошибка, отсутствие endpoint — owned launch (без `profile_dir` используется эфемерный профиль провайдера).

`attach` без endpoint разрешает только такой discovery и не переходит к launch при `not_found`. Особенности Selenium, Camoufox и BiDi перечислены в [матрице провайдеров](api.md).

Закрытие или `detach()` attached-сессии не завершает внешний браузер; `detach()` доступен только для attached-сессии. Owned-ресурсы закрываются вместе с сессией. Переданный при attach proxy не применяется к чужому браузеру: статус сообщает `proxy.source == "inherited"`. Изменение antidetect-состояния или применение `profile_data` к внешнему браузеру требуют явного `configure_attached=True`. Временный профиль и его удаление описаны в [profiles.md](profiles.md).

`status()` возвращает кэшированный снимок без сетевого запроса. `refresh()` явно проверяет связь без reconnect; при подтверждённой потере связи сессия переходит в `disconnected`, запрещающем навигацию и новые страницы, но сохраняющем `close()` и attached `detach()` для освобождения ресурсов. `close_timeout` ограничивает весь cleanup одним дедлайном. После закрытия проверяйте `cleanup_complete`, `cleanup_issues` и `possible_resource_leak`: незавершённый cleanup (таймаут или отмена) отмечается `cleanup_complete=False` и `possible_resource_leak=True`, а обычные ошибки перечисляются в `cleanup_issues` и могут присутствовать при `cleanup_complete=True`.

---

## 1. Запуск nodriver с маскировкой

`nodriver` запускает Chromium напрямую через протокол Chrome DevTools (CDP), минуя WebDriver-бинарники.
Конфигурация передаётся явно через `config=config`; фабрика применяет нужные флаги и CDP-инъекции.

--8<-- "examples/quickstart_nodriver.py"

Пример использует локальную `data:` страницу. В приложении замените её на защищённый сайт и добавляйте человекоподобные действия из [humanize.md](humanize.md).

Для ручного режима без очистки прошлых вкладок используйте `ChromiumProcessManager` с `preserve_session_tabs=True` в `launch()` и `stop()`: менеджер не закрывает дополнительные вкладки, сохраняет файлы сессии, держит резервную копию сессии и не удаляет её при остановке. В `stop()` передавайте тот же `profile_path`, что и в `launch()`: без него резервная копия сессии не создаётся. Путь профиля в `stop()` разрешается так же, как в `launch()` (включая перенаправление UNC-путей на локальный диск). Неудачный запуск браузера не удаляет последнюю резервную копию сессии. Успешное завершение `stop()` не гарантирует актуальную резервную копию: при ошибке копирования менеджер пишет предупреждение в лог, оставляет прежний снимок и не выбрасывает исключение; следующий запуск использует оставшиеся в профиле файлы сессии, а старый снимок восстанавливается только при их отсутствии. Небезопасные сессионные пути (symlink/junction и выход за каталог профиля) пропускаются при копировании и очистке. Если `stop()` пропустил сохранение из-за занятого профиля, право на сохранение сохраняется и повторный `stop()` с тем же браузером и `profile_path` завершит его. Запуск с `preserve_session_tabs=False` очищает резервную копию сессии только если профиль всё ещё принадлежит этому запуску; снимок профиля, уже занятого другим запуском, не удаляется. При отмене или ошибке такого запуска менеджер восстанавливает валидность прежнего снимка и откатывает владение, даже если отмена повторилась во время закрытия браузера.

---

## 2. Использование с Playwright

Маскировка регистрируется в `BrowserContext` **до** `context.new_page()`, чтобы init script успел выполниться при создании документа.

--8<-- "examples/quickstart_playwright.py"

---

## 3. Использование с Selenium

Для Selenium используйте общий реальный пресет `preset_aggressive()` и keyword-only аргумент `config=config`.

--8<-- "examples/quickstart_selenium.py"
