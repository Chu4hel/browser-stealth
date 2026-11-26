# WebDriver BiDi

`browser_stealth.bidi` реализует асинхронный клиент [W3C WebDriver BiDi](https://w3c.github.io/webdriver-bidi/) и высокоуровневую сессию для Chrome, Firefox и других браузеров с BiDi backend. Один `BiDiClient` работает максимум с одной сессией.

WebDriver BiDi — отдельный протокол, а не другое название Chrome DevTools Protocol (CDP). Поэтому CDP-адрес нельзя передать вместо BiDi endpoint.

## Установка

```bash
# Только WebDriver BiDi
uv add "browser-stealth[bidi]"

# Selenium и WebDriver BiDi
uv add "browser-stealth[selenium,bidi]"
```

Для Selenium включите BiDi при создании опций. Обычно используется capability `webSocketUrl`; актуальный синтаксис зависит от версии Selenium:

```python
from selenium import webdriver
from selenium.webdriver.chrome.options import Options

options = Options()
options.enable_bidi = True
driver = webdriver.Chrome(options=options)
```

Библиотека получает endpoint из `driver.capabilities["webSocketUrl"]`. Selenium Manager подбирает совместимый драйвер.

## Стандартная привязка сессии

W3C WebDriver BiDi связывает сессию с WebSocket одним из двух способов:

| Endpoint | Смысл | Действия после handshake |
|---|---|---|
| `/session/{sessionId}` | WebSocket уже связан с существующей сессией | Endpoint считается pre-associated; `session.new` не нужен и запрещён |
| `/session` | WebSocket ещё не связан с сессией | Нужен успешный `session.new`; до него доступны статические команды и создание сессии |

При подключении к `/session/{sessionId}` клиент извлекает идентификатор сессии из пути и после успешного WebSocket handshake переходит в привязанное состояние. При подключении к `/session` клиент остаётся непривязанным. Ответ `session.new` обязан содержать непустой `sessionId`; только после его проверки клиент считает сессию привязанной.

### Почему в payload нет `sessionId`

Исходящая команда использует стандартный конверт `{id, method, params}`. Поле `sessionId` не добавляется в `params` и не является стандартным полем команды:

```json
{
  "id": 1,
  "method": "browsingContext.getTree",
  "params": {"maxDepth": 0}
}
```

Идентификатор сессии — opaque-строка, а не обязательно UUID: например, ChromeDriver может возвращать 32 шестнадцатеричных символа без дефисов. Идентификатор передаётся через путь `/session/{sessionId}` либо возвращается браузером в **результате** `session.new`. `BiDiClient` хранит эту привязку в своём состоянии. Отсутствие `sessionId` в исходящем payload нормально и соответствует стандарту.

### CDP не является BiDi

Пути `/devtools/browser` и `/devtools/page`, а также произвольные пути вроде `/bidi`, отклоняются с `ValueError`. Если `webSocketUrl` присутствует, но не является корректным BiDi URL, клиент не переходит к CDP-fallback: исправьте capability или передайте настоящий BiDi endpoint.

Для объекта Selenium источники проверяются в таком порядке:

1. `capabilities["webSocketUrl"]`;
2. `bidi_connection` как строка либо объект с `.url`/`.ws_url`.

Если вместо объекта драйвера передана строка, она проверяется напрямую как BiDi endpoint.

Если sessionId есть и в endpoint, и в `driver.session_id`, значения должны совпадать без учёта регистра. В логах и ошибках идентификатор в пути маскируется; credentials и query также не раскрываются.

## Строгие состояния клиента

`BiDiClient` не является простой обёрткой над WebSocket: он контролирует lifecycle и разрешённость команд.

| Состояние | Значение |
|---|---|
| `new` | Соединение ещё не устанавливалось |
| `connecting` | Выполняется WebSocket handshake |
| `connected` | WebSocket подключён к `/session`, но сессия не привязана |
| `ready` | Привязка подтверждена endpoint `/session/{sessionId}` или ответом `session.new` |
| `closing` | Выполняется `session.end` либо закрытие транспорта |
| `closed` | Клиент закрыт; повторный `connect()` запрещён |

В состоянии `connected` команды, требующие сессии, отклоняются с `BiDiSessionError`. Штатный сценарий — `session.status()` и затем `session_new()`. Повторный `session.new()` на привязанном WebSocket также запрещён. В состоянии `ready` доступны обёртки `session`, `browsingContext` и `script`.

Дополнительные гарантии:

- активный `connect()` идемпотентен, параллельные вызовы сериализуются;
- `close()` идемпотентен и ограничен по времени;
- один клиент не может привязаться к второй сессии;
- одновременные lifecycle-переходы `session.new`/`session.end` отклоняются;
- ответы сопоставляются с командами по `id`, поэтому out-of-order ответы допустимы;
- обрыв WebSocket немедленно завершает все ожидающие команды с `BiDiConnectionError`, не дожидаясь их таймаута;
- timeout и отмена задачи удаляют pending-запись и отменяют её future;
- некорректная структура ответа приводит к `BiDiProtocolError`.

Успешный `session.end()` снимает привязку и переводит клиент в `closing`; WebSocket после этого нужно закрыть. `BiDiSession.close()` делает это автоматически.

## Borrowed-сессия из Selenium

Сессия, полученная из Selenium `webSocketUrl`, считается **borrowed**: классическую WebDriver-сессию создал и завершает Selenium. `BiDiSession.close()` закрывает только свой WebSocket и не отправляет `session.end`.

```python
import asyncio

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

from browser_stealth.bidi import bidi_session


async def main() -> None:
    options = Options()
    options.enable_bidi = True
    driver = webdriver.Chrome(options=options)
    try:
        async with bidi_session(driver) as session:
            assert session.owns_session is False
            await session.navigate("https://example.com")
            title = await session.evaluate_value("document.title")
            print(title)

        # borrowed BiDiSession уже закрыл свой WebSocket, но driver остаётся рабочим
        driver.get("https://example.com/after-bidi")
        print(driver.current_url)
    finally:
        driver.quit()


asyncio.run(main())
```

`bidi_session(endpoint_or_driver, *, auto_create_session=False)` — асинхронный контекстный менеджер. При ошибке `start()` ресурсы очищаются, а исходное исключение пробрасывается. Успешный старт обязательно подтверждает endpoint командой `browsingContext.getTree(max_depth=0)`: пустой список контекстов допустим, ошибка команды означает неуспешный старт.

## Owned BiDi-only сессия

Endpoint `/session` можно использовать для создания отдельной BiDi-only сессии. Для этого явно включите `auto_create_session=True`:

```python
from browser_stealth.bidi import bidi_session


async def main() -> None:
    async with bidi_session(
        "ws://127.0.0.1:4444/session",
        auto_create_session=True,
    ) as session:
        assert session.owns_session is True
        # Если контекстов нет, navigate() создаст вкладку автоматически
        await session.navigate("about:blank")
        value = await session.evaluate_value("1 + 1")
        print(value)  # 2


asyncio.run(main())
```

При закрытии owned-сессии `BiDiSession` отправляет `session.end`, затем всегда закрывает транспорт и очищает `session_id` и `active_context_id`.

Сочетания endpoint и режима проверяются в конструкторе:

| Endpoint | `auto_create_session=True` | `auto_create_session=False` |
|---|---|---|
| `/session` | Owned-сессия через `session.new` | `BiDiSessionError` |
| `/session/{sessionId}` | `BiDiSessionError` | Borrowed/pre-associated сессия |
| Selenium driver с pre-associated `webSocketUrl` | `BiDiSessionError` | Borrowed-сессия |

Прямой pre-associated URL использует borrowed-поведение по умолчанию:

```python
from browser_stealth.bidi import bidi_session


async def main() -> None:
    endpoint = "wss://bidi.example/session/123e4567-e89b-12d3-a456-426614174000"
    async with bidi_session(endpoint) as session:
        await session.navigate("about:blank")


asyncio.run(main())
```

Важно: `BiDiClient.close()` сам не отправляет `session.end`, даже если клиент создал сессию через `session_new()`. Для owned lifecycle используйте `BiDiSession` либо явно вызовите `session_end()` перед закрытием клиента.

## Низкоуровневый `BiDiClient`

`BiDiClient` не поддерживает `async with`; используйте `try/finally` или высокоуровневый `bidi_session`.

```python
import asyncio

from browser_stealth.bidi import BiDiClient


async def main() -> None:
    client = BiDiClient("ws://127.0.0.1:4444/session")
    try:
        await client.connect()
        await client.session_status()
        await client.session_new({"alwaysMatch": {}})
        contexts = await client.browsing_context_get_tree(max_depth=0)
        print(len(contexts))
    finally:
        try:
            if client.session_bound and client.is_connected:
                await client.session_end()
        finally:
            await client.close()


asyncio.run(main())
```

`send_command(method, params=None, timeout=30.0)` возвращает содержимое поля `result`; пустой результат возвращается как `{}`. Ошибка браузера превращается в `BiDiCommandError`.

### Высокоуровневый API `BiDiSession`

| Метод | Фактическая сигнатура |
|---|---|
| `start()` | `async start() -> None` |
| `close()` | `async close() -> None` |
| `get_contexts()` | `async get_contexts() -> list[dict[str, object]]` |
| `new_tab()` | `async new_tab() -> str` |
| `close_tab()` | `async close_tab(context_id: str \| None = None) -> None` |
| `navigate()` | `async navigate(url: str, context_id: str \| None = None, wait: str = "complete") -> dict[str, object]` |
| `evaluate()` | `async evaluate(expression: str, context_id: str \| None = None, await_promise: bool = True) -> dict[str, object]` |
| `evaluate_value()` | `async evaluate_value(expression: str, context_id: str \| None = None) -> object` |
| `add_preload_script()` | `async add_preload_script(function_declaration: str, arguments: list[dict[str, object]] \| None = None, contexts: list[str] \| None = None, sandbox: str \| None = None) -> str` |
| `remove_preload_script()` | `async remove_preload_script(script_id: str) -> dict[str, object]` |

`active_context_id` выбирается из первого контекста верхнего уровня. `new_tab()` создаёт контекст и делает его активным. Если активного контекста нет, `navigate()` пытается получить дерево, а при его отсутствии создаёт вкладку. `evaluate()` без контекста выбрасывает `BiDiError`.

### Обёртки `BiDiClient`

| Метод | Фактическая сигнатура |
|---|---|
| `session_status()` | `async session_status(timeout: float = 30.0) -> dict[str, object]` |
| `session_new()` | `async session_new(capabilities: dict[str, object] \| None = None, timeout: float = 30.0) -> dict[str, object]` |
| `session_end()` | `async session_end(timeout: float = 5.0) -> dict[str, object]` |
| `session_subscribe()` | `async session_subscribe(events: list[str], contexts: list[str] \| None = None, timeout: float = 30.0) -> dict[str, object]` |
| `session_unsubscribe()` | `async session_unsubscribe(events: list[str], contexts: list[str] \| None = None, timeout: float = 30.0) -> dict[str, object]` |
| `browsing_context_get_tree()` | `async browsing_context_get_tree(max_depth: int \| None = None, root: str \| None = None, timeout: float = 30.0) -> list[dict[str, object]]` |
| `browsing_context_navigate()` | `async browsing_context_navigate(context: str, url: str, wait: str = "complete", timeout: float = 30.0) -> dict[str, object]` |
| `browsing_context_create()` | `async browsing_context_create(type: str = "tab", reference_context: str \| None = None, timeout: float = 30.0) -> dict[str, object]` |
| `browsing_context_close()` | `async browsing_context_close(context: str, timeout: float = 30.0) -> dict[str, object]` |
| `script_evaluate()` | `async script_evaluate(expression: str, target: dict[str, object], await_promise: bool = True, result_ownership: str = "none", timeout: float = 30.0) -> dict[str, object]` |
| `script_call_function()` | `async script_call_function(function_declaration: str, target: dict[str, object], arguments: list[dict[str, object]] \| None = None, await_promise: bool = True, result_ownership: str = "none", timeout: float = 30.0) -> dict[str, object]` |
| `script_add_preload_script()` | `async script_add_preload_script(function_declaration: str, arguments: list[dict[str, object]] \| None = None, contexts: list[str] \| None = None, sandbox: str \| None = None, timeout: float = 30.0) -> str` |
| `script_remove_preload_script()` | `async script_remove_preload_script(script: str, timeout: float = 30.0) -> dict[str, object]` |

## События

Обработчик регистрируется до подписки и может быть синхронным или асинхронным:

```python
import asyncio

from browser_stealth.bidi import bidi_session


async def main(driver) -> None:
    loaded = asyncio.Event()

    def on_load(params: dict[str, object]) -> None:
        print(params.get("url"))
        loaded.set()

    async with bidi_session(driver) as session:
        session.client.on("browsingContext.load", on_load)
        try:
            await session.client.session_subscribe(["browsingContext.load"])
            await session.navigate("https://example.com")
            await asyncio.wait_for(loaded.wait(), timeout=5.0)
        finally:
            await session.client.session_unsubscribe(["browsingContext.load"])
            session.client.remove_listener("browsingContext.load", on_load)


# main(driver) вызывается из асинхронного приложения с активным Selenium driver
```

`on(event_name, handler)` и `remove_listener(event_name, handler)` управляют локальными обработчиками. Они не заменяют BiDi-подписку `session.subscribe`/`session.unsubscribe`.

## Антидетект через preload script

```python
from browser_stealth import AntidetectConfig
from browser_stealth.bidi import apply_antidetect_bidi, bidi_session


async def main(driver) -> None:
    async with bidi_session(driver) as session:
        script_id = await apply_antidetect_bidi(
            session,
            AntidetectConfig.preset_stealth_selenium(),
        )
        # Preload применяется к новым документам и вкладкам
        tab_id = await session.new_tab()
        await session.navigate("https://example.com", context_id=tab_id)

        # Когда маскировка больше не нужна
        await session.remove_preload_script(script_id)


# main(driver) вызывается из асинхронного приложения с активным Selenium driver
```

Фактическая сигнатура: `apply_antidetect_bidi(session_or_client, config=None, *, contexts=None, sandbox=None) -> str`. Функция принимает активный `BiDiSession` или `BiDiClient` и возвращает идентификатор preload script. Уже загруженный документ preload script не изменяет: для применения маскировки создайте новую вкладку или выполните новую навигацию после регистрации.

## Capability report

```python
from browser_stealth.bidi import bidi_session, get_bidi_capability_report


async def main(driver) -> None:
    async with bidi_session(driver) as session:
        report = await get_bidi_capability_report(session)
        print(report.model_dump_json(indent=2))
        for operation in report.operations:
            print(operation.method, operation.status)


# main(driver) вызывается из асинхронного приложения с активным Selenium driver
```

Сигнатура:

```python
async def get_bidi_capability_report(
    target: BiDiSession | BiDiClient,
    *,
    probe_side_effects: bool = False,
    timeout: float = 5.0,
) -> BiDiCapabilityReport: ...
```

Отчёт содержит неизменяемые Pydantic-модели `BiDiCapabilityReport` и `BiDiOperationReport`. `schema_version` равен `1`; `session_bound` отражает подтверждённую привязку. В `declared_capabilities` попадают только строковые `browserName`, `browserVersion` и `platformName`. Сырой WebSocket URL, `sessionId`, credentials, query, fragment, stacktrace, произвольные capabilities и исходные сообщения браузера в отчёт не включаются. `detail` формируется из безопасного шаблона и проверенного кода ошибки.

### Безопасные пробы по умолчанию

При `probe_side_effects=False` выполняются только:

- `session.status`;
- `browsingContext.getTree(max_depth=0)`;
- `script.evaluate("1 + 1")` и `script.callFunction("() => 1 + 1")`, если доступен контекст.

`session.new` никогда не вызывается как проба: он отмечается `supported` только по факту создания сессии этим клиентом. Ошибка уже выполненного `session.new` сохраняется как `unsupported` или `failed` без повторной команды. `session.end` также никогда не вызывается как проба. Без побочных проб операции создания/закрытия вкладки, навигации, подписки/отписки и добавления/удаления preload script остаются `unknown`.

При `probe_side_effects=True` report дополнительно проверяет временную вкладку, навигацию на `about:blank`, подписку/отписку `browsingContext.load` и добавление/удаления пустого preload script. Временные ресурсы закрываются и удаляются; ошибки очистки попадают в `warnings`. Включайте этот режим только там, где допустимы временные изменения состояния браузера. `timeout` применяется к каждой пробе отдельно.

### `unknown` не означает `unsupported`

| Статус | Значение |
|---|---|
| `supported` | Операция успешно выполнена либо подтверждена lifecycle-фактом |
| `unsupported` | Backend явно вернул `unknown command` или `unsupported operation` |
| `unknown` | Проверка не проводилась: нет контекста/prerequisite, побочные пробы отключены либо операцию нельзя безопасно использовать как пробу |
| `failed` | Проверка проводилась, но завершилась ошибкой аргументов, отсутствующим frame/session, timeout, disconnect или нарушением протокола |

`invalid argument`, `no such frame` и `invalid session id` не классифицируются как `unsupported`. Поле `implemented=True` означает, что в библиотеке есть обёртка, а не что конкретный браузер поддерживает метод. `evidence` принимает значения `probe`, `lifecycle` или `none`, а `side_effecting` описывает потенциальную побочность операции независимо от выбранного режима проверки.

## Исключения

Все BiDi-ошибки наследуются от `BiDiError`.

| Исключение | Когда возникает |
|---|---|
| `BiDiConnectionError` | Не удалось подключиться, транспорт разорван, клиент не подключён или закрыт |
| `BiDiTimeoutError` | Истёк timeout команды |
| `BiDiSessionError` | Нарушён lifecycle, нет привязки, повторный `session.new`, несовместимый режим endpoint |
| `BiDiProtocolError` | Некорректная структура ответа либо отсутствует обязательный идентификатор |
| `BiDiCommandError` | Браузер вернул BiDi error; доступны `error_code`, `message` и `data` |
| `ValueError` | Endpoint не проходит строгую валидацию или конфликтует с `driver.session_id` |

## Реальнобраузерная проверка

Conformance для Chrome и Firefox использует Selenium с `enable_bidi=True`, Selenium Manager и локальный `LocalTestServer`. Тесты помечаются одновременно `e2e` и `bidi`; быстрый набор запускается без браузеров. Команды и матрица описаны в [Автотестировании и моках](testing.md#8-conformance-bidi).
