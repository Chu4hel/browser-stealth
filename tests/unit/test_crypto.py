"""Тесты портативного шифрования (browser_stealth.crypto)."""

from __future__ import annotations

import base64
import json
from dataclasses import FrozenInstanceError
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet

import browser_stealth
import browser_stealth.crypto as crypto_module
from browser_stealth.crypto import (
    KdfName,
    PortableEnvelopeInfo,
    decrypt_portable,
    encrypt_portable,
    inspect_portable_envelope,
)
from browser_stealth.exceptions import OptionalDependencyError


def _encode_base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _decode_base64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _decode_token(token: str) -> tuple[dict[str, object], bytes]:
    _, remainder = token.split(":", 1)
    encoded_header, encoded_ciphertext = remainder.split(".", 1)
    header = json.loads(_decode_base64url(encoded_header))
    assert isinstance(header, dict)
    return header, _decode_base64url(encoded_ciphertext)


def _default_params(kdf: str) -> dict[str, object]:
    return {
        "scrypt": {"N": 32768, "r": 8, "p": 1},
        "pbkdf2": {"iterations": 600000, "hash": "sha256"},
        "argon2id": {"memory_cost": 65536, "time_cost": 3, "parallelism": 1},
    }[kdf]


def _make_header(kdf: str = "scrypt") -> dict[str, object]:
    return {
        "cipher": "AES-256-GCM",
        "kdf": kdf,
        "salt": _encode_base64url(b"s" * 16),
        "nonce": _encode_base64url(b"n" * 12),
        "kdf_params": _default_params(kdf),
    }


def _encode_header(raw_header: bytes) -> str:
    return _encode_base64url(raw_header)


def _make_token(header: dict[str, object], ciphertext: bytes = b"c" * 16) -> str:
    raw_header = json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"BSENC1:{_encode_header(raw_header)}.{_encode_base64url(ciphertext)}"


def test_round_trip_returns_original_text() -> None:
    """Проверяет формат BSENC1 и round trip со scrypt по умолчанию."""
    data = '{"cookies": [{"name": "sid", "value": "abc"}]}'

    token = encrypt_portable(data, seed="profile-a")
    header, ciphertext = _decode_token(token)

    assert token.startswith("BSENC1:")
    assert token != data
    assert header["cipher"] == "AES-256-GCM"
    assert header["kdf"] == "scrypt"
    assert header["kdf_params"] == {"N": 32768, "r": 8, "p": 1}
    assert len(ciphertext) >= 16
    assert decrypt_portable(token, seed="profile-a") == data


@pytest.mark.parametrize(
    ("kdf", "expected_params"),
    [
        ("scrypt", {"N": 32768, "r": 8, "p": 1}),
        ("pbkdf2", {"iterations": 600000, "hash": "sha256"}),
        ("argon2id", {"memory_cost": 65536, "time_cost": 3, "parallelism": 1}),
    ],
)
def test_all_kdf_round_trips(kdf: KdfName, expected_params: dict[str, object]) -> None:
    """Проверяет round trip и параметры каждого поддерживаемого KDF."""
    if kdf == "argon2id" and not crypto_module._HAS_ARGON2:
        pytest.skip("Установленная cryptography не поддерживает Argon2id")
    token = encrypt_portable("payload", seed="stable", kdf=kdf)
    header, _ = _decode_token(token)

    assert header["kdf"] == kdf
    assert header["kdf_params"] == expected_params
    assert decrypt_portable(token, seed="stable") == "payload"


def test_same_seed_uses_random_salt_and_nonce() -> None:
    """Проверяет новые случайные соль и nonce при одинаковом seed и тексте."""
    first = encrypt_portable("payload", seed="stable")
    second = encrypt_portable("payload", seed="stable")
    first_header, first_ciphertext = _decode_token(first)
    second_header, second_ciphertext = _decode_token(second)

    assert first != second
    assert first_header["salt"] != second_header["salt"]
    assert first_header["nonce"] != second_header["nonce"]
    assert len(_decode_base64url(str(first_header["salt"]))) == 16
    assert len(_decode_base64url(str(first_header["nonce"]))) == 12
    assert first_ciphertext != second_ciphertext
    assert decrypt_portable(first, seed="stable") == "payload"
    assert decrypt_portable(second, seed="stable") == "payload"


