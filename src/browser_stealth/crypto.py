"""Портативное шифрование строк с версионированным конвертом BSENC1."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from typing import Literal, cast

from browser_stealth.exceptions import OptionalDependencyError

try:
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    _HAS_CRYPTOGRAPHY = False
else:
    _HAS_CRYPTOGRAPHY = True

try:
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
except ImportError:
    _HAS_ARGON2 = False
else:
    _HAS_ARGON2 = True

__all__ = [
    "KdfName",
    "PortableEnvelopeInfo",
    "decrypt_portable",
    "encrypt_portable",
    "inspect_portable_envelope",
]

KdfName = Literal["scrypt", "pbkdf2", "argon2id"]

_PREFIX = "BSENC"
_VERSION = 1
_AAD_PREFIX = b"BSENC1:"
_CIPHER = "AES-256-GCM"
_SALT_SIZE = 16
_NONCE_SIZE = 12
_TAG_SIZE = 16
_MAX_HEADER_SIZE = 4096
_MAX_CIPHERTEXT_SIZE = 4 * 1024 * 1024
_SCRYPT_MAXMEM = 256 * 1024 * 1024
_BASE64URL_RE = re.compile(r"[A-Za-z0-9_-]+={0,2}")
_HEADER_FIELDS = frozenset({"cipher", "kdf", "salt", "nonce", "kdf_params"})
_KDF_DEFAULTS: dict[KdfName, dict[str, int | str]] = {
    "scrypt": {"N": 32768, "r": 8, "p": 1},
    "pbkdf2": {"iterations": 600000, "hash": "sha256"},
    "argon2id": {"memory_cost": 65536, "time_cost": 3, "parallelism": 1},
}
_KDF_FIELDS: dict[KdfName, frozenset[str]] = {
    "scrypt": frozenset({"N", "r", "p"}),
    "pbkdf2": frozenset({"iterations", "hash"}),
    "argon2id": frozenset({"memory_cost", "time_cost", "parallelism"}),
}


@dataclass(frozen=True, slots=True)
class PortableEnvelopeInfo:
    """Метаданные портативного конверта без расшифровки данных.

    Attributes:
        version: Версия из префикса ``BSENC<version>:``.
        kdf: Имя KDF из заголовка.
        cipher: Имя шифра из заголовка.
        supported: Поддерживается ли версия конверта библиотекой.
        dependency_available: Доступны ли cryptography и выбранный KDF.
    """

    version: int
    kdf: str
    cipher: str
    supported: bool
    dependency_available: bool = True


@dataclass(frozen=True, slots=True)
class _ParsedEnvelope:
    """Проверенные компоненты конверта."""

    version: int
    encoded_header: bytes
    ciphertext: bytes
    kdf: str
    cipher: str
    salt: bytes
    nonce: bytes
    kdf_params: dict[str, int | str]


class UnsupportedKdfError(ValueError):
    """Внутренняя ошибка неподдерживаемого KDF в заголовке конверта."""

    def __init__(self, kdf: object) -> None:
        """Сохраняет имя KDF для отчёта о совместимости."""
        self.kdf = kdf if isinstance(kdf, str) else None
        super().__init__(f"Неподдерживаемый KDF: {kdf!r}")


def _get_fernet_key(seed: str) -> bytes:
    """Генерирует детерминированный 32-байтный URL-safe Base64 ключ из seed-строки.

    Ключ используется только для чтения legacy-токенов Fernet.

    Args:
        seed: Строка-сид, из которой детерминированно выводится ключ.

    Returns:
        URL-safe Base64-ключ длиной 32 байта.
    """
    hash_bytes = hashlib.sha256(seed.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(hash_bytes)


def _require_cryptography() -> None:
    """Проверяет наличие cryptography."""
    if not _HAS_CRYPTOGRAPHY:
        raise OptionalDependencyError(
            "Для использования шифрования установите библиотеку cryptography:\n"
            "pip install browser-stealth[crypto]",
            dependency="cryptography",
            hint="Выполните pip install browser-stealth[crypto]",
        )


def _require_argon2() -> None:
    """Проверяет наличие Argon2id в установленной версии cryptography."""
    if not _HAS_ARGON2:
        raise OptionalDependencyError(
            "Для KDF argon2id требуется версия cryptography с поддержкой Argon2id",
            dependency="cryptography",
            hint="Обновите пакет cryptography",
        )


def _encode_base64url(data: bytes) -> str:
    """Кодирует данные в Base64URL без дополняющих символов ``=``."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _validate_base64url(value: str, *, field_name: str) -> int:
    """Проверяет канонический Base64URL и возвращает длину декодированных данных."""
    if _BASE64URL_RE.fullmatch(value) is None:
        raise ValueError(f"Поле {field_name} содержит некорректный Base64URL")

    unpadded = value.rstrip("=")
    if len(unpadded) % 4 == 1:
        raise ValueError(f"Поле {field_name} содержит некорректную длину Base64URL")

    padded = unpadded + "=" * (-len(unpadded) % 4)
    if "=" in value and value != padded:
        raise ValueError(f"Поле {field_name} содержит некорректное дополнение Base64URL")

    remainder = len(unpadded) % 4
    if remainder:
        tail = unpadded[-remainder:]
        try:
            decoded_tail = base64.b64decode(
                tail + "=" * (-remainder % 4), altchars=b"-_", validate=True
            )
        except ValueError as exc:
            raise ValueError(f"Поле {field_name} содержит некорректный Base64URL") from exc
        if _encode_base64url(decoded_tail) != tail:
            raise ValueError(f"Поле {field_name} содержит неканонический Base64URL")

    return len(unpadded) * 6 // 8


