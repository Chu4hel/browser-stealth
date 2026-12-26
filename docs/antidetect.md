# Антидетект и маскировка браузеров (antidetect)

Модуль `browser_stealth.antidetect` отвечает за устранение известных маркеров автоматизации в рантайме браузера.

---

## 1. Конфигурация `AntidetectConfig`

Центральный класс настроек антидетекта согласует параметры экрана, WebGL, оборудования, locale и timezone. Названия полей совпадают с Pydantic-моделью; произвольные поля вроде `hide_webdriver` или `patch_plugins` не являются отдельными переключателями — соответствующие инъекции входят в общий скрипт. В полном режиме (`stealth_minimal=False`) незаданные `webgl_vendor` и `webgl_renderer` подставляются значениями по умолчанию; в минимальном режиме (`stealth_minimal=True`) они не навязываются, если не заданы явно.

--8<-- "examples/antidetect_config.py"

### Готовые пресеты

* `AntidetectConfig.preset_stealth_nodriver()` — Chromium через nodriver;
* `AntidetectConfig.preset_aggressive()` — общий профиль для Playwright, Selenium и BiDi;
* `AntidetectConfig.preset_minimal()` — минимальный набор масок;
* `AntidetectConfig.preset_mobile_android()`;
* `AntidetectConfig.preset_mobile_ios()`.

Отдельных `preset_stealth_playwright()` и `preset_stealth_selenium()` нет. Для генерации из цифровой личности доступны `from_fingerprint`, `from_seed`, `from_browserforge` и `from_procedural`.

---

## 2. Адаптеры интеграции

### Playwright

Функция принимает именно `BrowserContext`, а не `Page`: маскировка добавляется через `context.add_init_script()` и должна быть применена до создания страницы.

--8<-- "examples/antidetect_playwright.py"

### nodriver

Фабрика принимает `config=config` и сама применяет нужные флаги командной строки и CDP-инъекции. Опасные пользовательские флаги по умолчанию удаляются с предупреждением.

--8<-- "examples/antidetect_nodriver.py"

### Защита от неподдерживаемых флагов Chromium

Устаревшие руководства по Selenium/Puppeteer предлагают передавать
`--disable-blink-features=AutomationControlled`, `--use-fake-ui-for-media-stream`
и подобные флаги. В современных версиях Chromium они показывают системный инфобар,
демаскируют автоматизацию и нарушают геометрию viewport, поэтому `browser-stealth`
скрывает те же маркеры через CDP-инъекции.

Поведение настраивается параметром `browser_args_policy`: `FlagPolicy.SANITIZE` удаляет опасные аргументы, `ERROR` останавливает запуск, а `IGNORE` оставляет диагностическое предупреждение без изменения списка.

--8<-- "examples/antidetect_flag_policy.py"

Для статического анализа конфигураций используйте функции без запуска браузера:

--8<-- "examples/antidetect_flag_diagnostics.py"

Полный реестр опасных флагов доступен в `UNSUPPORTED_CHROMIUM_FLAGS`.

### User-Agent и Client Hints

Если в `AntidetectConfig` задан `user_agent`, адаптеры отправляют не только
строку UA: вместе с `Emulation.setUserAgentOverride` передаются `platform` и
`userAgentMetadata`, собранные из UA (`brands`, `fullVersionList`,
`platformVersion`, `architecture`, `bitness`, `wow64`, `formFactors`). Без
метаданных Chromium отключает HTTP-заголовки `Sec-Ch-Ua*` после переопределения
UA, и заголовки расходятся с `navigator.userAgentData`. Переопределения из
`AntidetectConfig.client_hints` (`platform`, `mobile`, `brands`) имеют приоритет
над автоматически вычисленными значениями.

### Selenium WebDriver

Конфигурация адаптера Selenium передаётся только как keyword-only аргумент `config=config`.

--8<-- "examples/antidetect_selenium.py"

### WebDriver BiDi

Поддержка W3C WebDriver BiDi протокола для двунаправленного управления через WebSockets:

--8<-- "examples/antidetect_bidi.py"

BiDi включается в опциях Selenium через `options.enable_bidi = True`; endpoint
извлекается из `driver.capabilities["webSocketUrl"]`. Маскировка регистрируется
как preload script и применяется к новым документам и вкладкам. Подробнее —
[WebDriver BiDi](bidi.md).

### Изоляция буфера обмена и нативное меню копирования

`apply_clipboard_isolation(page_or_tab)` устанавливает виртуальный буфер обмена:
страница не может читать системный буфер ОС или писать в него. Для страницы и её
`BrowserContext` используется общий токен разрешения; вызов фиксирует разрешение
только после успешной установки хука. `get_isolated_clipboard_text` и
`set_isolated_clipboard_text` работают с виртуальным буфером. `copy_to_system_clipboard`
выполняет явную запись в системный буфер ОС, а `enable_system_copy_menu` только
устанавливает меню копирования: запись происходит после доверенного нажатия на его
пункт, и `True` подтверждает установку меню, а не запись. Без выданного токена
изоляции `copy_to_system_clipboard` возвращает `False` и не обращается к Clipboard
API страницы. Привилегированные обработчики меню проверяют `isTrusted` и
регистрируются через сохранённые нативные методы.

Для нативного пункта контекстного меню Chrome используйте MV3-расширение
`get_context_menu_extension_dir()`. Аргументы `get_context_menu_launch_args()`
подключают расширение; если в запуске уже есть прокси-расширение, передайте его
аргументы в `existing_args` — списки `--disable-extensions-except` и
`--load-extension` объединяются без потери независимых разрешений
(`merge_extension_launch_args` в `browser_stealth.antidetect.context_menu_extension`).

---

## 3. Мост авторизации (Clearance Bridge)

После прохождения Cloudflare Turnstile в браузере извлеките cookies и User-Agent и передайте их в TLS-клиент, например `TLSAsyncClient` из `chutils.http`. Не логируйте извлечённые credentials.

--8<-- "examples/antidetect_clearance.py"

---

## 4. Программный курсор не является маскировкой

[`VirtualCursor`](humanize.md#7-virtualcursor)
рисует обычный DOM/SVG overlay внутри страницы. Маркер
`data-bs-overlay="virtual-cursor"`, созданные узлы, стили и mutation доступны
скриптам страницы, поэтому overlay может быть обнаружен или удалён. Следующий
вызов API восстановит его, но скрыть присутствие курсора от страницы нельзя.
Не используйте `VirtualCursor` как средство антидетекта или доказательства
«человеческого» ввода: он не перемещает системный указатель и не создаёт trusted
mouse-события.
