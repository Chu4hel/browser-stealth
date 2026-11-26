"""Общий loopback WebSocket-сервер для unit-тестов WebDriver BiDi."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import websockets
from websockets.asyncio.server import Server, ServerConnection

SESSION_ID = "11111111-1111-4111-8111-111111111111"
CONTEXT_ID = "ctx-top-1"

BiDiCommand = dict[str, Any]
BiDiResponse = dict[str, Any]
BiDiResponder = Callable[
    [BiDiCommand, ServerConnection],
    BiDiResponse | None | Awaitable[BiDiResponse | None],
]


def success_response(command: BiDiCommand, result: dict[str, Any] | None = None) -> BiDiResponse:
    """Создаёт успешный ответ с идентификатором исходной команды."""
    return {"id": command["id"], "type": "success", "result": result or {}}


def error_response(
    command: BiDiCommand,
    error_code: str,
    message: str = "Ошибка тестового BiDi backend",
) -> BiDiResponse:
    """Создаёт ошибочный ответ с идентификатором исходной команды."""
    return {
        "id": command["id"],
        "type": "error",
        "error": error_code,
        "message": message,
    }


def default_response(command: BiDiCommand) -> BiDiResponse:
    """Возвращает стандартный успешный ответ для поддерживаемых методов."""
    method = command.get("method")
    params = command.get("params", {})

    if method == "session.status":
        result: dict[str, Any] = {"ready": True, "message": "Готов"}
    elif method == "session.new":
        result = {
            "sessionId": SESSION_ID,
            "capabilities": {
                "browserName": "mock-browser",
                "browserVersion": "1.0",
                "platformName": "test-platform",
            },
        }
    elif method == "browsingContext.getTree":
        result = {
            "contexts": [
                {
                    "context": CONTEXT_ID,
                    "url": "https://example.com",
                    "children": [],
                }
            ]
        }
    elif method == "browsingContext.navigate":
        result = {"navigation": "nav-456", "url": params.get("url")}
    elif method == "browsingContext.create":
        result = {"context": "ctx-new-tab"}
    elif method == "script.evaluate":
        result = {
            "type": "success",
            "result": {"type": "string", "value": "eval_result_123"},
        }
    elif method == "script.callFunction":
        result = {
            "type": "success",
            "result": {"type": "number", "value": 42},
        }
    elif method == "script.addPreloadScript":
        result = {"script": "preload-script-uuid-999"}
    elif method == "error.command":
        return error_response(command, "invalid argument", "Custom test error message")
    else:
        result = {}
    return success_response(command, result)


@dataclass(slots=True)
class MockBiDiServer:
    """Состояние loopback-сервера и средства синхронизации тестов."""

    server: Server
    url: str
    commands: list[BiDiCommand] = field(default_factory=list)
    clients: list[ServerConnection] = field(default_factory=list)
    _client_event: asyncio.Event = field(default_factory=asyncio.Event)
    _command_event: asyncio.Event = field(default_factory=asyncio.Event)

    def session_url(self, session_id: str = SESSION_ID) -> str:
        """Возвращает URL pre-associated сессии на этом сервере."""
        base_url = self.url.removesuffix("/session")
        return f"{base_url}/session/{session_id}"

    def commands_for(self, method: str) -> list[BiDiCommand]:
        """Возвращает все полученные команды указанного метода."""
        return [command for command in self.commands if command.get("method") == method]

    async def wait_for_client(self) -> ServerConnection:
        """Дожидается первого подключения без фиксированной задержки."""
        while not self.clients:
            self._client_event.clear()
            await self._client_event.wait()
        return self.clients[0]

    async def wait_for_command(self, method: str, index: int = 0) -> BiDiCommand:
        """Дожидается команды по имени и её порядковому номеру."""
        while True:
            matches = self.commands_for(method)
            if len(matches) > index:
                return matches[index]
            self._command_event.clear()
            await self._command_event.wait()

    async def send_event(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Отправляет событие последнему подключённому клиенту."""
        if not self.clients:
            raise RuntimeError("Нет подключённого BiDi-клиента")
        await self.clients[-1].send(
            json.dumps({"type": "event", "method": method, "params": params or {}})
        )

    async def close_clients(self) -> None:
        """Закрывает все оставшиеся тестовые WebSocket-соединения."""
        await asyncio.gather(
            *(websocket.close() for websocket in self.clients),
            return_exceptions=True,
        )


@asynccontextmanager
async def start_mock_bidi_server(
    *,
    responder: BiDiResponder | None = None,
) -> AsyncIterator[MockBiDiServer]:
    """Запускает изолированный BiDi-сервер на случайном loopback-порту.

    Args:
        responder: Необязательный обработчик команд. Возврат ``None`` оставляет
            команду без ответа, что позволяет проверить timeout и отмену.

    Yields:
        Состояние сервера с журналом команд и средствами синхронизации.
    """
    mock: MockBiDiServer

    async def handler(websocket: ServerConnection) -> None:
        mock.clients.append(websocket)
        mock._client_event.set()
        try:
            async for raw_message in websocket:
                data = json.loads(raw_message)
                if not isinstance(data, dict):
                    raise TypeError("Тестовая команда BiDi должна быть объектом JSON")
                mock.commands.append(data)
                mock._command_event.set()

                response = (
                    responder(data, websocket) if responder is not None else default_response(data)
                )
                if inspect.isawaitable(response):
                    response = await response
                if response is not None:
                    await websocket.send(json.dumps(response))
        except websockets.exceptions.ConnectionClosed:
            pass

    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    mock = MockBiDiServer(server=server, url=f"ws://127.0.0.1:{port}/session")

    try:
        yield mock
    finally:
        server.close()
        await mock.close_clients()
        await server.wait_closed()


__all__ = [
    "CONTEXT_ID",
    "SESSION_ID",
    "MockBiDiServer",
    "default_response",
    "error_response",
    "start_mock_bidi_server",
    "success_response",
]
