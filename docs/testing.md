# Автотестирование и моки (testing)

Модуль `browser_stealth.testing` содержит инструменты для тестирования скриптов автоматизации без необходимости поднимать внешнюю инфраструктуру.

---

## 1. Локальный тестовый сервер (`LocalTestServer`)

Быстрый легковесный HTTP-сервер для изолированного тестирования страниц и API в рамках тестов:

--8<-- "examples/testing_local_server.py"

---

## 2. Моки браузерных объектов

Позволяют тестировать пайплайны обработки без запуска тяжелых бинарников браузеров:
* `MockPlaywrightPage` — мок объекта страницы Playwright.
* `MockNodriverTab` — мок вкладки nodriver.
* `MockSeleniumDriver` — мок Selenium WebDriver.

--8<-- "examples/testing_mock_playwright.py"

---

## 3. Спецификация экстракций (`assert_extraction_complete`)

Утилиты проверки качества извлеченных данных:

--8<-- "examples/testing_assertions.py"

---

## 4. Готовые pytest-фикстуры (`browser_stealth.testing.fixtures`)

Модуль предоставляет pytest-фикстуры, но не регистрируется автоматически через entry point `pytest11`. Потребитель обязан явно указать плагин в `conftest.py`; для этого установите extra `testing`:

```bash
uv add "browser-stealth[testing]"
```

Подключение в `conftest.py` проекта:

--8<-- "examples/testing_pytest_plugins.py"

Доступные фикстуры: `local_test_server`, `live_browser_session`,
`html_snapshot_recorder`, `mock_nodriver_tab`, `mock_playwright_page`,
`mock_selenium_driver`. Плагин дополнительно регистрирует маркер
`live_scraping`; основные маркеры `e2e` и `heavy` объявлены в `pyproject.toml`.

Сетевые тесты помечены `e2e` (часть из них дополнительно `heavy`), поэтому их
можно отделить от быстрых:

```bash
uv run pytest -m "not e2e"              # быстрые тесты без браузеров
uv run pytest -m "e2e and not bidi"     # E2E без BiDi conformance
uv run pytest -m "e2e and bidi"         # только реальнобраузерный BiDi conformance
```

В CI быстрый набор `test` запускается без браузеров на матрице ОС и Python,
обычный `e2e` — отдельно на Linux. Реальнобраузерный BiDi conformance выделен
в job `e2e-bidi` с матрицей Chrome/Firefox.

---

## 5. Снапшоты HTML (`SnapshotRecorder`, `use_html_snapshot`)

`SnapshotRecorder` сохраняет/читает HTML страницы и избавляет тесты от похода в сеть:

--8<-- "examples/testing_snapshot_recorder.py"

`use_html_snapshot` — контекстный менеджер и декоратор, который подменяет
страницу мок-объектом:

--8<-- "examples/testing_html_snapshot.py"

Параметр `as_mock` принимает `raw`, `nodriver`, `playwright` или `selenium`.

---

## 6. Запись действий (`DOMActionRecorder`)

Регистратор показывает в странице плавающий HUD с чек-листом, собирает клики,
ввод, скроллы и мутации DOM, а затем отдаёт структурированный отчёт:

--8<-- "examples/testing_dom_recorder.py"

`inject` возвращает `bool` — удалось ли внедрить перехватчик; `poll` забирает
накопленные действия без ожидания.

---

## 7. Сессия живого браузера (`LiveBrowserSession`)

Изолированный профиль во временном каталоге с гарантированным уничтожением
процессов и очисткой:

--8<-- "examples/testing_live_session.py"

Параметры: `user_data_dir`, `auto_cleanup_dir`, `keep_profile_on_failure`
(сохранить профиль упавшего теста для отладки).

---

## 8. Реальнобраузерный conformance BiDi

BiDi conformance проверяет публичный контракт `browser_stealth.bidi` на реальных
Chrome и Firefox, а не на CDP-моках. Тесты используют Selenium,
`options.enable_bidi = True`, Selenium Manager и `LocalTestServer` для локальных
страниц. Каждый conformance-тест помечается парой маркеров:

--8<-- "examples/testing_bidi_markers.py"

Маркер `bidi` выделяет этот набор из обычных E2E. Быстрый job остаётся без
браузеров и не запускает маркированные тесты.

### Подготовка

```bash
uv sync --all-extras
```

Локально должны быть установлены выбранный браузер и совместимый драйвер;
Selenium Manager загружает драйвер автоматически. В CI используется headless,
Ubuntu и Python 3.12. Для Chrome на Linux включается
`CH_TESTING_NO_SANDBOX=1`, если sandbox недоступен в CI-окружении.

### Команды

Точный conformance-набор:

```bash
uv run pytest tests/e2e/test_bidi_conformance.py -m "e2e and bidi" -q
```

Только собрать выбранные тесты, не запуская браузер:

```bash
uv run pytest tests/e2e/test_bidi_conformance.py --collect-only -m "e2e and bidi" -q
```

Обычный E2E запускается без BiDi conformance:

```bash
uv run pytest -m "e2e and not bidi" -q
```

Быстрый набор:

```bash
uv run pytest -m "not e2e" -q
```

### Матрица CI

| Job | Браузер | Окружение | Набор |
|---|---|---|---|
| `e2e-bidi` | Chrome | Ubuntu, Python 3.12, headless | `tests/e2e/test_bidi_conformance.py`, `e2e and bidi` |
| `e2e-bidi` | Firefox | Ubuntu, Python 3.12, headless | `tests/e2e/test_bidi_conformance.py`, `e2e and bidi` |

Обязательные core-сценарии для обоих браузеров:

- извлечение pre-associated endpoint из настоящего `driver.capabilities["webSocketUrl"]`;
- `session.status`, `getTree`, `create`, `navigate`, `evaluate`, `callFunction`, `close`;
- `subscribe`/`unsubscribe` и реальное событие `browsingContext.load`;
- `addPreloadScript`/`removePreloadScript` с проверкой маркера на новой странице;
- capability report и отсутствие секретов в его сериализации;
- закрытие borrowed `BiDiSession` не ломает исходный Selenium driver;
- неожиданное завершение браузера при pending-команде быстро даёт `BiDiConnectionError`.

Отдельный owned-сценарий использует `/session` и `session.new` без классической
WebDriver-сессии. Отсутствие BiDi-only поддержки отражается в capability report;
для Chrome это обязательный core-сценарий, а не скрытый skip. Отсутствие
обязательного браузера или падение core-операции должно валить job, поэтому
зелёный результат не достигается автоматическими skip.

Подробнее о самом API — [WebDriver BiDi](bidi.md).