def _decode_base64url(value: str, *, field_name: str) -> bytes:
    """Строго декодирует канонический Base64URL с необязательным дополнением."""
    _validate_base64url(value, field_name=field_name)
    padded = value.rstrip("=") + "=" * (-len(value.rstrip("=")) % 4)
    try:
        return base64.b64decode(padded, altchars=b"-_", validate=True)
    except ValueError as exc:
        raise ValueError(f"Поле {field_name} содержит некорректный Base64URL") from exc


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Создаёт JSON-объект, отклоняя повторяющиеся ключи."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Повторяющийся ключ JSON: {key}")
        result[key] = value
    return result


def _decode_header(encoded_header: bytes) -> dict[str, object]:
    """Декодирует JSON-заголовок и проверяет его тип и уникальность ключей."""
    try:
        value = json.loads(encoded_header.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Некорректный JSON-заголовок: {exc}") from exc
    if not isinstance(value, dict):
        raise TypeError("JSON-заголовок должен быть объектом")
    return cast(dict[str, object], value)


def _parse_kdf(value: object) -> KdfName:
    """Проверяет имя KDF и возвращает типизированное значение."""
    if not isinstance(value, str):
        raise TypeError("Поле kdf должно быть строкой")
    if value == "scrypt":
        return "scrypt"
    if value == "pbkdf2":
        return "pbkdf2"
    if value == "argon2id":
        return "argon2id"
    raise UnsupportedKdfError(value)


def _bounded_int(
    params: dict[str, object],
    name: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """Проверяет целочисственный параметр KDF и его допустимые границы."""
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(
            f"Параметр {name} должен быть целым числом в диапазоне {minimum}..{maximum}"
        )
    return value


def _validate_kdf_params(kdf: KdfName, value: object) -> dict[str, int | str]:
    """Проверяет состав и границы параметров KDF до вывода ключа."""
    if not isinstance(value, dict):
        raise TypeError("Поле kdf_params должно быть объектом")
    params = cast(dict[str, object], value)
    if frozenset(params) != _KDF_FIELDS[kdf]:
        raise ValueError(f"Недопустимый состав параметров KDF {kdf}")

    if kdf == "scrypt":
        n = _bounded_int(params, "N", minimum=2, maximum=65536)
        r = _bounded_int(params, "r", minimum=1, maximum=8)
        p = _bounded_int(params, "p", minimum=1, maximum=2)
        if n & (n - 1):
            raise ValueError("Параметр N для scrypt должен быть степенью двойки")
        return {"N": n, "r": r, "p": p}

    if kdf == "pbkdf2":
        iterations = _bounded_int(params, "iterations", minimum=100000, maximum=2000000)
        hash_name = params["hash"]
        if not isinstance(hash_name, str) or hash_name != "sha256":
            raise ValueError("Для pbkdf2 поддерживается только hash='sha256'")
        return {"iterations": iterations, "hash": "sha256"}

    memory_cost = _bounded_int(params, "memory_cost", minimum=8, maximum=256 * 1024)
    time_cost = _bounded_int(params, "time_cost", minimum=1, maximum=6)
    parallelism = _bounded_int(params, "parallelism", minimum=1, maximum=4)
    if memory_cost < 8 * parallelism:
        raise ValueError("Параметр memory_cost должен быть не меньше 8 * parallelism")
    return {
        "memory_cost": memory_cost,
        "time_cost": time_cost,
        "parallelism": parallelism,
    }


def _validate_v1_header(
    header: dict[str, object],
) -> tuple[bytes, bytes, KdfName, dict[str, int | str]]:
    """Проверяет обязательные поля и параметры заголовка версии 1."""
    if frozenset(header) != _HEADER_FIELDS:
        raise ValueError("Недопустимый состав полей заголовка BSENC1")

    cipher = header["cipher"]
    if cipher != _CIPHER:
        raise ValueError(f"Неподдерживаемый шифр: {cipher!r}")
    try:
        kdf = _parse_kdf(header["kdf"])
    except TypeError as exc:
        raise ValueError("Поле kdf должно быть строкой") from exc

    salt_value = header["salt"]
    nonce_value = header["nonce"]
    try:
        if not isinstance(salt_value, str) or not isinstance(nonce_value, str):
            raise TypeError("Поля salt и nonce должны быть строками Base64URL")
        salt = _decode_base64url(salt_value, field_name="salt")
        nonce = _decode_base64url(nonce_value, field_name="nonce")
        if len(salt) != _SALT_SIZE:
            raise ValueError("Соль scrypt/pbkdf2/argon2id должна содержать 16 байт")
        if len(nonce) != _NONCE_SIZE:
            raise ValueError("Nonce AES-256-GCM должен содержать 12 байт")

        kdf_params = _validate_kdf_params(kdf, header["kdf_params"])
    except TypeError as exc:
        raise ValueError(str(exc)) from exc
    return salt, nonce, kdf, kdf_params


def _parse_envelope(data: str, *, decode_ciphertext: bool = True) -> _ParsedEnvelope:
    """Разбирает конверт, не выполняя KDF и не расшифровывая ciphertext."""
    prefix, separator, remainder = data.partition(":")
    if not separator or not prefix.startswith(_PREFIX):
        raise ValueError("Ожидался префикс BSENC<version>:")

    version_text = prefix[len(_PREFIX) :]
    if not version_text.isascii() or not version_text.isdecimal():
        raise ValueError("Некорректная версия конверта BSENC")
    try:
        version = int(version_text)
    except ValueError as exc:
        raise ValueError("Некорректная версия конверта BSENC") from exc
    if str(version) != version_text:
        raise ValueError("Версия конверта BSENC не должна содержать ведущих нулей")

    encoded_header_text, separator, ciphertext_text = remainder.partition(".")
    if not separator or not encoded_header_text or not ciphertext_text:
        raise ValueError("Конверт BSENC должен содержать заголовок и ciphertext")
    if len(encoded_header_text) > _MAX_HEADER_SIZE:
        raise ValueError("Закодированный заголовок BSENC превышает 4 КиБ")

    encoded_header = _decode_base64url(encoded_header_text, field_name="header")
    ciphertext_size = _validate_base64url(ciphertext_text, field_name="ciphertext")
    if ciphertext_size > _MAX_CIPHERTEXT_SIZE:
        raise ValueError("Шифртекст BSENC превышает допустимый лимит размера")
    ciphertext = (
        _decode_base64url(ciphertext_text, field_name="ciphertext") if decode_ciphertext else b""
    )
    try:
        header = _decode_header(encoded_header)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc

    if version != _VERSION:
        kdf_value = header.get("kdf")
        cipher_value = header.get("cipher")
        if not isinstance(kdf_value, str) or not isinstance(cipher_value, str):
            raise ValueError("Поля kdf и cipher заголовка должны быть строками")
        return _ParsedEnvelope(
            version=version,
            encoded_header=encoded_header,
            ciphertext=ciphertext,
            kdf=kdf_value,
            cipher=cipher_value,
            salt=b"",
            nonce=b"",
            kdf_params={},
        )

    salt, nonce, kdf, kdf_params = _validate_v1_header(header)
    if ciphertext_size < _TAG_SIZE:
        raise ValueError("Ciphertext AES-256-GCM должен содержать тег длиной 16 байт")
    return _ParsedEnvelope(
        version=version,
        encoded_header=encoded_header,
        ciphertext=ciphertext,
        kdf=kdf,
        cipher=_CIPHER,
        salt=salt,
        nonce=nonce,
        kdf_params=kdf_params,
    )


def _dependencies_available(kdf: str) -> bool:
    """Проверяет зависимости, необходимые для чтения конверта с выбранным KDF."""
    return _HAS_CRYPTOGRAPHY and (kdf != "argon2id" or _HAS_ARGON2)


def _derive_key(
    seed: str,
    salt: bytes,
    kdf: KdfName,
    params: dict[str, int | str],
) -> bytes:
    """Выводит 32-байтный ключ AES-256 из seed и проверенных параметров KDF."""
    seed_bytes = seed.encode("utf-8")
    if kdf == "scrypt":
        return hashlib.scrypt(
            seed_bytes,
            salt=salt,
            n=cast(int, params["N"]),
            r=cast(int, params["r"]),
            p=cast(int, params["p"]),
            dklen=32,
            maxmem=_SCRYPT_MAXMEM,
        )
    if kdf == "pbkdf2":
        return hashlib.pbkdf2_hmac(
            "sha256",
            seed_bytes,
            salt=salt,
            iterations=cast(int, params["iterations"]),
            dklen=32,
        )

    _require_argon2()
    return Argon2id(
        salt=salt,
        length=32,
        iterations=cast(int, params["time_cost"]),
        lanes=cast(int, params["parallelism"]),
        memory_cost=cast(int, params["memory_cost"]),
    ).derive(seed_bytes)


def _decrypt_envelope(data: str, seed: str) -> str:
    """Проверяет и расшифровывает конверт BSENC1."""
    envelope = _parse_envelope(data)
    if envelope.version != _VERSION:
        raise ValueError(f"Неподдерживаемая версия конверта BSENC{envelope.version}")

    key = _derive_key(seed, envelope.salt, _parse_kdf(envelope.kdf), envelope.kdf_params)
    plaintext = AESGCM(key).decrypt(
        envelope.nonce,
        envelope.ciphertext,
        _AAD_PREFIX + envelope.encoded_header,
    )
    return plaintext.decode("utf-8")


def encrypt_portable(data: str, seed: str, *, kdf: KdfName = "scrypt") -> str:
    """Шифрует строку в версионированный конверт BSENC1 с AES-256-GCM.

    Каждый токен получает новые случайные соль и nonce. Для дешифровки нужен
    тот же seed; параметры KDF сохраняются в проверяемом заголовке.

    Args:
        data: Открытая строка для шифрования.
        seed: Строка-сид, из которой выводится ключ шифрования.
        kdf: KDF: ``scrypt`` (по умолчанию), ``pbkdf2`` или ``argon2id``.

    Returns:
        Строка ``BSENC1:<base64url-header>.<base64url-ciphertext>``.

    Raises:
        OptionalDependencyError: Если cryptography или выбранный KDF недоступны.
        ValueError: Если передано неподдерживаемое имя KDF.
    """
    selected_kdf = _parse_kdf(kdf)
    _require_cryptography()
    if selected_kdf == "argon2id":
        _require_argon2()

    salt = secrets.token_bytes(_SALT_SIZE)
    nonce = secrets.token_bytes(_NONCE_SIZE)
    header = {
        "cipher": _CIPHER,
        "kdf": selected_kdf,
        "salt": _encode_base64url(salt),
        "nonce": _encode_base64url(nonce),
        "kdf_params": dict(_KDF_DEFAULTS[selected_kdf]),
    }
    encoded_header = json.dumps(
        header,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    key = _derive_key(seed, salt, selected_kdf, dict(_KDF_DEFAULTS[selected_kdf]))
    ciphertext = AESGCM(key).encrypt(nonce, data.encode("utf-8"), _AAD_PREFIX + encoded_header)
    return (
        f"{_PREFIX}{_VERSION}:{_encode_base64url(encoded_header)}.{_encode_base64url(ciphertext)}"
    )


def decrypt_portable(encrypted_data: str, seed: str, raise_on_error: bool = False) -> str | None:
    """Расшифровывает BSENC1 или legacy-токен Fernet с тем же seed.

    Формат определяется по префиксу ``BSENC``. Токены без него читаются как
    legacy Fernet с детерминированным ключом :func:`_get_fernet_key`.

    Args:
        encrypted_data: Зашифрованный токен.
        seed: Строка-сид, использованная при шифровании.
        raise_on_error: Если True, при ошибке расшифровки возбуждается ValueError.

    Returns:
        Расшифрованная строка или None, если токен не удалось расшифровать.

    Raises:
        OptionalDependencyError: Если cryptography или выбранный KDF недоступны.
        ValueError: Если raise_on_error=True и токен повреждён или ключ неверен.
    """
    _require_cryptography()
    try:
        if encrypted_data.startswith(_PREFIX):
            return _decrypt_envelope(encrypted_data, seed)

        key = _get_fernet_key(seed)
        encrypted_bytes = Fernet(key).decrypt(encrypted_data.encode("utf-8"))
        return encrypted_bytes.decode("utf-8")
    except OptionalDependencyError:
        raise
    except Exception as exc:
        if raise_on_error:
            raise ValueError(
                f"Не удалось расшифровать данные: неверный ключ или повреждённый токен ({exc})"
            ) from exc
        return None


def inspect_portable_envelope(data: str) -> PortableEnvelopeInfo | None:
    """Возвращает метаданные BSENC без выполнения KDF и расшифровки.

    Args:
        data: Строка токена для инспекции.

    Returns:
        Метаданные конверта или None, если строка не начинается с ``BSENC``.

    Raises:
        ValueError: Если префикс BSENC есть, но конверт версии 1 некорректен.
    """
    if not data.startswith(_PREFIX):
        return None

    envelope = _parse_envelope(data, decode_ciphertext=False)
    return PortableEnvelopeInfo(
        version=envelope.version,
        kdf=envelope.kdf,
        cipher=envelope.cipher,
        supported=envelope.version == _VERSION,
        dependency_available=_dependencies_available(envelope.kdf),
    )
