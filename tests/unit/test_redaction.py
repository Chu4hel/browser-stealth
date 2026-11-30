"""Тесты редактирования секретов в структурах, URL и сообщениях."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import BaseModel, ValidationError

from browser_stealth import RedactionPolicy, redact, safe_message, safe_url


class NestedPayload(BaseModel):
    username: str
    password: str
    details: dict[str, Any]


def test_policy_defaults_and_validation() -> None:
    """Проверяет безопасные defaults и запрет лишних полей."""
    policy = RedactionPolicy()
    assert policy.enabled is True
    assert policy.field_mode == "hidden"
    assert policy.placeholder == "[REDACTED]"
    assert policy.hidden_placeholder == "[HIDDEN]"

    with pytest.raises(ValidationError):
        RedactionPolicy.model_validate({"field_mode": "unknown"})
    with pytest.raises(ValidationError):
        RedactionPolicy.model_validate({"extra": True})
    with pytest.raises(ValidationError):
        RedactionPolicy(max_depth=0)


def test_redact_nested_structures_without_mutation() -> None:
    """Проверяет рекурсию, case-insensitive ключи и отсутствие мутации."""
    source: dict[str, Any] = {
        "Password": "password-sentinel",
        "nested": [
            {"apiKey": "api-sentinel", "safe": "visible"},
            ("Authorization: Bearer auth-sentinel", {"access_token": "token-sentinel"}),
        ],
    }

    result = redact(source)

    assert result == {
        "Password": "[REDACTED]",
        "nested": [
            {"apiKey": "[REDACTED]", "safe": "visible"},
            ("Authorization: [REDACTED]", {"access_token": "[REDACTED]"}),
        ],
    }
    assert source["Password"] == "password-sentinel"
    assert source["nested"][0]["apiKey"] == "api-sentinel"


def test_redact_pydantic_model_to_plain_dict() -> None:
    """Проверяет редактирование Pydantic-модели без изменения исходника."""
    source = NestedPayload(
        username="user",
        password="model-sentinel",
        details={"token": "nested-sentinel", "message": "ok"},
    )

    result = redact(source)

    assert isinstance(result, dict)
    assert result["password"] == "[REDACTED]"
    assert result["details"] == {"token": "[REDACTED]", "message": "ok"}
    assert source.password == "model-sentinel"
    assert source.details["token"] == "nested-sentinel"


def test_redact_cycles_depth_and_unknown_objects() -> None:
    """Проверяет fail-closed поведение для циклов, глубины и unknown objects."""
    cyclic: list[Any] = []
    cyclic.append(cyclic)
    assert redact(cyclic) == ["[CYCLE]"]

    nested = {"child": {"password": "too-deep"}}
    assert redact(nested, policy=RedactionPolicy(max_depth=1)) == {
        "child": {"password": "[TRUNCATED]"}
    }

    class SecretRepr:
        def __repr__(self) -> str:
            return "unknown-sentinel"

    assert redact({"value": SecretRepr()}) == {"value": "[REDACTED]"}
    assert "unknown-sentinel" not in safe_message({"value": SecretRepr()})


def test_redact_custom_policy_and_explicit_bypass() -> None:
    """Проверяет пользовательские ключи, плейсхолдер и явный bypass."""
    policy = RedactionPolicy(sensitive_keys=frozenset({"customer-key"}), placeholder="***")
    assert redact({"customer_key": "secret", "password": "visible"}, policy=policy) == {
        "customer_key": "***",
        "password": "visible",
    }

    raw = {"password": "raw-sentinel"}
    assert redact(raw, policy=RedactionPolicy(enabled=False)) is raw
    assert safe_url("https://user:pass@example.com", policy=RedactionPolicy(enabled=False)) == (
        "https://user:pass@example.com"
    )


def test_safe_url_removes_userinfo_fragment_and_sensitive_query() -> None:
    """Проверяет очистку credentials, query и fragment."""
    result = safe_url(
        "https://user:password-sentinel@example.com/login?token=token-sentinel&safe=yes#secret"
    )
    parsed = urlsplit(result)
    query = parse_qs(parsed.query)

    assert parsed.netloc == "example.com"
    assert parsed.fragment == ""
    assert query["token"] == ["[REDACTED]"]
    assert query["safe"] == ["yes"]
    assert "password-sentinel" not in result
    assert "token-sentinel" not in result
    assert "secret" not in result


def test_safe_url_supports_relative_links_and_rejects_malformed_values() -> None:
    """Проверяет относительные URL и fail-closed malformed/опасные схемы."""
    relative = safe_url("/login?api_key=api-sentinel&next=/home")
    assert parse_qs(urlsplit(relative).query) == {
        "api_key": ["[REDACTED]"],
        "next": ["/home"],
    }
    assert safe_url("") == ""
    assert safe_url("http://[::1") == "[REDACTED]"
    assert safe_url("http://example.com:bad") == "[REDACTED]"
    assert safe_url("https://example.com/%ZZ") == "[REDACTED]"
    assert safe_url("javascript:alert(1)") == "[REDACTED]"
    assert safe_url("about:blank") == "about:blank"


def test_safe_message_redacts_structures_and_known_text_patterns() -> None:
    """Проверяет структуры, headers, URL, JWT и API-key паттерны."""
    jwt_sentinel = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzZWNyZXQifQ.signature"
    api_sentinel = "AKIAABCDEFGHIJKLMNOP"
    source = {
        "password": "structured-sentinel",
        "message": (
            f"Authorization: Bearer auth-sentinel; token=query-sentinel; "
            f"url=https://user:url-sentinel@example.com/?api_key=url-query-sentinel; "
            f"jwt={jwt_sentinel}; key={api_sentinel}"
        ),
    }

    result = safe_message(source)
    parsed = json.loads(result)

    assert parsed["password"] == "[REDACTED]"
    for sentinel in (
        "structured-sentinel",
        "auth-sentinel",
        "query-sentinel",
        "url-sentinel",
        "url-query-sentinel",
        jwt_sentinel,
        api_sentinel,
    ):
        assert sentinel not in result


def test_safe_message_formats_exceptions_and_fails_closed() -> None:
    """Проверяет исключения и ошибки самого редактора."""
    result = safe_message(RuntimeError("token=exception-sentinel"))
    assert result == "RuntimeError: token=[REDACTED]"
    assert "exception-sentinel" not in result
    assert safe_message(object()) == "[REDACTED]"
