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

--8<-- "examples/humanize_hit_test.py"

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

### Обобщённый детект капч (`detect_captcha`)

`detect_captcha(tab)` возвращает `CaptchaInfo(vendor, state)` или `None`, если капчи
нет. Поддерживаются Cloudflare Turnstile, hCaptcha, reCAPTCHA, GeeTest и BotDetect:
Turnstile определяется существующим `detect_cf_turnstile`, остальные вендоры — по
DOM-маркерам и заполненным response-токенам.

```python
from browser_stealth import CaptchaState, CaptchaVendor, detect_captcha

info = await detect_captcha(tab)
if info and info.vendor is CaptchaVendor.HCAPTCHA and info.state is CaptchaState.SOLVED:
    ...  # токен получен, форму можно отправлять
```

Состояния: `present` — виджет на странице, `challenge` — открыт интерактивный
челлендж (Turnstile), `solved` — токен решения уже заполнен.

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

---

## 8. Строгие локаторы и действия (`LocatorSpec`, `human_*`)

Для безопасного и предсказуемого взаимодействия используйте типизированные
локаторы [`LocatorSpec`](api.md) и строгие действия `human_click`, `human_type`,
`human_hover`, `human_drag`, `human_scroll_to`. Они проверяют уникальность
кандидата, поддерживают контролируемый healing, явные `FrameSpec` и возвращают
структурированный `ActionResult` без раскрытия чувствительных данных.

--8<-- "examples/humanize_locators.py"

### Перетаскивание на смещение (`human_drag_offset`)

`human_drag` требует target-элемент, а слайдер-пазл отпускается в точке, которой
нет в DOM. Для таких задач используйте `human_drag_offset(page, x, y, dx, dy)`:
курсор едет в точку нажатия, кнопка зажимается, WindMouse протаскивает её на
`(dx, dy)`, затем пауза досыпания и отпускание. Возвращается `DragOffsetResult`
с точкой нажатия, смещением, конечной точкой и фактическими задержками.

```python
from browser_stealth import human_drag_offset

result = await human_drag_offset(tab, x=412, y=318, dx=86, dy=0, settle_ms=140)
assert (result.end_x, result.end_y) == (498, 318)
```

`hold_time` задаёт диапазон паузы между нажатием и началом движения, а
`settle_ms` — паузу перед отпусканием.

### Поиск через `VisionProvider`

При передаче `VisualQuery` резолвер снимает viewport, вызывает явный
`VisionProvider` в пределах общего deadline и подтверждает центр совпадения
через DOM hit-test:

--8<-- "examples/humanize_vision.py"

---

## 9. Ожидание готовности SPA-страницы (`wait_for_page_ready`)

`wait_for_page_ready()` поллит `document.readyState`, наличие непустого `document.body`, появление хотя бы одного из `expected_selectors` и при `check_anti_bot=True` периодически проверяет антибот-челленджи (включая Cloudflare Turnstile и image-капчи). Параметр `quiet_ms` добавляет ожидание тишины DOM: страница считается готовой только после того, как `MutationObserver` не видел изменений указанное число миллисекунд (0 — не ждать, поведение по умолчанию):

--8<-- "examples/humanize_page_ready.py"

Возвращаемая модель `PageReadyResult` поддерживает приведение к `bool` (`if await wait_for_page_ready(...):`) и содержит поля `ready`, `ready_state`, `has_body`, `matched_selector`, `quiet_ms`, `anti_bot_detected`, `anti_bot_kind`, `timed_out`, `elapsed_ms`. Параметры `raise_on_timeout=True` и `raise_on_anti_bot=True` позволяют сразу прерывать ожидание исключением (`BrowserSessionTimeoutError` / `BrowserStealthError`).

---

## 10. Декларативное закрытие фоновых оверлеев (`dismiss_overlays`)

`dismiss_overlays()` (алиас `async_dismiss_overlays`) безопасно закрывает мешающие промо-окна, cookie-баннеры и модальные оверлеи на страницах Playwright и nodriver, не затрагивая защищённые целевые формы:

--8<-- "examples/humanize_overlays.py"

Сначала функция ищет кнопки закрытия по селекторам (`close_selectors`) и тексту (`close_texts`), а при отсутствии защищённых форм может использовать клик по безопасному краю backdrop или клавишу `Escape`. Результат возвращается в модели `OverlayDismissResult`.

---

## 11. Асинхронный автообработчик диалогов (`async_enable_auto_dialog_handler`)

`async_enable_auto_dialog_handler()` — асинхронная надстройка над `enable_auto_dialog_handler`: она сначала подключает обработчик, а затем для вкладки nodriver отправляет CDP-команду `Page.enable()`, чтобы диалоги перехватывались сразу. Для страниц Playwright и вкладок nodriver доступен и синхронный вариант. Возвращает `True`, если обработчик был установлен при этом вызове.

---

## 12. Структура пакета `humanize.pointer`

Действия мыши разложены по подмодулям, чтобы протокол hit-test, бэкенды и сценарии менялись независимо:

| Модуль | Ответственность |
|---|---|
| `move.py` | `async_move_mouse`, `async_scroll_to` и синхронные `move_mouse`, `scroll_to` |
| `click.py` | `async_click`: наведение, hit-test, нажатие и удержание |
| `drag.py` | `human_drag_offset`: перетаскивание на смещение |
| `_hit_probe.py` | JavaScript hit-test и разбор его ответа |
| `_backends.py` | Диспетчер Playwright/nodriver и низкоуровневые press/release/move/scroll |
| `_trajectory.py` | Точки траектории WindMouse и Безье в форме (x, y, задержка) |
| `_mouse_state.py` | Память позиции курсора между действиями |
| `actions.py` | Фасад реэкспорта: публичные импорты не изменились |

Новый бэкенд добавляется классом с интерфейсом `MouseBackend` в `_backends.py` и одной записью в реестре — сценарии клика и drag при этом не меняются.

