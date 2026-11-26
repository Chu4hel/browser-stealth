"""Разрешение и валидация WebDriver BiDi endpoints."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from browser_stealth.redaction import safe_url

_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@dataclass(frozen=True, slots=True)
class BiDiEndpoint:
    """Разрешённая конечная точка WebDriver BiDi."""

    url: str
    session_id: str | None = None
    is_pre_associated: bool = False


def parse_bidi_url(url: str) -> BiDiEndpoint:
    """Проверяет стандартный WebSocket URL WebDriver BiDi.

    Args:
        url: URL вида ``ws://host/session`` или ``ws://host/session/{sessionId}``.

    Returns:
        Разобранный endpoint с идентификатором pre-associated сессии.

    Raises:
        ValueError: Если URL не соответствует WebDriver BiDi.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("WebDriver BiDi URL должен быть непустой строкой")
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url
    ):
        raise ValueError("WebDriver BiDi URL содержит пробелы или управляющие символы")
    if "\\" in url:
        raise ValueError("WebDriver BiDi URL содержит недопустимый обратный слэш")

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("WebDriver BiDi URL имеет неверный host или порт") from exc

    if parsed.scheme not in {"ws", "wss"}:
        raise ValueError("Недопустимый протокол WebDriver BiDi URL: ожидалось ws:// или wss://")
    if not hostname:
        raise ValueError("WebDriver BiDi URL не содержит hostname")
    if parsed.netloc.rsplit("@", 1)[-1].endswith(":"):
        raise ValueError("WebDriver BiDi URL содержит пустой порт")
    if parsed.fragment or "#" in url:
        raise ValueError("WebDriver BiDi URL не должен содержать fragment")

    if parsed.path == "/session":
        return BiDiEndpoint(url=url)

    prefix = "/session/"
    if not parsed.path.startswith(prefix):
        if parsed.path.startswith(("/devtools/browser", "/devtools/page")):
            raise ValueError(
                "CDP endpoint /devtools/browser или /devtools/page не является WebDriver BiDi. "
                "Включите capability webSocketUrl: True в Selenium WebDriver"
            )
        raise ValueError(
            "WebDriver BiDi URL должен использовать путь /session или /session/{sessionId}"
        )

    raw_session_id = parsed.path[len(prefix) :]
    if not _SESSION_ID_PATTERN.fullmatch(raw_session_id):
        raise ValueError(
            "Идентификатор сессии в BiDi URL должен быть непустым значением из букв, цифр, _ и -"
        )

    return BiDiEndpoint(
        url=url,
        session_id=raw_session_id,
        is_pre_associated=True,
    )


def resolve_bidi_endpoint(target: str | object) -> BiDiEndpoint:
    """Извлекает BiDi endpoint из URL или Selenium WebDriver.

    Args:
        target: Прямой WebSocket URL либо объект Selenium WebDriver.

    Returns:
        Проверенный BiDi endpoint.

    Raises:
        ValueError: Если корректный BiDi endpoint отсутствует или конфликтует с драйвером.
    """
    if isinstance(target, str):
        return parse_bidi_url(target)

    capabilities = getattr(target, "capabilities", None)
    if isinstance(capabilities, Mapping) and "webSocketUrl" in capabilities:
        endpoint = parse_bidi_url(_require_url(capabilities["webSocketUrl"], "webSocketUrl"))
        _validate_driver_session(target, endpoint)
        return endpoint

    connection = getattr(target, "bidi_connection", None)
    if isinstance(connection, str):
        endpoint = parse_bidi_url(connection)
        _validate_driver_session(target, endpoint)
        return endpoint
    if connection is not None:
        for attribute in ("url", "ws_url"):
            candidate = getattr(connection, attribute, None)
            if candidate is not None:
                endpoint = parse_bidi_url(_require_url(candidate, attribute))
                _validate_driver_session(target, endpoint)
                return endpoint

    raise ValueError(
        f"Не удалось извлечь WebDriver BiDi WebSocket URL из объекта {type(target).__name__}. "
        "Убедитесь, что драйвер запущен с опцией webSocketUrl: True или передан валидный URL ws://."
    )


def redact_bidi_url(url: str) -> str:
    """Удаляет credentials/query и маскирует идентификатор сессии в URL.

    Args:
        url: Диагностический WebDriver BiDi URL.

    Returns:
        Безопасное представление endpoint.
    """
    safe = safe_url(url)
    try:
        parsed = urlsplit(safe)
    except ValueError:
        return "[REDACTED]"
    path = parsed.path
    prefix = "/session/"
    if path.startswith(prefix):
        path = f"{prefix}[REDACTED]"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _require_url(value: object, source: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{source} должен содержать непустой WebDriver BiDi URL")
    return value


def _validate_driver_session(target: object, endpoint: BiDiEndpoint) -> None:
    driver_session_id = getattr(target, "session_id", None)
    if (
        endpoint.session_id is not None
        and isinstance(driver_session_id, str)
        and driver_session_id.casefold() != endpoint.session_id.casefold()
    ):
        raise ValueError(
            "session_id Selenium WebDriver не совпадает с идентификатором в webSocketUrl"
        )


__all__ = [
    "BiDiEndpoint",
    "parse_bidi_url",
    "redact_bidi_url",
    "resolve_bidi_endpoint",
]
