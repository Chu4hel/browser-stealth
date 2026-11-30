# Синтез цифровой личности (fingerprint)

Модуль `browser_stealth.fingerprint` обеспечивает генерацию физически непротиворечивых параметров оборудования и окружения.

---

## 1. Синтезатор отпечатков (`FingerprintSynthesizer`)

Генерирует согласованный профиль, где все параметры соответствуют реальному сочетанию железа и ОС:
* Видеокарта (WebGL Vendor, Renderer, ANGLE D3D11 строки для Windows, Metal для macOS, Mesa для Linux).
* Разрешение экрана и доступная область (с учётом высоты панели задач Windows / macOS Dock).
* Субпиксельный шум WebAudio API и Canvas.
* Реалистичные списки аудио- и видеоустройств (`navigator.mediaDevices`).

Публичный метод синтеза — `synthesize()`. Режим `procedural` работает без опционального ML-провайдера и делает пример полностью офлайн.

--8<-- "examples/fingerprint_synthesize.py"

---

## 2. Экспорт в `AntidetectConfig`

Сгенерированный отпечаток преобразуется в конфигурацию антидетекта. В Playwright её применяют к `BrowserContext` до `new_page()`.

--8<-- "examples/fingerprint_to_antidetect.py"

---

## 3. Интеграция с BrowserForge (ML-моделирование)

С extra `fingerprint` библиотека может использовать байесовскую модель распределения реальных отпечатков:

```bash
uv add "browser-stealth[fingerprint]"
# или
pip install "browser-stealth[fingerprint]"
```

`BrowserForgeProvider` находится в подпакете `browser_stealth.fingerprint.external` и не реэкспортируется из корневого `browser_stealth` или `browser_stealth.fingerprint`.

--8<-- "examples/fingerprint_browserforge.py"

Метод `generate()` принимает опциональный `seed` и возвращает `FingerprintProfile` — тот же формат, что у `FingerprintSynthesizer`, поэтому профиль сразу подходит для `to_antidetect_config()`.
