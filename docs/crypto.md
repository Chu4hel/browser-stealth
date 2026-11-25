# Портативное шифрование (crypto)

Модуль `browser_stealth.crypto` шифрует небольшие строки (секреты профиля,
cookies, JSON-настройки) ключом, выведенным из seed. Для переноса профиля между
машинами достаточно того же seed: ключ отдельно хранить не нужно.

Новые токены используют версионированный конверт `BSENC1`, AES-256-GCM и KDF с
случайной солью. Старые токены Fernet по-прежнему читаются, но больше не создаются.

```python
from browser_stealth import decrypt_portable, encrypt_portable

token = encrypt_portable('{"cookies": []}', seed="profile-a")
data = decrypt_portable(token, seed="profile-a")
```

## Установка

Шифрование использует `cryptography` из extra `crypto`:

```bash
uv add "browser-stealth[crypto]"
```

Без `cryptography` функции шифрования и расшифровки поднимают
`OptionalDependencyError`. Импорт самого модуля при этом работает.

KDF `argon2id` использует `cryptography.hazmat.primitives.kdf.argon2.Argon2id`.
Если установленная версия `cryptography` не поддерживает этот API, шифрование
и расшифровка с `argon2id` поднимают `OptionalDependencyError`. Инспекция
заголовка остаётся доступной и возвращает `dependency_available=False`.

## API

| Функция | Описание |
|---|---|
| `encrypt_portable(data, seed, *, kdf="scrypt")` | Создаёт новый токен `BSENC1` |
| `decrypt_portable(encrypted_data, seed, raise_on_error=False)` | Читает `BSENC1` или legacy Fernet |
| `inspect_portable_envelope(data)` | Возвращает метаданные BSENC без KDF и расшифровки |

Тип `KdfName` допускает значения `"scrypt"`, `"pbkdf2"` и `"argon2id"`.
`PortableEnvelopeInfo` — неизменяемый (`frozen`) объект с полями `version`, `kdf`,
`cipher`, `supported` и `dependency_available=True`.

```python
from browser_stealth import inspect_portable_envelope

info = inspect_portable_envelope(token)
if info is not None:
    print(info.version, info.kdf, info.cipher, info.supported)
```

`inspect_portable_envelope` возвращает `None`, только если строка **не начинается**
с `BSENC`. Для поддерживаемой версии `supported=True`; для неизвестной версии
возвращается `supported=False`. Некорректный конверт версии 1 вызывает `ValueError`.
Инспекция проверяет Base64URL ciphertext и его длину, но не декодирует ciphertext
целиком и не выделяет под него отдельный буфер.
Поле `dependency_available` учитывает наличие `cryptography`, а для Argon2id —
наличие поддерживаемого API в установленной версии пакета.

В строгом режиме ошибка расшифровки вызывается как `ValueError`:

```python
plain = decrypt_portable(token, seed="profile-a", raise_on_error=True)
```

По умолчанию повреждённый токен или неверный seed дают `None`. Отсутствие
обязательной опциональной зависимости всегда вызывает `OptionalDependencyError`,
независимо от `raise_on_error`.

## Формат BSENC1

Токен имеет вид:

```text
BSENC1:<base64url(canonical-json-header)>.<base64url(AES-256-GCM-ciphertext)>
```

Base64URL при записи не содержит дополняющих символов `=`. Ciphertext включает
16-байтный тег аутентификации GCM. Заголовок содержит пять полей:

```json
{
  "cipher": "AES-256-GCM",
  "kdf": "scrypt",
  "kdf_params": {"N": 32768, "p": 1, "r": 8},
  "nonce": "<base64url 12 байт>",
  "salt": "<base64url 16 байт>"
}
```

При шифровании JSON записывается канонически: ключи сортируются, пробелы не
добавляются. AAD для GCM — это байты `b"BSENC1:"` и **точные байты закодированного
заголовка**, без повторного разбора или нормализации. Поэтому изменение любого
байта заголовка нарушает аутентификацию.

Соль и nonce всегда создаются заново через `secrets.token_bytes`: 16 и 12 байт
соответственно. Одинаковый seed и открытый текст поэтому дают разные токены.

## KDF и параметры по умолчанию

| KDF | `kdf_params` по умолчанию | Допустимые значения |
|---|---|---|
| `scrypt` | `{"N":32768,"r":8,"p":1}` | `N` — степень двойки от 2 до 65536; `r` 1..8; `p` 1..2 |
| `pbkdf2` | `{"iterations":600000,"hash":"sha256"}` | `iterations` 100000..2000000; только `hash="sha256"` |
| `argon2id` | `{"memory_cost":65536,"time_cost":3,"parallelism":1}` | `memory_cost` 8..262144 КиБ (до 256 МиБ) и не меньше `8 * parallelism`; `time_cost` 1..6; `parallelism` 1..4 |

Все KDF выдают 32-байтный ключ для AES-256. Параметры сохраняются в заголовке,
поэтому расшифровка не требует заранее знать выбранный KDF и его настройки.
Перед вызовом KDF проверяются состав параметров, их целочисленность и границы.
Это также относится к `inspect_portable_envelope`: инспекция не запускает KDF.

## Строгая проверка конверта

Для версии 1 действуют следующие ограничения:

- закодированный заголовок — не более 4096 байт (4 КиБ);
- Base64URL должен быть корректным и каноническим; нестандартные символы,
  пробелы, неверное дополнение и неканонические хвостовые биты отклоняются;
- JSON-заголовок должен быть объектом;
- повторяющиеся JSON-ключи запрещены, в том числе внутри `kdf_params`;
- неизвестные и отсутствующие поля заголовка и `kdf_params` запрещены;
- соль и nonce должны иметь ровно 16 и 12 байт;
- ciphertext не может быть короче 16-байтного тега GCM;
- поддерживаются только `cipher="AES-256-GCM"` и перечисленные выше KDF.

## Совместимость и безопасность

Если токен не начинается с `BSENC`, `decrypt_portable` трактует его как legacy
Fernet. Для чтения используется прежний детерминированный ключ
`base64url(SHA-256(seed))` через `_get_fernet_key`. Новый `encrypt_portable`
не использует Fernet и не вызывает `_get_fernet_key`.

Seed по-прежнему является секретом: тот, кто знает seed и параметры из заголовка,
может попытаться расшифровать токен. KDF и случайная соль усложняют перебор, но
не заменяют надёжный seed. Для ключей, которые нельзя восстановить из seed,
используйте `chutils.SecretManager` вместо этого модуля.
