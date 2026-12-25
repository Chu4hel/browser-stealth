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

Поддерживаются `browserforge` 1.x и 2.x: в 2.x `seed` передаётся напрямую в `Generator(seed=...)` (собственный PRNG библиотеки), в 1.x используется прежний `FingerprintGenerator` с детерминированным seed через модуль `random`.

---

## 4. Нативный C++ спуфинг (`fingerprint-chromium` / `chromium_cpp`)

Классический JS monkey-patching (`Object.defineProperty`, обёртки вокруг `HTMLCanvasElement`, WebGL и `AudioContext`) может обнаруживаться строгими антифрод-системами: они проверяют консистентность нативных прототипов, рендеринг внутри Web Workers и соответствие системных характеристик движку. Когда сайты не доверяют синтетическому JS-отпечатку, используется патченная сборка `adryfish/fingerprint-chromium`, которая подменяет отпечаток на уровне C++ внутри самого Chromium.

Модуль `browser_stealth.fingerprint.chromium_cpp` (реэкспортируется из `browser_stealth.fingerprint`) автоматизирует поиск, установку и передачу CLI-флагов этой сборки.

### Автопоиск и автоустановка

* `discover_fingerprint_chromium_executable(custom_path=..., extra_search_dirs=...)` ищет бинарник по приоритету:
  1. Явный `custom_path` (файл или директория);
  2. Переменная окружения `FINGERPRINT_CHROMIUM_PATH`;
  3. Локальные каталоги (`./fingerprint-chromium`, `./browsers/fingerprint-chromium`, `./bin/fingerprint-chromium` и `extra_search_dirs`);
  4. Общий каталог устройства (`get_default_fingerprint_chromium_dir()`: `%LOCALAPPDATA%/fingerprint-chromium` на Windows, `~/.local/share/fingerprint-chromium` на POSIX), а также `C:\fingerprint-chromium`, `D:\fingerprint-chromium`, `/opt/fingerprint-chromium` и `PATH`.
* `install_fingerprint_chromium(target_dir=None, *, force=False, progress_callback=None, timeout=60.0)` скачивает последний релиз `adryfish/fingerprint-chromium` с GitHub Releases (поддерживаются Windows x64 `.zip` и Linux x86_64 `.tar.xz`) и распаковывает его в общий каталог устройства или указанную директорию.

### Версии и управление сборками

Каждая сборка ставится в отдельный каталог `<каталог>/<tag>` (например, `%LOCALAPPDATA%/fingerprint-chromium/v151.0.7862.0`), а сведения о ней — в `manifest.json` рядом: тег, имя архива, платформа, время установки, путь к бинарнику и SHA-256 архива. Поиск бинарника выбирает самую новую версию по манифесту, старые каталоги остаются рабочими; смешивания файлов разных версий нет. Архиви распаковываются в staging-каталог и подменяют целевой одной операцией rename, поэтому сбой установки не ломает прежнюю сборку.

* `list_fingerprint_chromium_installations(directory=None)` — список `Installation` (`tag`, путь, размер, дата установки) от новой версии к старой.
* `update_fingerprint_chromium(directory=None, *, target_tag=None, min_update="minor", timeout=60.0)` — единственная операция менеджера, которая обращается к GitHub. При `min_update="minor"` патч-версии не скачиваются, prerelease-теги без явного `target_tag` игнорируются. Старая версия остаётся на месте.
* `auto_update_fingerprint_chromium_if_due(directory=None, *, timeout=60.0)` — автообновление только при `FINGERPRINT_CHROMIUM_AUTO_UPDATE=true` (EnvProvider, по умолчанию `false`) и не чаще раза в 24 часа; отметка `last_update_check` хранится в `manifest.json`. Без флага сетевых запросов нет.
* `prune_fingerprint_chromium(directory=None, *, keep=2, older_than_days=None, dry_run=False)` — удаляет старые сборки, не трогая `keep` самых новых; занятые запущенным Chromium сборки попадают в `PruneResult.skipped`, `dry_run=True` только показывает план. Автоматически старые версии не удаляются.
* `uninstall_fingerprint_chromium(directory=None, *, tag=None)` — удаляет одну сборку (по умолчанию самую новую) и возвращает `False`, если каталог занят.

Поиск, запуск, `prune` и `list` работают полностью офлайн: сеть используется только в `update_fingerprint_chromium` (и в `install_fingerprint_chromium`, когда сборки ещё нет).

### Генерация CLI-флагов

`build_fingerprint_chromium_args(seed, ...)` преобразует строковый или числовой `seed` через `seed_to_chromium_int(seed)` в детерминированный положительный `int32` (`1..2_147_483_646`) и формирует аргументы запуска:

| Параметр | Флаг Chromium | Описание |
|---|---|---|
| `seed` | `--fingerprint=<int>` | Детерминированный сид C++-спуфинга |
| `platform` | `--fingerprint-platform=...` | Целевая ОС (`windows`, `linux`, `macos`) |
| `platform_version` | `--fingerprint-platform-version=...` | Версия ОС (например, `15.0.0`) |
| `brand` / `brand_version` | `--fingerprint-brand=...` / `--fingerprint-brand-version=...` | Бренд (`Chrome`, `Edge`, `Opera`, `Vivaldi`) и его версия |
| `hardware_concurrency` | `--fingerprint-hardware-concurrency=...` | Количество логических ядер CPU |
| `timezone` | `--timezone=...` | Часовой пояс IANA (например, `Europe/Berlin`) |
| `locale` | `--lang=...` | Язык интерфейса |
| `languages` | `--accept-lang=...` | Список языков `Accept-Language` |
| `disable_spoofing` | `--disable-spoofing=...` | Отключение отдельных модулей (`font`, `audio`, `canvas`, `clientrects`, `gpu`) |

--8<-- "examples/fingerprint_chromium_cpp.py"

### Запуск вместе с `launch_nodriver`

При использовании `fingerprint-chromium` рекомендуется передавать `AntidetectConfig.preset_stealth_nodriver()` (включает `stealth_minimal=True`), чтобы не накладывать JS-шум поверх уже подменённого нативного C++-отпечатка:

--8<-- "examples/fingerprint_chromium_launch.py"

---

## 5. Актуальные версии Chrome (`_chrome_versions`)

Константы `DEFAULT_CHROME_MAJOR`, `DEFAULT_CHROME_MIN_MAJOR`, `DEFAULT_CHROME_MAX_MAJOR`, `DEFAULT_CHROME_VERSION` и `DEFAULT_CHROME_FULL_VERSION` в модуле `browser_stealth.fingerprint._chrome_versions` задают версию Chrome, которую подставляют генераторы User-Agent и Client Hints. Модуль перегенерируется скриптом `scripts/update_chrome_versions.py` из Chromium Dash API: `--dry-run` показывает найденную версию без записи, `--window` задаёт ширину диапазона мажорных версий (по умолчанию 4). Запись выполняется атомарно.
