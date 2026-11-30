"""Unit-тесты строгой семантики клиента WebDriver BiDi."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any

import pytest
import websockets
from _bidi_server import (
    CONTEXT_ID,
    SESSION_ID,
    default_response,
    start_mock_bidi_server,
    success_response,
)

from browser_stealth.bidi.client import BiDiClient
from browser_stealth.bidi.endpoint import parse_bidi_url, redact_bidi_url
from browser_stealth.bidi.exceptions import (
    BiDiCommandError,
    BiDiConnectionError,
    BiDiError,
    BiDiProtocolError,
    BiDiSessionError,
    BiDiTimeoutError,
)


@pytest.mark.parametrize(
    ("url", "session_id", "pre_associated"),
    [
        ("ws://localhost:9222/session", None, False),
        ("wss://browser.example/session", None, False),
        (f"ws://localhost:9222/session/{SESSION_ID}", SESSION_ID, True),
        (
            f"ws://localhost:9222/session/{SESSION_ID.replace('-', '')}",
            SESSION_ID.replace("-", ""),
            True,
        ),
        (
            f"wss://browser.example/session/{SESSION_ID.upper()}",
            SESSION_ID.upper(),
            True,
        ),
    ],
)
def test_parse_bidi_url_accepts_only_standard_session_paths(
    url: str,
    session_id: str | None,
    pre_associated: bool,
) -> None:
    """Разрешает только /session и /session/{sessionId}."""
    endpoint = parse_bidi_url(url)

    assert endpoint.url == url
    assert endpoint.session_id == session_id
    assert endpoint.is_pre_associated is pre_associated


@pytest.mark.parametrize(
    "url",
    [
        "ws://localhost:9222",
        "ws://localhost:9222/",
        "ws://localhost:9222/bidi",
        "ws://localhost:9222/session/",
        "ws://localhost:9222/session/not.a.uuid",
        f"ws://localhost:9222/session/{{{SESSION_ID}}}",
        f"ws://localhost:9222/session/{SESSION_ID}/extra",
        "ws://localhost:9222/session\\{SESSION_ID}",
        "ws://localhost:9222:/session",
        "ws://localhost:9222/session\x7f",
        "http://localhost:9222/session",
        "ws://localhost:9222/session#fragment",
        "ws://localhost:9222/session with-space",
        "ws://localhost:invalid/session",
        "ws:///session",
        "",
    ],
)
def test_parse_bidi_url_rejects_non_standard_endpoints(url: str) -> None:
    """Отклоняет нестандартные пути, протоколы и некорректные URL."""
    with pytest.raises(ValueError):
        parse_bidi_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "ws://localhost:9222/devtools/browser/browser-id",
        "ws://localhost:9222/devtools/page/page-id",
    ],
)
def test_parse_bidi_url_rejects_cdp_with_actionable_error(url: str) -> None:
    """CDP endpoint не выдаётся за BiDi и подсказывает webSocketUrl."""
    with pytest.raises(ValueError, match="CDP endpoint.*webSocketUrl"):
        parse_bidi_url(url)


def test_redact_bidi_url_hides_credentials_query_and_session_id() -> None:
    """Диагностический URL не раскрывает секреты и идентификатор сессии."""
    redacted = redact_bidi_url(
        f"wss://user:password@browser.example/session/{SESSION_ID}?token=secret"
    )

    assert redacted == "wss://browser.example/session/[REDACTED]"
    assert "password" not in redacted
    assert "token" not in redacted
    assert SESSION_ID not in redacted


@pytest.mark.asyncio
async def test_bidi_client_connect_and_close_are_idempotent() -> None:
    """Повторные connect/close не создают лишних соединений и не скрывают ошибки."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        assert not client.is_connected

        await asyncio.gather(*(client.connect() for _ in range(5)))
        assert client.is_connected
        assert len(server.clients) == 1

        await asyncio.gather(*(client.close() for _ in range(5)))
        assert not client.is_connected
        assert not client.session_bound

        with pytest.raises(BiDiSessionError, match="повторно"):
            await client.connect()


