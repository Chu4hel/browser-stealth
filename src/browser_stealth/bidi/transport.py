"""Транспортный слой WebSocket для клиента WebDriver BiDi."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Protocol

from browser_stealth.bidi.endpoint import redact_bidi_url
from browser_stealth.bidi.exceptions import BiDiConnectionError
from browser_stealth.connection import is_ws_closed
from browser_stealth.redaction import safe_message

if TYPE_CHECKING:
    import websockets.asyncio.client


class BiDiTransport(Protocol):
    """Абстракция двунаправленного текстового транспорта для WebDriver BiDi."""

    async def send(self, payload: str) -> None:
        """Отправляет сериализованное сообщение в транспорт.

        Args:
            payload: JSON-строка команды WebDriver BiDi.
        """
        ...

    async def close(self) -> None:
        """Закрывает транспортное соединение."""
        ...

    def is_closed(self) -> bool:
        """Проверяет, закрыто ли транспортное соединение.

        Returns:
            ``True``, если соединение закрыто или разорвано.
        """
        ...

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        """Возвращает асинхронный итератор входящих сообщений.

        Returns:
            Асинхронный итератор сырых кадров WebSocket.
        """
        ...


BiDiTransportFactory = Callable[[str], Awaitable[BiDiTransport]]


class WebSocketsTransport:
    """Адаптер ``websockets.asyncio.client.ClientConnection`` под ``BiDiTransport``."""

    def __init__(self, ws: websockets.asyncio.client.ClientConnection) -> None:
        """Инициализирует транспорт поверх открытого WebSocket-соединения.

        Args:
            ws: Активное соединение ``websockets``.
        """
        self._ws = ws

    async def send(self, payload: str) -> None:
        """Отправляет строку в WebSocket.

        Args:
            payload: JSON-строка для отправки.
        """
        await self._ws.send(payload)

    async def close(self) -> None:
        """Закрывает WebSocket-соединение."""
        await self._ws.close()

    def is_closed(self) -> bool:
        """Проверяет состояние закрытия WebSocket-соединения.

        Returns:
            ``True``, если WebSocket закрыт.
        """
        return is_ws_closed(self._ws)

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        """Итерирует входящие сообщения WebSocket.

        Returns:
            Асинхронный итератор сообщений.
        """
        return self._ws.__aiter__()


async def connect_websockets_transport(ws_url: str) -> BiDiTransport:
    """Открывает WebSocket-соединение с WebDriver BiDi endpoint через ``websockets``.

    Args:
        ws_url: Валидный URL ``/session`` или ``/session/{sessionId}``.

    Returns:
        Готовый экземпляр ``BiDiTransport``.

    Raises:
        ImportError: Если пакет ``websockets`` не установлен.
        BiDiConnectionError: Если соединение установить не удалось.
    """
    try:
        import websockets
    except ImportError as err:
        raise ImportError(
            "Для работы с WebDriver BiDi установите пакет websockets: "
            "pip install browser-stealth[bidi]"
        ) from err

    try:
        ws = await websockets.connect(ws_url)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise BiDiConnectionError(
            f"Не удалось подключиться к WebDriver BiDi по адресу "
            f"{redact_bidi_url(ws_url)}: {safe_message(exc)}"
        ) from exc
    return WebSocketsTransport(ws)


__all__ = [
    "BiDiTransport",
    "BiDiTransportFactory",
    "WebSocketsTransport",
    "connect_websockets_transport",
]
