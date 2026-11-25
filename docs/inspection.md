# Инспекция страницы (inspect)

Модуль `browser_stealth.inspect` даёт ИИ-агенту и разработчику «глаза» на
антидетект-браузер: компактное описание того, что находится на странице, без
передачи сырого HTML. Все функции только читают состояние — клики и ввод
остаются за [`humanize`](humanize.md), чтобы события были настоящими
(`isTrusted=true`) и не выдавали автоматизацию.

```python
from browser_stealth import inspect, nodriver_session

async with nodriver_session() as browser:
    tab = await browser.get("https://example.com/login")
    page = await inspect.snapshot(tab, max_nodes=50)
    buttons = await inspect.find(tab, role="button", text="Войти")
```

## Зачем не `outerHTML`

Полный HTML занимает десятки тысяч токенов, содержит скрипты, стили и служебную
разметку. Для агента полезны только интерактивные и структурные узлы: роль,
доступное имя, селектор, координаты и видимость. Такой снимок в 50–200 раз
компактнее и стабильнее: модель оперирует кнопками и полями, а не дивами.

## `snapshot`

```python
page = await inspect.snapshot(
    tab,
    max_nodes=200,  # ограничение размера ответа
    include_hidden=False,  # невидимые элементы по умолчанию скрыты
    text_limit=120,  # обрезка текста узла
)
```

Возвращает словарь:

```python
{
    "url": "https://example.com/login",
    "title": "Вход",
    "viewport": {"width": 1280, "height": 720, "scrollX": 0, "scrollY": 0},
    "total": 2,
    "truncated": False,
    "nodes": [
        {
            "tag": "button",
            "role": "button",
            "name": "Войти",
            "text": "Войти",
            "selector": "#login",
            "attrs": {"id": "login", "type": "submit"},
            "box": [940, 512, 120, 40],
            "visible": True,
            "enabled": True,
        },
    ],
}
```

* `role` — явная роль (`role=`) или вычисленная по тегу и `type`.
* `name` — доступное имя: `aria-label`, `alt`, `title`, `placeholder`,
  подпись кнопки или текст ссылки.
* `selector` — CSS-путь: `#id`, если он безопасен, иначе цепочка тегов с
  `:nth-child` до 4 уровней. Его можно сразу передать в `tab.select` или
  `humanize.async_click(tab, selector=...)`.
* `box` — `[x, y, width, height]` в координатах viewport.
* `visible`, `enabled` — видимость и доступность элемента.

### Безопасность значений полей

`snapshot()` и `find()` по умолчанию редактируют секреты. Живые значения
`input`, `textarea`, выбранные опции `select` и `contenteditable`, а также
`attrs.value` заменяются на `[HIDDEN]`. URL очищаются от userinfo и fragment,
чувствительные query-параметры маскируются. Режим задаётся через
`redaction_policy`:

```python
from browser_stealth import RedactionPolicy, inspect

safe = await inspect.snapshot(tab)  # все значения полей скрыты
visible = await inspect.snapshot(
    tab,
    redaction_policy=RedactionPolicy(field_mode="redacted"),
)
```

* `hidden` — безопасный режим по умолчанию: значения всех полей скрыты.
* `redacted` — явный opt-in: обычные значения видны, а password/token/cookie/
  authorization/API-key и другие распознанные секреты маскируются.
* `all` — явный небезопасный opt-in: значения полей раскрыты. URL и остальные
  тексты по-прежнему редактируются.

`find()` сначала ищет по исходным значениям и только затем редактирует результат,
поэтому поиск скрытого значения продолжает работать. `RedactionPolicy(enabled=False)`
полностью отключает редактирование и должен использоваться только осознанно.
`frames()`, `collect_page_failure_context()`, скриншоты и MHTML не редактируются
этой политикой.

Это защита от известных каналов утечки, а не стопроцентная гарантия для
произвольного текста. Секрет может оказаться в path, `id`, `name`, `selector`,
нестандартном атрибуте или тексте страницы. Для LLM, логов и артефактов не
включайте исходные секреты в данные: постфактум их нельзя надёжно распознать.

В снимок попадают ссылки, кнопки, поля ввода, `select`, `textarea`, `summary`,
`label`, элементы с `role`/`onclick`/`contenteditable`, заголовки `h1`–`h6` и
`iframe[src]`.

## `find`

Поиск по тексту, роли или CSS-селектору. Текст сравнивается без учёта регистра
по `name` и `text`; `exact=True` требует полного совпадения.

```python
buttons = await inspect.find(tab, role="button", text="Войти")
await async_click(tab, selector=buttons[0]["selector"])

links = await inspect.find(tab, selector="nav", text="Каталог", limit=5)
```

Без критериев (`text`, `role`, `selector`) функция поднимает `ValueError` —
для полного обзора используйте `snapshot`.