def test_different_seed_fails_to_decrypt() -> None:
    """Проверяет, что чужой seed не расшифровывает данные."""
    token = encrypt_portable("payload", seed="seed-a")

    assert token != encrypt_portable("payload", seed="seed-b")
    assert decrypt_portable(token, seed="seed-b") is None
    with pytest.raises(ValueError, match="Не удалось расшифровать"):
        decrypt_portable(token, seed="seed-b", raise_on_error=True)


def test_unicode_and_empty_string_round_trip() -> None:
    """Проверяет Unicode и пустую строку."""
    assert decrypt_portable(encrypt_portable("Привет, мир", seed="s"), seed="s") == "Привет, мир"
    assert decrypt_portable(encrypt_portable("", seed="s"), seed="s") == ""


def test_decrypt_corrupted_nonprefix_token_returns_none_by_default() -> None:
    """Сохраняет мягкую обработку повреждённого legacy-токена."""
    assert decrypt_portable("not-a-token", seed="s") is None


def test_decrypt_corrupted_nonprefix_token_raises_when_requested() -> None:
    """Сохраняет строгий режим расшифровки повреждённого legacy-токена."""
    with pytest.raises(ValueError, match="Не удалось расшифровать"):
        decrypt_portable("not-a-token", seed="s", raise_on_error=True)


def test_legacy_fernet_key_is_32_bytes_urlsafe_base64() -> None:
    """Проверяет формат детерминированного ключа Fernet для legacy-чтения."""
    key = crypto_module._get_fernet_key("seed")
    raw = base64.urlsafe_b64decode(key)

    assert isinstance(key, bytes)
    assert len(raw) == 32
    assert crypto_module._get_fernet_key("seed") == key


def test_legacy_fernet_token_can_be_read() -> None:
    """Проверяет чтение токена, созданного прежней реализацией Fernet."""
    token = Fernet(crypto_module._get_fernet_key("legacy-seed")).encrypt(b"legacy payload")

    assert decrypt_portable(token.decode("ascii"), seed="legacy-seed") == "legacy payload"


