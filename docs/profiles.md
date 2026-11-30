# Менеджер профилей браузеров (profiles)

Модуль `browser_stealth.profiles` предоставляет средства для управления постоянными профилями браузеров (user data dir), их изоляцией, шифрованием и автоматическим восстановлением после аварийных завершений.

---

## 1. Экспорт, сохранение и загрузка профилей (`ProfileManager`)

`ProfileManager` — статический фасад для переноса cookies, storage и headers между браузерными сессиями и для файлов `.chprofile`. Он не создаёт постоянные user-data-dir и не хранит путь в `BrowserProfile`. Каталог профиля отдельно передаётся фабрике запуска через `user_data_dir=profile`.

Доступны пары `export_from_playwright` / `import_to_playwright`, `export_from_nodriver` / `import_to_nodriver` и `export_from_selenium` / `import_to_selenium`. Пример ниже экспортирует активный Playwright `BrowserContext`, сохраняет результат и загружает его обратно:

--8<-- "examples/profile_exports.py"

`BrowserProfile` содержит `version`, `engine_origin`, `cookies`, `storage`, `headers` и `metadata`; поля `.path` у него нет.

---

## 2. Профили в BrowserSession

Три параметра `BrowserSession.open(...)` решают разные задачи и не заменяют друг друга:

| Параметр | Назначение |
|---|---|
| `profile_dir` | Каталог user-data-dir браузера: cookies, storage, настройки и сессии. Задаёт постоянное расположение и границу profile-scoped CDP discovery; сам по себе данные между браузерами не переносит |
| `profile_data` | Переносимый `BrowserProfile` с cookies, storage, headers и metadata. Применяется адаптером после открытия и требует `capabilities.profile_data`; путь user-data-dir в модели отсутствует |
| `fingerprint` | `FingerprintProfile` для построения antidetect-конфигурации цифрового отпечатка. Не содержит account state и не задаёт каталог профиля; одновременно с `antidetect` не передаётся |

`profile_dir` можно сочетать с `profile_data` или `fingerprint`. В `auto` discovery выполняется только внутри указанного `profile_dir`: подтверждённый endpoint даёт attach, неоднозначный результат — ошибку, отсутствие endpoint — owned launch. Пользовательский `profile_dir` не удаляется при закрытии сессии.

`temporary_profile=True` разрешён только для owned launch с поддержкой persistent profile, без пользовательских `profile_dir`, `endpoint` и `driver`. Сессия создаёт отдельный временный каталог, отключает discovery и требует `ownership.profile_directory=True`. После закрытия owned-браузера каталог удаляется; при ошибке запуска удаление выполняется в rollback. Ошибка удаления попадает в `cleanup_issues`, а таймаут cleanup — в `possible_resource_leak`. Успешный запуск возможен только при соблюдении адаптером ownership-контракта.

Для attached-сессии `profile_data` и antidetect по умолчанию пропускаются. `configure_attached=True` явно разрешает изменять внешний браузер; proxy при этом всё равно не применяется к чужому браузеру. `profile_data` поддержан nodriver, Playwright, Selenium и Camoufox; BiDi отклоняет его с `UnsupportedProviderCapabilityError` до открытия браузера.

---

## 3. Гигиена профилей и защита от блокировок (`hygiene`)

При неожиданном завершении процесса браузера (SIGKILL, падение системы) в каталоге профиля остаются lock-файлы (`SingletonLock`, `lockfile`) и маркеры аварийного завершения (`exit_type: "Crashed"`). 

При следующем запуске Chrome покажет диалоговое окно «Восстановить вкладки?», что ломает автоматизацию.

Функции гигиены устраняют эту проблему автоматически:

--8<-- "examples/profile_hygiene.py"

`sanitize_profile` проверяет `Preferences`, `Local State`, каталоги `Sessions`
и каждый найденный артефакт `Session_*`/`Tabs_*`. Аргумент `profile_dir_name="Default"`
выбирает каталог профиля Chromium; пустая строка `""` включает корневой режим,
в котором `Preferences` и артефакты сессий обрабатываются непосредственно
в `profile_path`. Абсолютные пути и traversal в `profile_dir_name` возвращают
`False` без изменений.

`clean_profile_cache` удаляет вторичные каталоги (`Cache`, `Code Cache`,
`GPUCache`, `Crashpad` и связанные кэши), сохраняя `Cookies`, `Local Storage`,
`IndexedDB`, `Preferences` и `Web Data`. Дополнительные `extra_subdirs` должны
быть относительными путями внутри профиля. Пустые компоненты, `.`/`..`, NUL,
абсолютные/drive/UNC-пути и выход за корень вызывают `ValueError` до начала
очистки; отдельный путь, разрешающийся в корень, также отклоняется.