@pytest.mark.asyncio
async def test_bidi_client_concurrent_connect_and_close_finish_closed() -> None:
    """Конкурентные connect/close сериализуются и оставляют клиент закрытым."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()

        results = await asyncio.wait_for(
            asyncio.gather(
                *(client.connect() for _ in range(4)),
                *(client.close() for _ in range(4)),
                return_exceptions=True,
            ),
            timeout=2,
        )

        assert results == [None] * 8
        assert len(server.clients) == 1
        assert not client.is_connected
        assert not client.session_bound


@pytest.mark.asyncio
async def test_close_during_connect_waits_for_handshake_and_finishes_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close во время handshake сериализуется с connect и не оставляет сокет."""
    async with start_mock_bidi_server() as server:
        original_connect = websockets.connect
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_connect(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            await release.wait()
            return await original_connect(*args, **kwargs)

        monkeypatch.setattr(websockets, "connect", gated_connect)
        client = BiDiClient(server.url)
        connecting = asyncio.create_task(client.connect())
        await entered.wait()
        closing = asyncio.create_task(client.close())
        release.set()

        assert await asyncio.wait_for(
            asyncio.gather(connecting, closing),
            timeout=2,
        ) == [None, None]
        assert len(server.clients) == 1
        assert not client.is_connected
        assert not client.session_bound


@pytest.mark.asyncio
async def test_bidi_client_connection_error_is_terminal() -> None:
    """Ошибка подключения превращается в BiDiConnectionError без retry."""
    client = BiDiClient("ws://127.0.0.1:59999/session")

    with pytest.raises(BiDiConnectionError, match="Не удалось подключиться"):
        await client.connect()
    with pytest.raises(BiDiSessionError, match="повторно"):
        await client.connect()


@pytest.mark.asyncio
async def test_bidi_client_send_command_unconnected() -> None:
    """Команда до подключения завершается ошибкой соединения."""
    client = BiDiClient("ws://127.0.0.1:59999/session")

    with pytest.raises(BiDiConnectionError, match="не подключён"):
        await client.send_command("session.status")


@pytest.mark.asyncio
async def test_unbound_client_allows_only_status_and_new() -> None:
    """До session.new разрешены только session.status и session.new."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            status = await client.session.status()
            assert status["ready"] is True
            assert not client.session_bound
            assert client.session_id is None

            with pytest.raises(BiDiSessionError, match="привязанной"):
                await client.session.end()

            for method in (
                "session.subscribe",
                "session.unsubscribe",
                "browsingContext.getTree",
                "browsingContext.navigate",
                "browsingContext.create",
                "browsingContext.close",
                "script.evaluate",
                "script.callFunction",
                "script.addPreloadScript",
                "script.removePreloadScript",
            ):
                with pytest.raises(BiDiSessionError, match="не привязан"):
                    await client.send_command(method)

            assert [command["method"] for command in server.commands] == ["session.status"]
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_pre_associated_client_is_ready_without_status_or_new() -> None:
    """Pre-associated endpoint сразу готов, но не считается созданным клиентом."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        try:
            assert client.is_connected
            assert client.session_bound
            assert not client.session_created
            assert client.session_id == SESSION_ID
            assert (await client.browsing_context.get_tree())[0]["context"] == CONTEXT_ID

            with pytest.raises(BiDiSessionError, match="уже привязан"):
                await client.session.new()
            assert [command["method"] for command in server.commands] == ["browsingContext.getTree"]
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_session_new_binds_client_and_prevents_second_transition() -> None:
    """session.new подтверждает привязку и запрещает повторное создание сессии."""
    release = asyncio.Event()

    async def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any] | None:
        if command["method"] == "session.new":
            await release.wait()
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            first = asyncio.create_task(client.session.new())
            await server.wait_for_command("session.new")

            with pytest.raises(BiDiSessionError, match="уже выполняется"):
                await client.session.new()

            release.set()
            result = await asyncio.wait_for(first, timeout=2)
            assert result["sessionId"] == SESSION_ID
            assert client.session_id == SESSION_ID
            assert client.session_bound
            assert client.session_created

            with pytest.raises(BiDiSessionError, match="уже привязан"):
                await client.session.new()
            assert len(server.commands_for("session.new")) == 1
        finally:
            release.set()
            await client.close()