## `async_find_cascade`

Когда после A/B-теста селекторы меняются, последовательные `tab.select()` с
таймаутами накапливают секунды ожидания. `async_find_cascade` проверяет весь
список CSS-селекторов одним JavaScript-вызовом `document.querySelector` и
получает Element только для сработавшего варианта:

```python
from browser_stealth import inspect

element, matched = await inspect.async_find_cascade(
    tab,
    ["[data-qa='submit']", "button[type='submit']"],
    text_markers=["Отправить"],
)
print(matched)  # например, "button[type='submit']" или "text:Отправить"
```

Текстовый fallback использует `safe_find` и не обходит кросс-доменные iframe.

## `audit_selectors`

Selector Doctor проверяет словарь селекторов на живой странице и возвращает
статус и задержку каждого варианта:

```python
report = await inspect.audit_selectors(
    tab,
    {
        "submit": ["[data-qa='submit']", "button[type='submit']"],
        "search": ["[data-qa='search-input']", "input[type='search']"],
    },
)
# {"submit": {"status": "ok", "primary": ..., "matched_by": ..., "latency_ms": 1.2}}
```

Статусы: `ok` — сработал primary, `fallback` — запасной селектор, `missing` —
ничего не найдено.

## `collect_page_failure_context`

Вызывайте из `except`, чтобы сохранить контекст сбоя без падения диагностики:

```python
try:
    await action()
except Exception:
    context = await inspect.collect_page_failure_context(tab)
    print(context["page_url"], context["has_captcha"], context["visible_modals"])
```

Возвращает URL, заголовок, `h1`, тексты видимых модалок, признаки формы
логина, капчи и архива вакансии, а также сниппет текста страницы.

## `screenshot`

```python
png_path = await inspect.screenshot(tab, "artifacts/login.png")
full = await inspect.screenshot(tab, "artifacts/full.jpeg", full_page=True, image_format="jpeg")
```

Снимок делается штатным CDP-методом `Page.captureScreenshot`, не меняет
фингерпринт страницы и полезен, когда семантика не описывает вёрстку:
изображения, canvas, сложные сетки. Для визуальной проверки лучше запускать
браузер в headed-режиме: `headless=True` меняет поверхность фингерпринта.

## `save_mhtml`

```python
archive = await inspect.save_mhtml(tab, "artifacts/page.mhtml")
```

Сохраняет оффлайн-архив страницы через CDP `Page.captureSnapshot(format="mhtml")`:
в один файл попадают HTML, стили, изображения и вложенные фреймы. Это удобно для
архивации доказательств, разбора инцидентов и просмотра страницы без сети.

Архив не заменяет `snapshot` для анализа: он тяжёлый и не структурирован под
ИИ. Выгрузка медиа (`<video>`, аудио, lazy-load галереи) в MHTML не входит — для
неё нужна отдельная логика под конкретный сайт. Для быстрой отладки без архива
достаточно `tab.get_content()` и `inspect.screenshot`.

Если нужны сырые байты без записи на диск, используйте
`await inspect.capture_page_snapshot_mhtml(tab)`.

## `captcha_snapshot` и HITL

Графическая капча снимается из уже загруженного `<img>` через Canvas и base64:
повторного HTTP-запроса нет, поэтому сервер не аннулирует токен.

```python
from browser_stealth import captcha, inspect

state = await captcha.detect_hh_captcha(tab)
if state["found"]:
    snapshot = await captcha.captcha_snapshot(tab)
    await captcha.save_captcha_snapshot(tab, "artifacts/captcha.png")
    solved = await captcha.wait_for_manual_captcha_resolution(tab, timeout=180)
```

`wait_for_manual_captcha_resolution` опрашивает страницу и вызывает
`on_status(status)` после каждой проверки; колбэк может быть sync или async.
Для диагностики сбоев используйте `inspect.collect_page_failure_context`.

## `frames`

```python
tree = await inspect.frames(tab)
for frame in tree:
    print(frame["depth"], frame["url"], frame["security_origin"])
```

Возвращает плоское дерево фреймов с `id`, `parent_id`, `url`, `name`,
`security_origin` и `depth`. Обход содержимого фреймов не выполняется: как и в
`safe_find`, кросс-доменные iframe не опрашиваются, чтобы не ловить CDP-ошибку
`'DOM.getDocument' wasn't found`. Наличие `depth > 0` подсказывает агенту, что
часть интерфейса (оплата, вход, виджет) находится за пределами основного
документа.

## Ошибки

Все функции поднимают `browser_stealth.InspectionError`, если вкладка
недоступна, CDP-вызов завершился ошибкой или вернул неожиданный формат. Это
позволяет агенту отличить «на странице нет кнопки» от «браузер умер».
