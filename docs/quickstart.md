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

---

## Управляемая сессия браузера

`BrowserSession` объединяет запуск, CDP-attach, выбор режима `launch / attach / auto`,
proxy-наследование и безопасное закрытие для nodriver, Playwright, Selenium, Camoufox и BiDi.

--8<-- "examples/quickstart_browser_session.py"

В `auto` сессия сначала ищет подтверждённый CDP endpoint профиля и подключается к нему;
только окончательный `not_found` приводит к owned launch. При `attach` внешний Chromium
не завершается: закрывается только CDP-соединение. Owned-браузер закрывается, `close()`
идемпотентен, а ошибка startup выполняет rollback.

Переданный при `attach` proxy не применяяется к чужому браузеру: статус сообщает
`proxy.source == "inherited"` и добавляет предупреждение. Изменение antidetect-состояния
внешнего браузера требует явного `configure_attached=True`.

---

## 1. Запуск nodriver с маскировкой

`nodriver` запускает Chromium напрямую через протокол Chrome DevTools (CDP), минуя WebDriver-бинарники.
Конфигурация передаётся явно через `config=config`; фабрика применяет нужные флаги и CDP-инъекции.

--8<-- "examples/quickstart_nodriver.py"

Пример использует локальную `data:` страницу. В приложении замените её на защищённый сайт и добавляйте человекоподобные действия из [humanize.md](humanize.md).

---

## 2. Использование с Playwright

Маскировка регистрируется в `BrowserContext` **до** `context.new_page()`, чтобы init script успел выполниться при создании документа.

--8<-- "examples/quickstart_playwright.py"

---

## 3. Использование с Selenium

Для Selenium используйте общий реальный пресет `preset_aggressive()` и keyword-only аргумент `config=config`.

--8<-- "examples/quickstart_selenium.py"