@pytest.mark.asyncio
async def test_invalid_session_new_response_does_not_bind_and_allows_retry() -> None:
    """Ответ без sessionId не создаёт ложную привязку и не блокирует retry."""
    new_calls = 0

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        nonlocal new_calls
        if command["method"] == "session.new":
            new_calls += 1
            if new_calls == 1:
                return success_response(command, {"capabilities": {}})
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            with pytest.raises(BiDiProtocolError, match="sessionId"):
                await client.session.new()
            assert not client.session_bound
            assert client.session_id is None
            assert not client.session_created

            result = await client.session.new()
            assert result["sessionId"] == SESSION_ID
            assert client.session_bound
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_bidi_client_methods_and_payload_do_not_include_session_id() -> None:
    """Проверяет высокоуровневые методы и отсутствие sessionId в payload."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            assert (await client.session.new())["sessionId"] == SESSION_ID
            assert (await client.browsing_context.get_tree())[0]["context"] == CONTEXT_ID
            assert (await client.browsing_context.navigate(CONTEXT_ID, "https://example.com"))[
                "url"
            ] == "https://example.com"
            assert (await client.browsing_context.create(type="tab"))["context"] == "ctx-new-tab"
            assert await client.browsing_context.close("ctx-new-tab") == {}

            evaluated = await client.script.evaluate("2 + 2", {"context": CONTEXT_ID})
            assert evaluated["result"]["value"] == "eval_result_123"
            called = await client.script.call_function("() => 42", {"context": CONTEXT_ID})
            assert called["result"]["value"] == 42

            script_id = await client.script.add_preload_script("() => console.log('preload')")
            assert script_id == "preload-script-uuid-999"
            assert await client.script.remove_preload_script(script_id) == {}

            for command in server.commands:
                assert set(command) == {"id", "method", "params"}
                assert "sessionId" not in command
                assert "sessionId" not in command["params"]
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_session_end_unbinds_client_and_prevents_reuse() -> None:
    """Успешный session.end снимает привязку и делает клиент terminal."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()
        await client.session.new()
        server.commands.clear()

        assert await client.session.end() == {}
        assert client.session_id is None
        assert not client.session_bound
        assert not client.is_connected
        with pytest.raises(BiDiError):
            await client.session.end()
        assert [command["method"] for command in server.commands] == ["session.end"]
        await client.close()


@pytest.mark.asyncio
async def test_concurrent_session_lifecycle_transition_is_rejected() -> None:
    """Пока session.new ожидает ответ, session.end не начинает второй transition."""
    entered = asyncio.Event()
    release = asyncio.Event()

    async def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "session.new":
            entered.set()
            await release.wait()
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.url)
        await client.connect()
        creating = asyncio.create_task(client.session.new())
        try:
            await entered.wait()
            with pytest.raises(BiDiSessionError, match="уже выполняется"):
                await client.session.end()
            release.set()
            result = await asyncio.wait_for(creating, timeout=1)
            assert result["sessionId"] == SESSION_ID
            assert client.session_bound
        finally:
            release.set()
            if not creating.done():
                creating.cancel()
                with suppress(asyncio.CancelledError):
                    await creating
            await client.close()


@pytest.mark.asyncio
async def test_invalid_response_id_fails_pending_without_breaking_listener() -> None:
    """bool в id ответа — protocol error, следующий ответ обрабатывается нормально."""
    hold_first_status = True

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any] | None:
        nonlocal hold_first_status
        if command["method"] == "session.status" and hold_first_status:
            hold_first_status = False
            return None
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        websocket = await server.wait_for_client()
        pending = asyncio.create_task(client.session.status())
        await server.wait_for_command("session.status")
        await websocket.send(json.dumps({"type": "success", "id": True, "result": {}}))

        with pytest.raises(BiDiProtocolError, match="id"):
            await asyncio.wait_for(pending, timeout=1)
        assert not client._pending_commands
        assert (await client.session.status(timeout=1))["ready"] is True
        await client.close()