Все пути очистки проверяются по компонентам, включая промежуточные каталоги.
Символические ссылки, Windows junction и другие reparse points не обходятся:
небезопасный кандидат пропускается с записью в лог. Каталоги кэша сканируются
без перехода по ссылкам и удаляются снизу вверх. `freed_bytes` увеличивается
только после успешного удаления обычного файла. Повторная проверка непосредственно
перед операцией уменьшает TOCTOU-окно, но не защищает от активного процесса,
одновременно меняющего дерево через Win32 handles.

Фабрика `launch_nodriver` автоматически выполняет санитайзинг перед запуском, если передан параметр `sanitize_profile_dir=True`.

Если профиль уже используется запущенным Chromium, `launch_nodriver(auto_reattach=True)`
(по умолчанию) ищет активный CDP-эндпоинт и подключается к существующему окну
вместо повторного запуска. Порт берётся из `DevToolsActivePort`, а при его
отсутствии командная строка процессов проверяется через `Win32_Process` или `ps`.
При подключении к существующему окну лишние пустые вкладки (`about:blank`,
`chrome://newtab`) закрываются, а основная рабочая страница сохраняется.

--8<-- "examples/profile_launch.py"

Для UNC-путей Windows (`\\\\server\\share\\profile`) `resolve_profile_dir`
автоматически перенаправляет профиль в `%LOCALAPPDATA%/browser-stealth`.

---

## 4. Безопасное хранение и миграция `.chprofile`

`ProfileManager.save()` и `save_profile_after_warmup()` сохраняют `BrowserProfile`
в ZIP-архив с единственным членом `profile.json`. Архив сначала полностью
сериализуется, шифруется и собирается в памяти; только затем готовые байты
записываются через `atomic_write()` во временный файл рядом с целевым путём и
заменяют старый файл через `os.replace()`. Ошибка сериализации, шифрования,
сборки архива, записи временного файла или замены оставляет предыдущий профиль
неизменным. Это гарантия атомарности при ошибках записи, но не отдельная гарантия
durability при отключении питания.

--8<-- "examples/profile_storage.py"

`password=None` и `password=""` сохраняют профиль открытым. Для нового шифрования
доступны `kdf="scrypt"` (по умолчанию), `kdf="pbkdf2"` и `kdf="argon2id"`;
подробности конверта и требования к `cryptography` описаны в [crypto.md](crypto.md).
Существующие профили с legacy-Fernet читаются прозрачно, но новые шифрования
создают только версионированный конверт `BSENC1`.

Действуют ограничения размера:

| Объект | Лимит |
|---|---:|
| Итоговый ZIP-архив | 64 MiB |
| Распакованный `profile.json` | 128 MiB |
| Открытый JSON после расшифровки | 64 MiB |

При загрузке размер архива проверяется до открытия ZIP и повторно через `fstat`.
Затем читается ограниченный снимок ровно проверенного размера, поэтому последующий
рост файла не расширяет обрабатываемые данные. EOCD и central directory проверяются
до создания `ZipFile`: архив должен содержать ровно один член `profile.json`.
ZIP-шифрование, дубликаты, лишние члены, ZIP64 и неподдерживаемые методы сжатия
отклоняются. Данные читаются порциями без `extractall()`, а фактический
распакованный размер проверяется даже, если заголовок ZIP занижает `file_size`.

Перед изменением формата можно получить отчёт без записи:

--8<-- "examples/profile_compatibility.py"

Основные статусы: `current`, `migration_required`, `password_required`,
`wrong_password`, `password_not_required`, `unsupported_version`,
`unsupported_schema`, `unsupported_kdf`, `dependency_required` и `invalid`.
Открытый профиль с переданным паролем остаётся читаемым и получает статус
`password_not_required`. Для повреждённых зашифрованных данных и неверного пароля
используется один статус `wrong_password`, поскольку надёжно различить их нельзя.

Миграция выполняется явно и только для legacy-Fernet:

--8<-- "examples/profile_compatibility.py"

Открытые и уже текущие профили возвращают `migrated=False` без изменения байт
и mtime. Для текущего `BSENC1` пароль не требуется: достаточно подтверждения
поддерживаемого envelope. Миграция не добавляет шифрование открытому профилю и не меняет пароль;
при ошибке исходный файл остаётся неизменным.

---

## 5. Прогрев профиля (`ProfileWarmer`)

Имитация естественной истории посещений и куки для свежесозданного профиля:

--8<-- "examples/profile_warmer.py"
