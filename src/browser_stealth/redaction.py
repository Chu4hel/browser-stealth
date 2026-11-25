"""Редактирование секретов в данных, URL и диагностических сообщениях."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any, Literal, overload
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field

FieldMode = Literal["hidden", "redacted", "all"]

DEFAULT_SENSITIVE_KEYS = frozenset(
    {
        "api-key",
        "assertion",
        "authorization",
        "client-secret",
        "cookie",
        "credential",
        "credentials",
        "csrf",
        "jwt",
        "passwd",
        "password",
        "proxy-authorization",
        "pwd",
        "secret",
        "session",
        "session-id",
        "signature",
        "token",
        "xsrf",
    }
)

_CYCLE_PLACEHOLDER = "[CYCLE]"
_TRUNCATED_PLACEHOLDER = "[TRUNCATED]"
_ALLOWED_SCHEMES = frozenset(
    {"about", "ftp", "http", "https", "socks4", "socks4a", "socks5", "socks5h", "ws", "wss"}
)
_CAMEL_BOUNDARY = re.compile(r"[a-z0-9](?=[A-Z])")
_KEY_SEPARATOR = re.compile(r"[^a-z0-9]+")
_INVALID_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_URL_IN_TEXT = re.compile(r"\b(?:https?|wss?|socks[45]h?)://[^\s<>\"']+", re.IGNORECASE)
_AUTH_HEADER = re.compile(
    r"(?i)(?<![a-z0-9])((?:authorization|proxy-authorization|cookie|set-cookie)"
    r"\s*[:=]\s*)[^\r\n]+"
)
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)(?<![a-z0-9])((?:[a-z0-9]+[_-])*"
    r"(?:password|passwd|pwd|token|api[_-]?key|secret|cookie|authorization|"
    r"session(?:[_-]?id)?|csrf|xsrf|jwt|assertion|signature)"
    r"\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
)
_AUTH_SCHEME = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[a-z0-9._~+/=-]+")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", re.DOTALL
)
_KNOWN_TOKEN = re.compile(
    r"(?i)\b(?:"
    r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|AIza[0-9A-Z_-]{35}|"
    r"gh[pousr]_[A-Z0-9]{20,}|github_pat_[A-Z0-9_]{20,}|"
    r"sk-[A-Z0-9_-]{16,}|xox[baprs]-[A-Z0-9-]{10,}|"
    r"glpat-[A-Z0-9_-]{20,}|ya29\.[A-Z0-9_-]+|"
    r"eyJ[A-Z0-9_-]*\.[A-Z0-9_-]+\.[A-Z0-9_-]+"
    r")\b"
)


class RedactionPolicy(BaseModel):
    """Политика редактирования секретов с безопасными значениями по умолчанию."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    field_mode: FieldMode = "hidden"
    sensitive_keys: frozenset[str] = Field(default=DEFAULT_SENSITIVE_KEYS)
    placeholder: str = Field(default="[REDACTED]", min_length=1)
    hidden_placeholder: str = Field(default="[HIDDEN]", min_length=1)
    max_depth: int = Field(default=20, ge=1, le=100)


DEFAULT_REDACTION_POLICY = RedactionPolicy()


def _key_words(value: str) -> tuple[str, ...]:
    """Разбивает имя ключа на слова без учёта регистра и разделителей."""
    separated = _CAMEL_BOUNDARY.sub(lambda match: f"{match.group(0)}_", value)
    return tuple(word for word in _KEY_SEPARATOR.split(separated.casefold()) if word)


@lru_cache(maxsize=128)
def _sensitive_word_patterns(keys: frozenset[str]) -> tuple[tuple[str, ...], ...]:
    """Нормализует набор чувствительных ключей один раз для политики."""
    return tuple(_key_words(key) for key in keys if _key_words(key))


def _contains_words(words: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    """Проверяет вхождение последовательности слов ключа."""
    if len(pattern) == 1:
        return pattern[0] in words
    width = len(pattern)
    return any(words[index : index + width] == pattern for index in range(len(words) - width + 1))


def _is_sensitive_key(key: str, policy: RedactionPolicy) -> bool:
    """Определяет, содержит ли имя ключа чувствительное слово или фразу."""
    words = _key_words(key)
    return any(
        _contains_words(words, pattern)
        for pattern in _sensitive_word_patterns(policy.sensitive_keys)
    )


def _scrub_text(value: str, policy: RedactionPolicy) -> str:
    """Применяет best-effort маскирование известных текстовых форматов."""
    text = _PRIVATE_KEY.sub(policy.placeholder, value)
    text = _AUTH_HEADER.sub(lambda match: f"{match.group(1)}{policy.placeholder}", text)
    text = _SENSITIVE_ASSIGNMENT.sub(lambda match: f"{match.group(1)}{policy.placeholder}", text)
    text = _AUTH_SCHEME.sub(lambda match: f"{match.group(0).split()[0]} {policy.placeholder}", text)
    text = _KNOWN_TOKEN.sub(policy.placeholder, text)

    def replace_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;:!?)]}":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        return f"{safe_url(raw, policy=policy)}{trailing}"

    return _URL_IN_TEXT.sub(replace_url, text)