@pytest.mark.asyncio
async def test_client_close_does_not_end_created_session() -> None:
    """Низкоуровневый close не отправляет session.end даже после session.new."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()
        await client.session.new()
        await client.close()

        assert [command["method"] for command in server.commands] == ["session.new"]
        assert client.session_id is None
        assert not client.session_bound


@pytest.mark.asyncio
async def test_bidi_client_command_error() -> None:
    """Ошибка backend сохраняет код, сообщение и данные."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        try:
            with pytest.raises(BiDiCommandError) as exc_info:
                await client.send_command("error.command")

            assert exc_info.value.error_code == "invalid argument"
            assert "Custom test error message" in exc_info.value.message
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_out_of_order_responses_are_matched_by_command_id() -> None:
    """Ответы в обратном порядке не меняют результаты команд."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: None,
    ) as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        try:
            tasks = [
                asyncio.create_task(client.send_command("probe.command", {"value": value}))
                for value in range(3)
            ]
            commands = [await server.wait_for_command("probe.command", index) for index in range(3)]
            websocket = await server.wait_for_client()

            for command in reversed(commands):
                await websocket.send(
                    json.dumps(success_response(command, {"value": command["params"]["value"]}))
                )

            results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=2)
            assert results == [{"value": 0}, {"value": 1}, {"value": 2}]
            assert len({command["id"] for command in commands}) == 3
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_remote_disconnect_fails_pending_command_immediately() -> None:
    """Закрытие WebSocket сервером немедленно будит pending-команду."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: None,
    ) as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        websocket = await server.wait_for_client()
        pending = asyncio.create_task(client.send_command("never.responds"))

        try:
            await server.wait_for_command("never.responds")
            await websocket.close()

            with pytest.raises(BiDiConnectionError, match="закрыт до получения ответа"):
                await asyncio.wait_for(pending, timeout=1)
            assert not client.is_connected
            assert not client.session_bound
            with pytest.raises(BiDiConnectionError, match="не подключён"):
                await client.send_command("session.status")
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_explicit_close_fails_all_pending_commands() -> None:
    """Явный close завершает все pending-команды без ожидания их timeout."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: None,
    ) as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        tasks = [
            asyncio.create_task(client.send_command(f"never.responds.{index}", timeout=30))
            for index in range(2)
        ]
        await server.wait_for_command("never.responds.1")

        await asyncio.wait_for(client.close(), timeout=1)
        results = await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=1,
        )

        assert all(isinstance(result, BiDiConnectionError) for result in results)
        assert not client.is_connected


@pytest.mark.asyncio
async def test_timeout_removes_pending_command_and_ignores_late_response() -> None:
    """Timeout удаляет pending future, а поздний ответ не портит следующую команду."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any] | None:
        if command["method"] == "slow.command":
            return None
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        websocket = await server.wait_for_client()
        try:
            with pytest.raises(BiDiTimeoutError, match="slow.command"):
                await client.send_command("slow.command", timeout=0.05)
            command = await server.wait_for_command("slow.command")
            await websocket.send(json.dumps(success_response(command, {"late": True})))

            assert (await client.session.status())["ready"] is True
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_cancel_removes_pending_command_and_ignores_late_response() -> None:
    """Отмена задачи удаляет pending future и не оставляет обработчик висеть."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            None if command["method"] == "cancelled.command" else default_response(command)
        ),
    ) as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        websocket = await server.wait_for_client()
        pending = asyncio.create_task(client.send_command("cancelled.command"))
        try:
            command = await server.wait_for_command("cancelled.command")
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending

            await websocket.send(json.dumps(success_response(command, {"late": True})))
            assert (await client.session.status())["ready"] is True
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_event_dispatch_and_listener_removal_are_synchronized() -> None:
    """Синхронные/асинхронные подписчики и wildcard получают события без sleep."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        received: list[dict[str, Any]] = []
        delivered = asyncio.Event()

        def on_load(params: dict[str, Any]) -> None:
            received.append({"sync": True, **params})

        async def on_async_load(params: dict[str, Any]) -> None:
            received.append({"async": True, **params})
            delivered.set()

        def on_any(params: dict[str, Any]) -> None:
            received.append({"wildcard": True, **params})

        client.events.on("browsingContext.load", on_load)
        client.events.on("browsingContext.load", on_async_load)
        client.events.on("*", on_any)
        try:
            await server.send_event(
                "browsingContext.load",
                {"context": CONTEXT_ID, "url": "https://example.com/loaded"},
            )
            await asyncio.wait_for(delivered.wait(), timeout=1)

            assert len(received) == 3
            assert {
                next(key for key in item if key in {"sync", "async", "wildcard"})
                for item in received
            } == {
                "sync",
                "async",
                "wildcard",
            }
            assert all(item["url"] == "https://example.com/loaded" for item in received)

            client.events.off("browsingContext.load", on_load)
            client.events.off("browsingContext.load", on_async_load)
            client.events.off("*", on_any)
            assert (await client.session.status())["ready"] is True
            assert len(received) == 3
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_missing_websockets_dependency_has_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отсутствие optional dependency сообщает нужный extra и завершает клиент."""
    client = BiDiClient("ws://localhost:9222/session")
    original_import = __import__

    def without_websockets(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "websockets":
            raise ImportError("websockets не установлен")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", without_websockets)
    with pytest.raises(ImportError, match=r"browser-stealth\[bidi\]"):
        await client.connect()
    assert not client.is_connected


@pytest.mark.asyncio
async def test_websockets_connect_cancellation_closes_client_state() -> None:
    """Отмена во время connect не оставляет клиент в состоянии connecting."""
    entered = asyncio.Event()

    async def blocked_connect(_url: str) -> Any:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(websockets, "connect", blocked_connect)
    client = BiDiClient("ws://localhost:9222/session")
    task = asyncio.create_task(client.connect())
    try:
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client.is_connected
        with pytest.raises(BiDiSessionError, match="повторно"):
            await client.connect()
    finally:
        monkeypatch.undo()
