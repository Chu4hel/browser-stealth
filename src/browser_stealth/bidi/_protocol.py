"""Чистый разбор и валидация конвертов протокола WebDriver BiDi."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Protocol

from browser_stealth.bidi.exceptions import BiDiCommandError, BiDiProtocolError
from browser_stealth.redaction import safe_message


class CommandSender(Protocol):
    """Абстракция отправки команд WebDriver BiDi для доменных фасадов."""

    async def send_command(
        self,
        method: str,
        params: dict[str, object] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Отправляет команду WebDriver BiDi и возвращает результат.

        Args:
            method: Имя метода WebDriver BiDi.
            params: Параметры команды.
            timeout: Таймаут ожидания ответа в секундах.

        Returns:
            Содержимое поля ``result`` ответа.
        """
        ...


def parse_bidi_message(raw_message: str | bytes) -> dict[str, object]:
    """Разбирает сырое входящее сообщение WebDriver BiDi в JSON-объект.

    Args:
        raw_message: Строка или байты кадра WebSocket.

    Returns:
        Разобранный словарь сообщения.

    Raises:
        BiDiProtocolError: Если сообщение не является валидным JSON-объектом.
    """
    try:
        data = json.loads(raw_message)
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        raise BiDiProtocolError("Сообщение WebDriver BiDi не является корректным JSON") from err
    if not isinstance(data, dict):
        raise BiDiProtocolError("Сообщение WebDriver BiDi должно быть объектом JSON")
    return data


def decode_command_response(message: dict[str, object]) -> dict[str, object]:
    """Валидирует и извлекает полезную нагрузку ответа на команду BiDi.

    Args:
        message: Словарь ответа, сопоставленный с ожидающей командой по ``id``.

    Returns:
        Словарь ``result`` при успешном выполнении команды.

    Raises:
        BiDiCommandError: Если браузер вернул ответ с ``type == 'error'``.
        BiDiProtocolError: Если структура ответа нарушает спецификацию BiDi.
    """
    message_type = message.get("type")
    if message_type == "error":
        error_code = message.get("error")
        if not isinstance(error_code, str) or not error_code:
            raise BiDiProtocolError("Error response не содержит error code")
        error_data = message.get("data")
        raise BiDiCommandError(
            error_code,
            str(message.get("message", "")),
            error_data if isinstance(error_data, dict) else None,
        )
    if message_type != "success":
        raise BiDiProtocolError("Command response должен содержать type='success' или 'error'")

    raw_result = message.get("result")
    if not isinstance(raw_result, dict):
        raise BiDiProtocolError("Поле result должно быть объектом")
    return raw_result


def redact_session_identifiers(value: object, identifiers: Iterable[str]) -> str:
    """Формирует безопасное сообщение об ошибке с маскировкой ``sessionId``.

    Args:
        value: Исходное исключение или строка.
        identifiers: Набор идентификаторов сессии для замены на ``[REDACTED]``.

    Returns:
        Отредактированная строка без чувствительных идентификаторов.
    """
    text = safe_message(value)
    for identifier in identifiers:
        if identifier:
            text = re.sub(re.escape(identifier), "[REDACTED]", text, flags=re.IGNORECASE)
    return text
