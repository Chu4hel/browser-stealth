# Биомеханика и действия человека (humanize)

Модуль `browser_stealth.humanize` предназначен для генерации физиологически достоверных действий человека при автоматизации браузеров.

---

## 1. Модель движения мыши WindMouse (`WindMouseGenerator`)

В отличие от простых прямых линий или примитивных сплайнов, `WindMouseGenerator` моделирует физику реальной кисти руки:
* **Гравитация (`gravity`):** Сила притяжения курсора к целевой точке.
* **Мышечный шум (`wind`):** Случайные колебания и микродрожания мышц руки.
* **Инерция и максимальный шаг (`max_step`):** Ограничение максимальной скорости перемещения.
* **Зона замедления (`target_area`):** Физиологическое притормаживание кисти при приближении к элементу.

--8<-- "examples/humanize_windmouse.py"

Параметр `bounds` пробрасывают `async_move_mouse`, `async_click`,
Selenium `move_mouse` и `click`, поэтому защита работает и на уровне готовых
действий.

### Проверка перекрытия перед кликом

`async_click` поддерживает opt-in hit-test через `document.elementFromPoint`.
Проверка выполняется после перемещения курсора и паузы, непосредственно перед
физическим нажатием. Цель считается доступной, если верхний элемент — это
`selector` или его потомок.

```python
from browser_stealth import async_click

result = await async_click(
    page,
    selector="#submit",
    hit_test=True,
    on_intercept="return",
)
if not result.clicked:
    print(result.status, result.reason, result.top_element)
```

При `on_intercept="raise"` отказ поднимает `ClickInterceptedError`, а результат
доступен в `exc.result`. Статусы отказа: `intercepted`, `target_not_found` и
`outside_viewport`. При включённом hit-test selector обязателен даже вместе с
явными `x/y`. Курсор к моменту отказа уже может быть перемещён, но mouse-события
нажатия не отправляются. Ошибки `evaluate` не подавляются; retry, прокрутка и
закрытие overlay остаются на стороне вызывающего кода.

---

## 2. Кубические кривые Безье (`BezierCurveGenerator`)

Альтернативный генератор гладких сглаженных кривых с динамическим разбросом контрольных точек.

--8<-- "examples/humanize_bezier.py"

---

## 3. Человекоподобный ввод текста (`type_text`, `async_type_text`)

Симулирует реальный набор текста человеком:
* Переменная пауза между клавишами по Гауссову распределению (`JitterDelayGenerator`).
* Случайные опечатки на соседних клавишах раскладки клавиатуры (`KeyboardTypoGenerator`).
* Естественная реакция на опечатку: пауза осознания, стирание клавишей `Backspace` и ввод верного символа.

--8<-- "examples/humanize_typing.py"

Заранее оценить время ввода позволяет `estimate_typing_duration()` — её удобно
использовать для расчёта внешних таймаутов:

--8<-- "examples/humanize_typing_duration.py"

Если `paste_threshold=None` и расчётное время посимвольного набора превышает
60 секунд, библиотека пишет информационное сообщение в лог.

---

## 4. Мобильные тач-жесты (`TouchGestureGenerator`)

Поддержка мобильной автоматизации:
* `async_touch_tap` — тап пальцем с учетом пятна контакта и микросмещения.
* `async_touch_swipe` — свайп по экрану с ускорением и замедлением (инерция тачпада).

--8<-- "examples/humanize_touch.py"

---

## 5. Ввод в controlled inputs React/Vue (`safe_dom_insert_text`)

В SPA присваивание `element.value` может быть сброшено Virtual DOM. Для таких
полей используйте `safe_dom_insert_text` (алиас `async_safe_insert_text`):
функция берёт нативный setter из прототипа, отправляет `beforeinput` с
`insertFromPaste`, затем `input` и `change`.

--8<-- "examples/humanize_controlled_inputs.py"

`react_fallback=False` отключает финальную DOM-сверку и оставляет только
посимвольный ввод.

## 6. Обход Cloudflare Turnstile (`solve_cf_turnstile`)

Интеллектуальный механизм обнаружения и решения интерактивных капч Cloudflare:
1. Поиск iframe с виджетом `challenges.cloudflare.com`.
2. Ожидание готовности чекбокса.
3. Плавное наведение курсора через `WindMouseGenerator`.
4. Естественный клик и подтверждение прохождения проверки (`is_cf_turnstile_solved`).

--8<-- "examples/humanize_turnstile.py"

---

## 7. Программный курсор внутри страницы (`VirtualCursor`)

`VirtualCursor` рисует SVG-стрелку и короткий след последних позиций прямо в
веб-странице. Он не перемещает системный указатель, не создаёт mouse-события и
не перехватывает реальные клики: корневой SVG имеет `pointer-events: none`.
Overlay работает в headed и headless Chromium; в headless его видно на скриншотах,
в screencast и через DOM.

Поддерживаются async Playwright `Page` и nodriver `Tab`. Объекты Camoufox с
Playwright API работают автоматически. Selenium и WebDriver BiDi пока не
поддерживаются.

### Playwright

--8<-- "examples/humanize_virtual_cursor_playwright.py"

### nodriver

--8<-- "examples/humanize_virtual_cursor_nodriver.py"

### API и координаты

* `install()` регистрирует создание overlay для новых документов и сразу
  применяет его к текущему. Повторный вызов идемпотентен и переносит последнее
  состояние Python-объекта в документ.
* `move_to(x, y)` задаёт конечные CSS-пиксели viewport; кончик стрелки находится
  в `(x, y)`. В скрытом состоянии позиция меняется, но видимый след не растёт.
* `show()` / `hide()` управляют видимостью без изменения позиции и очищают старый
  след.
* `remove()` удаляет overlay и запрещает его создание в будущих документах.
  Метод идемпотентен и терминален; `async with` вызывает его автоматически.
* `trail_length` — целое число от 2 до 100. `bool`, нечисловые координаты, `NaN`
  и бесконечности отклоняются. Каждый браузерный вызов ограничен `timeout`,
  по умолчанию 5 секунд.

После navigation/reload preload сначала создаёт курсор с начальными параметрами
конструктора; следующий вызов API применяет последнее сохранённое состояние.
В одном документе допустим один активный курсор. Второй handle получает
`RuntimeError`, а удалённый страницей узел восстанавливается следующим вызовом.

Плавное движение не встроено: вызывающий код может последовательно передавать
точки из `WindMouseGenerator` или `BezierCurveGenerator`, а overlay будет
отображать их и формировать след.

### Ограничения

Overlay создаётся только в верхнем документе, без дублирования в iframe.
Playwright не умеет удалять init scripts, поэтому cleanup оставляет безвредный
token-bound tombstone до закрытия страницы. В nodriver `ScriptIdentifier`
удаляется при той же CDP-сессии; после её смены используется token-bound
tombstone, и исходный preload может остаться неактивным до закрытия вкладки.

Это обычный DOM/SVG, а не маскировка: страница может обнаружить маркер
`data-bs-overlay="virtual-cursor"`, mutation или стили и удалить узел. Скрыть
overlay от страницы нельзя. `inspect.snapshot()` и `inspect.find()` исключают
служебный курсор из семантических результатов, но скриншоты его сохраняют.
