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
