# Биомеханика и действия человека (humanize)

Модуль `browser_stealth.humanize` предназначен для генерации физиологически достоверных действий человека при автоматизации браузеров.

---

## 1. Модель движения мыши WindMouse (`WindMouseGenerator`)

В отличие от простых прямых линий или примитивных сплайнов, `WindMouseGenerator` моделирует физику реальной кисти руки:
* **Гравитация (`gravity`):** Сила притяжения курсора к целевой точке.
* **Мышечный шум (`wind`):** Случайные колебания и микродрожания мышц руки.
* **Инерция и максимальный шаг (`max_step`):** Ограничение максимальной скорости перемещения.
* **Зона замедления (`target_area`):** Физиологическое притормаживание кисти при приближении к элементу.

```python
from browser_stealth.humanize.math_utils import WindMouseGenerator

generator = WindMouseGenerator(
    gravity=9.0,
    wind=3.0,
    max_step=12.0,
    target_area=8.0,
)

# Генерация точек траектории с задержками между ними
start = (100, 100)
end = (800, 500)
trajectory = generator.generate(start, end)

for x, y, delay in trajectory:
    # x, y - экранные координаты
    # delay - микропауза перед следующим шагом (в секундах)
    pass

# bounds удерживает боковой дрейф внутри прямоугольника
# (x_min, y_min, x_max, y_max) — курсор не уходит в соседний элемент
trajectory = generator.generate(start, end, bounds=(100, 95, 800, 105))
```

Параметр `bounds` пробрасывают `async_move_mouse`, `async_click`,
Selenium `move_mouse` и `click`, поэтому защита работает и на уровне готовых
действий.

---

## 2. Кубические кривые Безье (`BezierCurveGenerator`)

Альтернативный генератор гладких сглаженных кривых с динамическим разбросом контрольных точек.

```python
from browser_stealth.humanize.math_utils import BezierCurveGenerator

bezier = BezierCurveGenerator(deviation=50, num_points=35)
points = bezier.generate((50, 50), (600, 400))
```

---

## 3. Человекоподобный ввод текста (`type_text`, `async_type_text`)

Симулирует реальный набор текста человеком:
* Переменная пауза между клавишами по Гауссову распределению (`JitterDelayGenerator`).
* Случайные опечатки на соседних клавишах раскладки клавиатуры (`KeyboardTypoGenerator`).
* Естественная реакция на опечатку: пауза осознания, стирание клавишей `Backspace` и ввод верного символа.

```python
from browser_stealth.humanize.actions import async_type_text

# Асинхронный набор текста в Playwright / nodriver
await async_type_text(
    page,
    "input[name='q']",
    "Купить авиабилеты онлайн",
    error_rate=0.08,
)
```

Заранее оценить время ввода позволяет `estimate_typing_duration()` — её удобно
использовать для расчёта внешних таймаутов:

```python
from browser_stealth import estimate_typing_duration

timeout = estimate_typing_duration("Купить авиабилеты онлайн") * 1.5
```

Если `paste_threshold=None` и расчётное время посимвольного набора превышает
60 секунд, библиотека пишет информационное сообщение в лог.

---

## 4. Мобильные тач-жесты (`TouchGestureGenerator`)

Поддержка мобильной автоматизации:
* `async_touch_tap` — тап пальцем с учетом пятна контакта и микросмещения.
* `async_touch_swipe` — свайп по экрану с ускорением и замедлением (инерция тачпада).

```python
from browser_stealth.humanize.actions import async_touch_swipe, async_touch_tap

# Тап пальцем по экрану
await async_touch_tap(page, x=200, y=450)

# Свайп снизу вверх (скролл ленты)
await async_touch_swipe(page, start=(250, 700), end=(250, 200), steps=25)

# Тап/свайп внутри компактного элемента: bounds не даёт
# микросдвигу и изгибу траектории выйти в соседний пункт меню
await async_touch_tap(page, x=200, y=163, bounds=(100, 135, 300, 165))
await async_touch_swipe(page, start=(110, 150), end=(290, 150), bounds=(100, 135, 300, 165))
```

---

## 5. Ввод в controlled inputs React/Vue (`safe_dom_insert_text`)

В SPA присваивание `element.value` может быть сброшено Virtual DOM. Для таких
полей используйте `safe_dom_insert_text` (алиас `async_safe_insert_text`):
функция берёт нативный setter из прототипа, отправляет `beforeinput` с
`insertFromPaste`, затем `input` и `change`.

```python
from browser_stealth import async_safe_insert_text, async_type_text

await async_safe_insert_text(tab, "textarea[name='answer']", "Текст ответа")

# Для обычного набора оставьте react_fallback=True (по умолчанию),
# чтобы после ввода выполнялась DOM-сверка controlled input.
await async_type_text(tab, "input[name='email']", "user@example.com")
```

`react_fallback=False` отключает финальную DOM-сверку и оставляет только
посимвольный ввод.

## 6. Обход Cloudflare Turnstile (`solve_cf_turnstile`)

Интеллектуальный механизм обнаружения и решения интерактивных капч Cloudflare:
1. Поиск iframe с виджетом `challenges.cloudflare.com`.
2. Ожидание готовности чекбокса.
3. Плавное наведение курсора через `WindMouseGenerator`.
4. Естественный клик и подтверждение прохождения проверки (`is_cf_turnstile_solved`).

```python
from browser_stealth.humanize.turnstile import solve_cf_turnstile

# Решение Turnstile на странице
solved = await solve_cf_turnstile(page, timeout=15.0)
if solved:
    print("Turnstile успешно пройден!")
```
