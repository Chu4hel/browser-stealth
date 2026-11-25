"""Тесты secret-safe хранилища прокси."""

from __future__ import annotations

import json
from typing import cast
from unittest.mock import patch

from chutils.secret_manager import SecretManager

from browser_stealth.proxy.storage import KeyringProxyStorage


class MemorySecrets:
    """Минимальное хранилище секретов для тестов без системного keyring."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get_secret(self, key: str) -> str | None:
        return self.values.get(key)

    def save_secret(self, key: str, value: str) -> None:
        self.values[key] = value

    def delete_secret(self, key: str) -> None:
        self.values.pop(key, None)


def test_proxy_storage_preserves_operational_credentials_and_masks_output() -> None:
    """Проверяет рабочий URL в keyring и безопасное представление снаружи."""
    secrets = MemorySecrets()
    storage = KeyringProxyStorage(secret_manager=cast(SecretManager, secrets))
    raw = "http://user:storage-secret@proxy.example:8080"

    assert storage.set_proxy("profile", raw)
    assert storage.get_proxy("profile") == raw
    assert storage.get_masked_proxy("profile") == "http://user:***@proxy.example:8080"
    assert "storage-secret" not in storage.get_masked_proxy("profile")

    assert storage.delete_proxy("profile")
    assert storage.get_proxy("profile") is None


def test_mask_proxy_url_fails_closed_for_malformed_input() -> None:
    """Проверяет, что ошибка маскирования не возвращает исходный URL."""
    raw = "http://user:storage-secret@proxy.example:bad"

    assert KeyringProxyStorage.mask_proxy_url(raw) == "***"
    assert KeyringProxyStorage.mask_proxy_url(None) is None
    assert KeyringProxyStorage.mask_proxy_url("") is None


def test_sanitize_metadata_recursively_redacts_and_restores_proxy() -> None:
    """Проверяет рекурсивную метадату, keyring и восстановление маски."""
    storage = KeyringProxyStorage(secret_manager=cast(SecretManager, MemorySecrets()))
    raw = "http://user:storage-secret@proxy.example:8080"
    meta = {
        "proxy": raw,
        "nested": {"password": "nested-secret", "safe": "visible"},
        "items": [{"token": "list-secret"}],
        "note": "see https://user:note-secret@example.com/?token=query-secret",
    }

    result = storage.sanitize_metadata_dict("profile", meta)

    assert meta["proxy"] == raw
    original_nested = meta["nested"]
    assert isinstance(original_nested, dict)
    assert original_nested["password"] == "nested-secret"
    assert result["proxy"] == "http://user:***@proxy.example:8080"
    assert result["nested"] == {"password": "[REDACTED]", "safe": "visible"}
    assert result["items"] == [{"token": "[REDACTED]"}]
    assert storage.get_proxy("profile") == raw
    assert storage.restore_proxy_url("profile", result["proxy"]) == raw
    serialized = json.dumps(result)
    for secret in ("storage-secret", "nested-secret", "list-secret", "note-secret", "query-secret"):
        assert secret not in serialized


def test_sanitize_metadata_does_not_overwrite_keyring_with_mask() -> None:
    """Проверяет, что уже замаскированный proxy не заменяет исходный secret."""
    storage = KeyringProxyStorage(secret_manager=cast(SecretManager, MemorySecrets()))
    raw = "http://user:storage-secret@proxy.example:8080"
    storage.set_proxy("profile", raw)
    masked = "http://user:***@proxy.example:8080"

    result = storage.sanitize_metadata_dict("profile", {"proxy": masked})

    assert result["proxy"] == masked
    assert storage.get_proxy("profile") == raw
    assert storage.restore_proxy_url("profile", masked) == raw


def test_sanitize_metadata_fails_closed_for_invalid_proxy() -> None:
    """Проверяет безопасный плейсхолдер для некорректного proxy в метаданных."""
    storage = KeyringProxyStorage(secret_manager=cast(SecretManager, MemorySecrets()))
    raw = "http://user:storage-secret@proxy.example:bad"

    result = storage.sanitize_metadata_dict(
        "invalid-proxy-profile", {"proxy": raw, "safe": "visible"}
    )

    assert result == {"proxy": "***", "safe": "visible"}
    assert storage.get_proxy("invalid-proxy-profile") is None


def test_keyring_errors_log_only_exception_type() -> None:
    """Проверяет, что сообщения keyring не содержат текст исключения."""

    class FailingSecrets(MemorySecrets):
        def get_secret(self, key: str) -> str | None:
            raise RuntimeError("keyring-secret")

        def save_secret(self, key: str, value: str) -> None:
            raise RuntimeError("keyring-secret")

        def delete_secret(self, key: str) -> None:
            raise RuntimeError("keyring-secret")

    storage = KeyringProxyStorage(secret_manager=cast(SecretManager, FailingSecrets()))
    with patch("browser_stealth.proxy.storage.logger") as mock_logger:
        storage.get_proxy("profile")
        storage.set_proxy("profile", "http://proxy.example:8080")
        storage.delete_proxy("profile")

    rendered = repr(mock_logger.debug.call_args_list)
    assert "keyring-secret" not in rendered
    assert "RuntimeError" in rendered