def test_new_encrypt_does_not_use_legacy_fernet_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Проверяет, что BSENC1 не зависит от детерминированного ключа Fernet."""
    legacy_key = Mock(side_effect=AssertionError("Legacy-ключ не должен использоваться"))
    monkeypatch.setattr(crypto_module, "_get_fernet_key", legacy_key)

    token = encrypt_portable("payload", seed="s")

    assert decrypt_portable(token, seed="s") == "payload"
    legacy_key.assert_not_called()


def test_tampering_with_exact_header_bytes_breaks_aad() -> None:
    """Проверяет, что AAD использует точные байты закодированного заголовка."""
    token = encrypt_portable("payload", seed="s")
    header, _ = _decode_token(token)
    raw_header = json.dumps(header, indent=2).encode("utf-8")
    _, ciphertext = token.split(".", 1)
    tampered = f"BSENC1:{_encode_header(raw_header)}.{ciphertext}"

    assert decrypt_portable(tampered, seed="s") is None
    with pytest.raises(ValueError, match="Не удалось расшифровать"):
        decrypt_portable(tampered, seed="s", raise_on_error=True)


def test_tampering_with_ciphertext_is_rejected() -> None:
    """Проверяет аутентификацию ciphertext и тега AES-256-GCM."""
    token = encrypt_portable("payload", seed="s")
    _, ciphertext = _decode_token(token)
    tampered_ciphertext = bytearray(ciphertext)
    tampered_ciphertext[-1] ^= 1
    encoded_header = token.split(".", 1)[0]
    tampered = f"{encoded_header}.{_encode_base64url(bytes(tampered_ciphertext))}"

    assert decrypt_portable(tampered, seed="s") is None
    with pytest.raises(ValueError, match="Не удалось расшифровать"):
        decrypt_portable(tampered, seed="s", raise_on_error=True)


def test_inspect_returns_none_only_without_bsenc_prefix() -> None:
    """Проверяет, что инспекция не путает legacy и произвольные строки с BSENC."""
    assert inspect_portable_envelope("not-a-token") is None
    assert inspect_portable_envelope("gAAAAAlegacy") is None

    token = encrypt_portable("payload", seed="s")
    info = inspect_portable_envelope(token)

    assert info == PortableEnvelopeInfo(
        version=1,
        kdf="scrypt",
        cipher="AES-256-GCM",
        supported=True,
        dependency_available=True,
    )
    with pytest.raises(FrozenInstanceError):
        setattr(info, "kdf", "pbkdf2")


def test_inspect_does_not_decode_ciphertext(monkeypatch: pytest.MonkeyPatch) -> None:
    """Проверяет, что инспекция проверяет Base64URL без выделения ciphertext."""
    token = encrypt_portable("payload", seed="s")
    decode = Mock(wraps=crypto_module._decode_base64url)
    monkeypatch.setattr(crypto_module, "_decode_base64url", decode)

    info = inspect_portable_envelope(token)

    assert info is not None
    assert info.supported is True
    assert all(call.kwargs["field_name"] != "ciphertext" for call in decode.call_args_list)


def test_inspect_reports_unsupported_version() -> None:
    """Проверяет метаданные будущей версии без попытки расшифровки."""
    token = encrypt_portable("payload", seed="s")
    unsupported = token.replace("BSENC1:", "BSENC2:", 1)

    info = inspect_portable_envelope(unsupported)

    assert info is not None
    assert info.version == 2
    assert info.kdf == "scrypt"
    assert info.cipher == "AES-256-GCM"
    assert info.supported is False
    assert info.dependency_available is True
    assert decrypt_portable(unsupported, seed="s") is None
    with pytest.raises(ValueError, match="Не удалось расшифровать"):
        decrypt_portable(unsupported, seed="s", raise_on_error=True)


@pytest.mark.parametrize(
    "token",
    [
        "BSENC",
        "BSENC1",
        "BSENC1:",
        "BSENC1:AA",
        "BSENC1:AA.",
        "BSENC1:AA.AA",
        "BSENCx:AA.AA",
        "BSENC-1:AA.AA",
        "BSENC1:!!!.AA",
        "BSENC1:AA.!!!",
    ],
)
def test_malformed_bsenc_token_raises_on_inspect(token: str) -> None:
    """Проверяет отклонение повреждённого префикса, Base64URL и JSON."""
    with pytest.raises(ValueError):
        inspect_portable_envelope(token)


def test_malformed_v1_decrypt_preserves_error_semantics() -> None:
    """Проверяет мягкий и строгий режимы для некорректного BSENC1."""
    header = _make_header()
    header["unexpected"] = True
    token = _make_token(header)

    with pytest.raises(ValueError):
        inspect_portable_envelope(token)
    assert decrypt_portable(token, seed="s") is None
    with pytest.raises(ValueError, match="Не удалось расшифровать"):
        decrypt_portable(token, seed="s", raise_on_error=True)


def test_header_size_limit_is_enforced_before_decoding() -> None:
    """Проверяет ограничение закодированного заголовка размером 4 КиБ."""
    token = f"BSENC1:{'A' * 4097}.AA"

    with pytest.raises(ValueError, match="4 КиБ"):
        inspect_portable_envelope(token)


def test_leading_zero_in_version_is_rejected() -> None:
    """Проверяет каноническую запись номера версии."""
    token = _make_token(_make_header()).replace("BSENC1:", "BSENC01:", 1)

    with pytest.raises(ValueError, match="ведущих нулей"):
        inspect_portable_envelope(token)


@pytest.mark.parametrize("nested", [False, True])
def test_duplicate_json_keys_are_rejected(nested: bool) -> None:
    """Проверяет отклонение повторяющихся ключей в заголовке и kdf_params."""
    raw_header = json.dumps(_make_header(), sort_keys=True, separators=(",", ":")).encode()
    if nested:
        raw_header = raw_header.replace(b'"N":32768', b'"N":32768,"N":32768')
    else:
        raw_header = raw_header[:-1] + b',"kdf":"scrypt"}'
    token = f"BSENC1:{_encode_header(raw_header)}.{_encode_base64url(b'c' * 16)}"

    with pytest.raises(ValueError, match="Повторяющийся ключ"):
        inspect_portable_envelope(token)


def test_deeply_nested_json_header_raises_value_error() -> None:
    """Проверяет единый тип ошибки для слишком глубоко вложенного JSON."""
    raw_header = b"[" * 1500 + b"]" * 1500
    token = f"BSENC1:{_encode_header(raw_header)}.{_encode_base64url(b'c' * 16)}"

    with pytest.raises(ValueError, match="JSON-заголовок"):
        inspect_portable_envelope(token)


@pytest.mark.parametrize("field", ["cipher", "kdf", "salt", "nonce", "kdf_params"])
def test_missing_header_fields_are_rejected(field: str) -> None:
    """Проверяет обязательность всех полей заголовка BSENC1."""
    header = _make_header()
    del header[field]

    with pytest.raises(ValueError, match="состав полей"):
        inspect_portable_envelope(_make_token(header))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cipher", "aes-128-gcm"),
        ("kdf", "unknown"),
        ("kdf", 123),
        ("kdf", None),
        ("kdf", []),
        ("kdf", {}),
        ("salt", 123),
        ("nonce", 123),
        ("salt", _encode_base64url(b"short")),
        ("nonce", _encode_base64url(b"short")),
        ("kdf_params", []),
    ],
)
def test_invalid_header_values_are_rejected(field: str, value: object) -> None:
    """Проверяет типы, имена алгоритмов и длины соли и nonce."""
    header = _make_header()
    header[field] = value

    with pytest.raises(ValueError):
        inspect_portable_envelope(_make_token(header))


@pytest.mark.parametrize("value", ["AB", "AAAA=", "++++", "A", "AA===", "AA A"])
def test_noncanonical_or_invalid_base64url_is_rejected(value: str) -> None:
    """Проверяет строгую алфавитную, дополняющую и каноническую проверку Base64URL."""
    header = _make_header()
    header["salt"] = value

    with pytest.raises(ValueError, match="Base64URL"):
        inspect_portable_envelope(_make_token(header))


@pytest.mark.parametrize("ciphertext", [b"", b"short"])
def test_short_ciphertext_is_rejected(ciphertext: bytes) -> None:
    """Проверяет наличие 16-байтного тега GCM в ciphertext."""
    with pytest.raises(ValueError):
        inspect_portable_envelope(_make_token(_make_header(), ciphertext))


@pytest.mark.parametrize(
    ("kdf", "params"),
    [
        ("scrypt", {"N": 32767, "r": 8, "p": 1}),
        ("scrypt", {"N": 131072, "r": 8, "p": 1}),
        ("scrypt", {"N": 0, "r": 8, "p": 1}),
        ("scrypt", {"N": 32768, "r": 9, "p": 1}),
        ("scrypt", {"N": 32768, "r": 8, "p": 3}),
        ("scrypt", {"N": True, "r": 8, "p": 1}),
        ("pbkdf2", {"iterations": 99999, "hash": "sha256"}),
        ("pbkdf2", {"iterations": 2000001, "hash": "sha256"}),
        ("pbkdf2", {"iterations": 600000, "hash": "sha512"}),
        ("argon2id", {"memory_cost": 262145, "time_cost": 3, "parallelism": 1}),
        ("argon2id", {"memory_cost": 65536, "time_cost": 7, "parallelism": 1}),
        ("argon2id", {"memory_cost": 65536, "time_cost": 3, "parallelism": 5}),
        ("argon2id", {"memory_cost": 8, "time_cost": 3, "parallelism": 2}),
    ],
)
def test_invalid_kdf_bounds_are_checked_before_derivation(
    monkeypatch: pytest.MonkeyPatch,
    kdf: str,
    params: dict[str, object],
) -> None:
    """Проверяет, что опасные параметры отклоняются до вызова KDF."""
    header = _make_header(kdf)
    header["kdf_params"] = params
    derive = Mock(return_value=b"\x00" * 32)
    monkeypatch.setattr(crypto_module, "_derive_key", derive)

    with pytest.raises(ValueError):
        decrypt_portable(_make_token(header), seed="s", raise_on_error=True)
    derive.assert_not_called()


def test_unknown_kdf_parameter_is_rejected_before_derivation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверяет запрет лишних параметров KDF до вывода ключа."""
    header = _make_header()
    header["kdf_params"] = {"N": 32768, "r": 8, "p": 1, "extra": 1}
    derive = Mock(return_value=b"\x00" * 32)
    monkeypatch.setattr(crypto_module, "_derive_key", derive)

    with pytest.raises(ValueError, match="состав параметров"):
        decrypt_portable(_make_token(header), seed="s", raise_on_error=True)
    derive.assert_not_called()


