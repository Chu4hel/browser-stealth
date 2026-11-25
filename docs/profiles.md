# Менеджер профилей браузеров (profiles)

Модуль `browser_stealth.profiles` предоставляет средства для управления постоянными профилями браузеров (user data dir), их изоляцией, шифрованием и автоматическим восстановлением после аварийных завершений.

---

## 1. Менеджер профилей (`ProfileManager`)

Позволяет создавать, загружать и удалять постоянные профили пользователей:

```python
from browser_stealth import ProfileManager

manager = ProfileManager(storage_dir="~/.local/share/browser_profiles")

# Создание нового профиля с привязкой прокси и фингерпринта
profile = manager.create_profile(
    name="account_01",
    proxy="http://user:pass@1.2.3.4:8080",
    tags=["finance", "google"],
)

# Получение пути к user-data-dir
user_data_path = profile.path
```

---

## 2. Гигиена профилей и защита от блокировок (`hygiene`)

При неожиданном завершении процесса браузера (SIGKILL, падение системы) в каталоге профиля остаются lock-файлы (`SingletonLock`, `lockfile`) и маркеры аварийного завершения (`exit_type: "Crashed"`). 

При следующем запуске Chrome покажет диалоговое окно «Восстановить вкладки?», что ломает автоматизацию.

Функции гигиены устраняют эту проблему автоматически:

```python
from browser_stealth.profiles.hygiene import (
    clean_profile_cache,
    is_profile_locked,
    sanitize_profile,
    sanitize_profile_crash_state,
)

profile_path = "/path/to/profile"

# 1. Проверка, не заблокирован ли профиль другим активным процессом
if is_profile_locked(profile_path):
    print("Профиль сейчас занят другим процессом!")

# 2. Сброс crash-состояний в Preferences и Local State
sanitize_profile_crash_state(profile_path)

# 3. Сброс флагов и очистка Sessions, Session_*, Tabs_*
sanitize_profile(profile_path)

# 4. Очистка временных кэшей без удаления Cookies и настроек
freed_bytes = clean_profile_cache(
    profile_path,
    extra_subdirs=["Default/Storage Cache"],
)
```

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

```python
from browser_stealth import (
    discover_active_cdp_endpoint,
    launch_nodriver,
    resolve_profile_dir,
)

profile = resolve_profile_dir("/path/to/profile")
endpoint = discover_active_cdp_endpoint(profile)
if endpoint is not None:
    host, port = endpoint

browser = await launch_nodriver(user_data_dir=profile)
```

Для UNC-путей Windows (`\\\\server\\share\\profile`) `resolve_profile_dir`
автоматически перенаправляет профиль в `%LOCALAPPDATA%/browser-stealth`.

---

## 3. Безопасное хранение и миграция `.chprofile`

`ProfileManager.save()` и `save_profile_after_warmup()` сохраняют `BrowserProfile`
в ZIP-архив с единственным членом `profile.json`. Архив сначала полностью
сериализуется, шифруется и собирается в памяти; только затем готовые байты
записываются через `atomic_write()` во временный файл рядом с целевым путём и
заменяют старый файл через `os.replace()`. Ошибка сериализации, шифрования,
сборки архива, записи временного файла или замены оставляет предыдущий профиль
неизменным. Это гарантия атомарности при ошибках записи, но не отдельная гарантия
durability при отключении питания.

```python
from browser_stealth import BrowserProfile, ProfileManager

profile = BrowserProfile(engine_origin="playwright")

path = ProfileManager.save(
    profile,
    "account.chprofile",
    password="profile-password",
    kdf="scrypt",
)
loaded = ProfileManager.load(path, password="profile-password")
```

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

```python
report = ProfileManager.check_compatibility(
    path,
    password="profile-password",
)
print(report.status, report.encryption, report.kdf, report.migration_required)
```

Основные статусы: `current`, `migration_required`, `password_required`,
`wrong_password`, `password_not_required`, `unsupported_version`,
`unsupported_schema`, `unsupported_kdf`, `dependency_required` и `invalid`.
Открытый профиль с переданным паролем остаётся читаемым и получает статус
`password_not_required`. Для повреждённых зашифрованных данных и неверного пароля
используется один статус `wrong_password`, поскольку надёжно различить их нельзя.

Миграция выполняется явно и только для legacy-Fernet:

```python
result = ProfileManager.migrate(
    path,
    password="profile-password",
    kdf="scrypt",
)
assert result.migrated
```

Открытые и уже текущие профили возвращают `migrated=False` без изменения байт
и mtime. Для текущего `BSENC1` пароль не требуется: достаточно подтверждения
поддерживаемого envelope. Миграция не добавляет шифрование открытому профилю и не меняет пароль;
при ошибке исходный файл остаётся неизменным.

---

## 4. Прогрев профиля (`ProfileWarmer`)

Имитация естественной истории посещений и куки для свежесозданного профиля:

```python
from browser_stealth.humanize.warmer import ProfileWarmer

warmer = ProfileWarmer(
    target_domains=["google.com", "wikipedia.org", "github.com"],
    min_page_sleep=3.0,
    max_page_sleep=8.0,
)

# Прогрев сессии
await warmer.warm_playwright(page)
```