def _redact(value: object, policy: RedactionPolicy, ancestors: set[int], depth: int) -> object:
    """Рекурсивно создаёт редактированную копию поддерживаемых структур."""
    if depth > policy.max_depth:
        return _TRUNCATED_PLACEHOLDER

    if isinstance(value, BaseModel):
        try:
            value = value.model_dump(mode="python")
        except Exception:
            return policy.placeholder

    if isinstance(value, str):
        return _scrub_text(value, policy)
    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, Mapping):
        identifier = id(value)
        if identifier in ancestors:
            return _CYCLE_PLACEHOLDER
        ancestors.add(identifier)
        try:
            result: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    result[policy.placeholder] = policy.placeholder
                    continue
                if depth + 1 > policy.max_depth:
                    result[key] = _TRUNCATED_PLACEHOLDER
                elif _is_sensitive_key(key, policy):
                    result[key] = policy.placeholder
                else:
                    result[key] = _redact(item, policy, ancestors, depth + 1)
            return result
        except Exception:
            return policy.placeholder
        finally:
            ancestors.remove(identifier)

    if isinstance(value, list):
        identifier = id(value)
        if identifier in ancestors:
            return _CYCLE_PLACEHOLDER
        ancestors.add(identifier)
        try:
            return [_redact(item, policy, ancestors, depth + 1) for item in value]
        except Exception:
            return policy.placeholder
        finally:
            ancestors.remove(identifier)

    if isinstance(value, tuple):
        identifier = id(value)
        if identifier in ancestors:
            return _CYCLE_PLACEHOLDER
        ancestors.add(identifier)
        try:
            return tuple(_redact(item, policy, ancestors, depth + 1) for item in value)
        except Exception:
            return policy.placeholder
        finally:
            ancestors.remove(identifier)

    return policy.placeholder


@overload
def redact(
    value: Mapping[str, Any], *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY
) -> dict[str, Any]: ...


@overload
def redact(
    value: list[Any], *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY
) -> list[Any]: ...


@overload
def redact(
    value: tuple[Any, ...], *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY
) -> tuple[Any, ...]: ...


@overload
def redact(
    value: BaseModel, *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY
) -> dict[str, Any]: ...


@overload
def redact(value: object, *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY) -> object: ...


def redact(value: object, *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY) -> object:
    """Возвращает редактированную копию словаря, списка, кортежа или Pydantic-модели.

    Args:
        value: Данные для редактирования. Исходное значение не изменяется.
        policy: Политика редактирования; по умолчанию безопасная.

    Returns:
        Новая структура с замаскированными секретами. Неподдерживаемые объекты,
        циклы и превышение глубины заменяются безопасными плейсхолдерами.
    """
    if not policy.enabled:
        return value
    return _redact(value, policy, set(), 0)


def safe_url(value: object, *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY) -> str:
    """Удаляет credentials и чувствительные query/fragment из URL.

    Args:
        value: URL или относительная ссылка.
        policy: Политика редактирования; по умолчанию безопасная.

    Returns:
        Безопасный URL либо плейсхолдер для пустого некорректного входа.
    """
    if not isinstance(value, str):
        return policy.placeholder
    if not value:
        return ""
    if not policy.enabled:
        return value
    if any(character.isspace() or ord(character) < 32 for character in value):
        return policy.placeholder
    if _INVALID_PERCENT.search(value):
        return policy.placeholder

    try:
        parsed = urlsplit(value)
    except (TypeError, ValueError):
        return policy.placeholder

    scheme = parsed.scheme.casefold()
    if scheme and scheme not in _ALLOWED_SCHEMES:
        return policy.placeholder
    if scheme == "about" and parsed.path.casefold() != "blank":
        return policy.placeholder
    if scheme in _ALLOWED_SCHEMES - {"about"} and not parsed.netloc:
        return policy.placeholder

    netloc = parsed.netloc.rsplit("@", 1)[-1]
    if parsed.netloc and not netloc:
        return policy.placeholder
    if netloc:
        try:
            validation = urlsplit(f"{scheme or 'http'}://{netloc}")
            if not validation.hostname:
                return policy.placeholder
            _ = validation.port
        except (TypeError, ValueError):
            return policy.placeholder

    try:
        query_items = parse_qsl(
            parsed.query,
            keep_blank_values=True,
            errors="strict",
            max_num_fields=1000,
        )
    except (TypeError, ValueError):
        return policy.placeholder

    safe_items = [
        (key, policy.placeholder if _is_sensitive_key(key, policy) else item)
        for key, item in query_items
    ]
    return urlunsplit((parsed.scheme, netloc, parsed.path, urlencode(safe_items), ""))


def safe_message(value: object, *, policy: RedactionPolicy = DEFAULT_REDACTION_POLICY) -> str:
    """Формирует диагностическое сообщение с best-effort редактированием секретов.

    Args:
        value: Строка, исключение или поддерживаемая структура данных.
        policy: Политика редактирования; по умолчанию безопасная.

    Returns:
        Строка без распознанных секретов. Произвольный текст нельзя гарантированно
        очистить, поэтому сырые секреты не следует включать в сообщения.
    """
    try:
        if not policy.enabled:
            return value if isinstance(value, str) else str(value)
        if isinstance(value, BaseException):
            name = type(value).__name__
            try:
                message = str(value)
            except Exception:
                return name
            return f"{name}: {_scrub_text(message, policy)}" if message else name
        if isinstance(value, str):
            return _scrub_text(value, policy)
        if isinstance(value, (Mapping, list, tuple, BaseModel)):
            redacted = redact(value, policy=policy)
            try:
                return json.dumps(
                    redacted,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            except (TypeError, ValueError):
                return policy.placeholder
        if value is None or isinstance(value, (bool, int, float)):
            return str(value)
        return policy.placeholder
    except Exception:
        return policy.placeholder


__all__ = [
    "DEFAULT_REDACTION_POLICY",
    "FieldMode",
    "RedactionPolicy",
    "redact",
    "safe_message",
    "safe_url",
]