@pytest.mark.parametrize(
    ("kdf", "params"),
    [
        ("scrypt", {"N": 2, "r": 1, "p": 1}),
        ("scrypt", {"N": 65536, "r": 8, "p": 2}),
        ("pbkdf2", {"iterations": 100000, "hash": "sha256"}),
        ("pbkdf2", {"iterations": 2000000, "hash": "sha256"}),
        ("argon2id", {"memory_cost": 8, "time_cost": 1, "parallelism": 1}),
        ("argon2id", {"memory_cost": 262144, "time_cost": 6, "parallelism": 4}),
    ],
)
def test_kdf_boundaries_are_inclusive(kdf: str, params: dict[str, object]) -> None:
    """Проверяет допустимые границы параметров без запуска дорогостоящего KDF."""
    header = _make_header(kdf)
    header["kdf_params"] = params

    info = inspect_portable_envelope(_make_token(header))

    assert info is not None
    assert info.supported is True


def test_argon2_unavailability_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """Проверяет опциональную зависимость Argon2id при шифровании и инспекции."""
    monkeypatch.setattr(crypto_module, "_HAS_ARGON2", False)
    token = _make_token(_make_header("argon2id"))

    with pytest.raises(OptionalDependencyError, match="cryptography"):
        encrypt_portable("data", seed="s", kdf="argon2id")
    with pytest.raises(OptionalDependencyError, match="cryptography"):
        decrypt_portable(token, seed="s")

    info = inspect_portable_envelope(token)
    assert info is not None
    assert info.supported is True
    assert info.dependency_available is False


def test_missing_cryptography_raises_optional_dependency_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверяет понятную ошибку без установленной cryptography."""
    token = encrypt_portable("data", seed="s")
    monkeypatch.setattr(crypto_module, "_HAS_CRYPTOGRAPHY", False)
    monkeypatch.setattr(crypto_module, "Fernet", None)

    with pytest.raises(OptionalDependencyError, match="cryptography"):
        encrypt_portable("data", seed="s")

    with pytest.raises(OptionalDependencyError, match="cryptography"):
        decrypt_portable("token", seed="s")

    with pytest.raises(OptionalDependencyError, match="cryptography"):
        decrypt_portable(token, seed="s")

    info = inspect_portable_envelope(token)
    assert info is not None
    assert info.dependency_available is False


def test_crypto_api_is_exported_from_package() -> None:
    """Проверяет публичные экспорты новых типов и функции инспекции."""
    assert browser_stealth.KdfName is crypto_module.KdfName
    assert browser_stealth.PortableEnvelopeInfo is PortableEnvelopeInfo
    assert browser_stealth.inspect_portable_envelope is inspect_portable_envelope
