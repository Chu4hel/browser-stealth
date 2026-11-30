"""Unit-тесты endpoint extraction и жизненного цикла BiDiSession."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from _bidi_server import (
    CONTEXT_ID,
    SESSION_ID,
    default_response,
    error_response,
    start_mock_bidi_server,
    success_response,
)

from browser_stealth.bidi.endpoint import resolve_bidi_endpoint
from browser_stealth.bidi.exceptions import (
    BiDiCommandError,
    BiDiError,
    BiDiProtocolError,
    BiDiSessionError,
)
from browser_stealth.bidi.session import BiDiSession, bidi_session, extract_bidi_url

PRE_ASSOCIATED_URL = f"wss://browser.example/session/{SESSION_ID}"
UNBOUND_URL = "wss://browser.example/session"


@pytest.mark.parametrize(
    "target",
    [
        PRE_ASSOCIATED_URL,
        SimpleNamespace(capabilities={"webSocketUrl": PRE_ASSOCIATED_URL}),
        SimpleNamespace(bidi_connection=PRE_ASSOCIATED_URL),
        SimpleNamespace(bidi_connection=SimpleNamespace(url=PRE_ASSOCIATED_URL)),
        SimpleNamespace(bidi_connection=SimpleNamespace(ws_url=PRE_ASSOCIATED_URL)),
    ],
)
def test_extract_bidi_url_supports_documented_sources(target: object) -> None:
    """Извлекает endpoint из URL, capabilities и bidi_connection."""
    assert extract_bidi_url(target) == PRE_ASSOCIATED_URL


def test_extract_bidi_url_prefers_capabilities_over_bidi_connection() -> None:
    """capabilities["webSocketUrl"] имеет приоритет над bidi_connection."""
    driver = SimpleNamespace(
        capabilities={"webSocketUrl": PRE_ASSOCIATED_URL},
        bidi_connection="ws://other.example/session",
    )

    assert extract_bidi_url(driver) == PRE_ASSOCIATED_URL


@pytest.mark.parametrize("invalid_url", [None, "", 123, UNBOUND_URL + "/not.a.uuid"])
def test_invalid_web_socket_url_does_not_fall_back_to_bidi_connection(
    invalid_url: object,
) -> None:
    """Некорректный webSocketUrl не заменяется другим источником или CDP."""
    driver = SimpleNamespace(
        capabilities={"webSocketUrl": invalid_url},
        bidi_connection=PRE_ASSOCIATED_URL,
    )

    with pytest.raises(ValueError, match="webSocketUrl|URL|session"):
        extract_bidi_url(driver)


@pytest.mark.parametrize(
    "target",
    [
        object(),
        SimpleNamespace(capabilities={}),
        SimpleNamespace(capabilities={"goog:chromeOptions": {"debuggerAddress": "localhost:9222"}}),
        SimpleNamespace(bidi_connection=object()),
    ],
)
def test_extract_bidi_url_rejects_missing_or_cdp_only_sources(target: object) -> None:
    """Отсутствие BiDi capability и CDP debuggerAddress не дают endpoint."""
    with pytest.raises(ValueError, match="Не удалось извлечь"):
        extract_bidi_url(target)


def test_extract_bidi_url_rejects_cdp_capability_without_fallback() -> None:
    """Явный CDP webSocketUrl отклоняется, даже если bidi_connection корректен."""
    driver = SimpleNamespace(
        capabilities={"webSocketUrl": "ws://localhost:9222/devtools/browser/browser-id"},
        bidi_connection=PRE_ASSOCIATED_URL,
    )

    with pytest.raises(ValueError, match="CDP endpoint"):
        extract_bidi_url(driver)


def test_extract_bidi_url_accepts_case_insensitive_driver_session_match() -> None:
    """Регистр session ID не влияет на проверку driver.session_id."""
    driver = SimpleNamespace(
        capabilities={"webSocketUrl": PRE_ASSOCIATED_URL},
        session_id=SESSION_ID.upper(),
    )

    assert resolve_bidi_endpoint(driver).session_id == SESSION_ID


def test_extract_bidi_url_rejects_driver_session_mismatch() -> None:
    """Разные session_id драйвера и endpoint дают ValueError."""
    driver = SimpleNamespace(
        capabilities={"webSocketUrl": PRE_ASSOCIATED_URL},
        session_id="22222222-2222-4222-8222-222222222222",
    )

    with pytest.raises(ValueError, match="не совпадает"):
        extract_bidi_url(driver)


def test_session_constructor_enforces_endpoint_mode_matrix() -> None:
    """Режим auto_create_session должен соответствовать типу endpoint."""
    with pytest.raises(BiDiSessionError, match="auto_create_session=True"):
        BiDiSession(UNBOUND_URL)

    owned = BiDiSession(UNBOUND_URL, auto_create_session=True)
    assert owned.owns_session
    assert owned.endpoint.session_id is None

    borrowed = BiDiSession(PRE_ASSOCIATED_URL)
    assert not borrowed.owns_session
    assert borrowed.session_id == SESSION_ID

    with pytest.raises(BiDiSessionError, match="pre-associated"):
        BiDiSession(PRE_ASSOCIATED_URL, auto_create_session=True)


def test_session_constructor_rejects_auto_create_for_selenium_driver() -> None:
    """Selenium driver всегда предоставляет borrowed-сессию."""
    driver = SimpleNamespace(capabilities={"webSocketUrl": PRE_ASSOCIATED_URL})

    with pytest.raises(BiDiSessionError, match="borrowed"):
        BiDiSession(driver, auto_create_session=True)


@pytest.mark.asyncio
async def test_owned_session_start_and_close_lifecycle() -> None:
    """Owned-сессия создаётся, подтверждает дерево и завершается через session.end."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.url, auto_create_session=True)
        async with session as entered:
            assert entered is session
            assert session.owns_session
            assert session.client.session_created
            assert session.session_id == SESSION_ID
            assert session.active_context_id == CONTEXT_ID
            assert session.declared_capabilities == {
                "browserName": "mock-browser",
                "browserVersion": "1.0",
                "platformName": "test-platform",
            }

            await session.start()
            assert [command["method"] for command in server.commands] == [
                "session.new",
                "browsingContext.getTree",
            ]
            assert server.commands[1]["params"] == {"maxDepth": 0}

        assert [command["method"] for command in server.commands] == [
            "session.new",
            "browsingContext.getTree",
            "session.end",
        ]
        assert not session.client.is_connected
        assert session.session_id is None
        assert session.active_context_id is None

        await session.close()
        assert len(server.commands_for("session.end")) == 1
        with pytest.raises(BiDiSessionError, match="повторно"):
            await session.start()


@pytest.mark.asyncio
async def test_borrowed_session_never_creates_or_ends_driver_session() -> None:
    """Borrowed-сессия только подтверждает endpoint и закрывает свой WebSocket."""
    async with start_mock_bidi_server() as server:
        driver = SimpleNamespace(
            capabilities={
                "webSocketUrl": server.session_url(),
                "browserName": "chrome",
                "browserVersion": "128.0",
            },
            session_id=SESSION_ID,
        )
        session = BiDiSession(driver)
        await session.start()
        try:
            assert not session.owns_session
            assert not session.client.session_created
            assert session.client.session_bound
            assert session.session_id == SESSION_ID
            assert session.active_context_id == CONTEXT_ID
            assert session.declared_capabilities == driver.capabilities
            assert [command["method"] for command in server.commands] == ["browsingContext.getTree"]
        finally:
            await session.close()

        assert [command["method"] for command in server.commands] == ["browsingContext.getTree"]
        assert not session.client.is_connected
        assert session.session_id is None
        assert session.active_context_id is None


@pytest.mark.asyncio
async def test_concurrent_start_and_close_are_serialized() -> None:
    """Параллельные start/close не создают повторную сессию и завершают ресурсы один раз."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.url, auto_create_session=True)
        await asyncio.gather(session.start(), session.start())
        assert len(server.commands_for("session.new")) == 1
        assert len(server.commands_for("browsingContext.getTree")) == 1

        await asyncio.gather(session.close(), session.close())
        assert len(server.commands_for("session.end")) == 1
        assert not session.client.is_connected
        assert session.session_id is None


@pytest.mark.asyncio
async def test_failed_session_new_cleans_transport_and_preserves_error() -> None:
    """Ответ session.new без sessionId не маскируется очисткой транспорта."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            success_response(command, {})
            if command["method"] == "session.new"
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.url, auto_create_session=True)
        with pytest.raises(BiDiProtocolError, match="sessionId"):
            await session.start()
        assert not session.client.is_connected
        assert session.session_id is None
        assert [command["method"] for command in server.commands] == ["session.new"]


@pytest.mark.asyncio
async def test_failed_owned_session_new_command_error_is_preserved() -> None:
    """BiDiCommandError от session.new пробрасывается после очистки транспорта."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "session.new":
            return error_response(command, "invalid argument")
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.url, auto_create_session=True)
        with pytest.raises(BiDiCommandError) as exc_info:
            await session.start()

        assert exc_info.value.error_code == "invalid argument"
        assert not session.client.is_connected
        assert session.session_id is None
        assert [command["method"] for command in server.commands] == ["session.new"]
        with pytest.raises(BiDiSessionError, match="повторно"):
            await session.start()


@pytest.mark.asyncio
async def test_malformed_get_tree_cleans_owned_session_and_is_reraised() -> None:
    """Malformed getTree сохраняет ошибку и завершает owned-сессию при очистке."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            success_response(command, {"contexts": "not-a-list"})
            if command["method"] == "browsingContext.getTree"
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.url, auto_create_session=True)
        with pytest.raises(BiDiProtocolError, match="contexts"):
            await session.start()
        assert not session.client.is_connected
        assert [command["method"] for command in server.commands] == [
            "session.new",
            "browsingContext.getTree",
            "session.end",
        ]


@pytest.mark.asyncio
async def test_get_tree_command_error_cleans_owned_session_and_is_reraised() -> None:
    """Ошибка getTree сохраняется, а owned-сессия завершается при очистке."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "browsingContext.getTree":
            return error_response(command, "no such frame")
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.url, auto_create_session=True)
        with pytest.raises(BiDiCommandError) as exc_info:
            await session.start()

        assert exc_info.value.error_code == "no such frame"
        assert [command["method"] for command in server.commands] == [
            "session.new",
            "browsingContext.getTree",
            "session.end",
        ]
        assert not session.client.is_connected
        assert session.session_id is None
        assert session.active_context_id is None


@pytest.mark.asyncio
async def test_cancelled_start_cleans_owned_session() -> None:
    """Отмена getTree запускает очистку owned-сессии и пробрасывает CancelledError."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any] | None:
        if command["method"] == "browsingContext.getTree":
            return None
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.url, auto_create_session=True)
        starting = asyncio.create_task(session.start())
        await server.wait_for_command("browsingContext.getTree")
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting

        assert [command["method"] for command in server.commands] == [
            "session.new",
            "browsingContext.getTree",
            "session.end",
        ]
        assert not session.client.is_connected
        assert session.session_id is None


@pytest.mark.asyncio
async def test_owned_close_still_closes_transport_when_session_end_fails() -> None:
    """Ошибка session.end не препятствует закрытию WebSocket и очистке полей."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "session.end":
            return error_response(command, "invalid session id")
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.url, auto_create_session=True)
        await session.start()
        await session.close()

        assert len(server.commands_for("session.end")) == 1
        assert not session.client.is_connected
        assert session.session_id is None
        assert session.active_context_id is None


@pytest.mark.asyncio
async def test_session_context_manager_closes_borrowed_transport_on_exception() -> None:
    """Исключение внутри контекста не меняет borrowed lifecycle и закрывает транспорт."""
    async with start_mock_bidi_server() as server:
        with pytest.raises(RuntimeError, match="сбой потребителя"):
            async with bidi_session(server.session_url()) as session:
                raise RuntimeError("сбой потребителя")

        assert not session.client.is_connected
        assert session.session_id is None
        assert server.commands_for("session.new") == []
        assert server.commands_for("session.end") == []


@pytest.mark.asyncio
async def test_empty_context_tree_is_valid_and_navigate_creates_tab() -> None:
    """Пустое дерево допустимо; navigate затем создаёт и использует новую вкладку."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "browsingContext.getTree":
            return success_response(command, {"contexts": []})
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        async with bidi_session(server.session_url()) as session:
            assert session.active_context_id is None
            result = await session.navigate("about:blank", wait="none")

            assert result["url"] == "about:blank"
            assert session.active_context_id == "ctx-new-tab"
            assert [command["method"] for command in server.commands] == [
                "browsingContext.getTree",
                "browsingContext.getTree",
                "browsingContext.create",
                "browsingContext.navigate",
            ]
            assert server.commands[-1]["params"] == {
                "context": "ctx-new-tab",
                "url": "about:blank",
                "wait": "none",
            }


@pytest.mark.asyncio
async def test_session_high_level_methods_forward_parameters() -> None:
    """Проверяет контексты, навигацию, evaluate и preload-обёртки сессии."""
    async with start_mock_bidi_server() as server:
        async with bidi_session(server.session_url()) as session:
            server.commands.clear()
            assert (await session.get_contexts())[0]["context"] == CONTEXT_ID
            assert await session.new_tab() == "ctx-new-tab"
            assert session.active_context_id == "ctx-new-tab"

            await session.close_tab("ctx-new-tab")
            assert session.active_context_id == CONTEXT_ID
            await session.close_tab("неактивная-вкладка")
            assert len(server.commands_for("browsingContext.getTree")) == 2

            navigation = await session.navigate(
                "https://example.com/next",
                context_id=CONTEXT_ID,
                wait="interactive",
            )
            assert navigation["url"] == "https://example.com/next"
            assert server.commands_for("browsingContext.navigate")[-1]["params"] == {
                "context": CONTEXT_ID,
                "url": "https://example.com/next",
                "wait": "interactive",
            }

            evaluated = await session.evaluate("document.title", await_promise=False)
            assert evaluated["result"]["value"] == "eval_result_123"
            assert server.commands_for("script.evaluate")[-1]["params"] == {
                "expression": "document.title",
                "target": {"context": CONTEXT_ID},
                "awaitPromise": False,
                "resultOwnership": "none",
            }
            assert await session.evaluate_value("1 + 1") == "eval_result_123"

            script_id = await session.add_preload_script(
                "() => {}",
                arguments=[{"type": "string", "value": "argument"}],
                contexts=[CONTEXT_ID],
                sandbox="test-sandbox",
            )
            assert script_id == "preload-script-uuid-999"
            assert server.commands_for("script.addPreloadScript")[-1]["params"] == {
                "functionDeclaration": "() => {}",
                "arguments": [{"type": "string", "value": "argument"}],
                "contexts": [CONTEXT_ID],
                "sandbox": "test-sandbox",
            }
            assert await session.remove_preload_script(script_id) == {}
            assert server.commands_for("script.removePreloadScript")[-1]["params"] == {
                "script": script_id
            }


@pytest.mark.asyncio
async def test_session_methods_reject_missing_context_and_malformed_create() -> None:
    """Нет контекста — BiDiError; malformed create — BiDiProtocolError."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            success_response(command, {"contexts": []})
            if command["method"] == "browsingContext.getTree"
            else default_response(command)
        ),
    ) as server:
        async with bidi_session(server.session_url()) as session:
            with pytest.raises(BiDiError, match="Нет активного контекста"):
                await session.evaluate("1 + 1")
            with pytest.raises(BiDiError, match="Не указан идентификатор контекста"):
                await session.close_tab()

    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            success_response(command, {})
            if command["method"] == "browsingContext.create"
            else default_response(command)
        ),
    ) as server:
        async with bidi_session(server.session_url()) as session:
            with pytest.raises(BiDiProtocolError, match="не содержит context"):
                await session.new_tab()
            assert session.active_context_id == CONTEXT_ID


@pytest.mark.asyncio
async def test_malformed_json_fails_pending_command_without_breaking_transport() -> None:
    """Malformed JSON завершает pending-команду, но listener продолжает работу."""
    hold_first_status = True

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any] | None:
        nonlocal hold_first_status
        if command["method"] == "session.status" and hold_first_status:
            hold_first_status = False
            return None
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        async with bidi_session(server.session_url()) as session:
            websocket = server.clients[0]
            pending = asyncio.create_task(session.client.session.status())
            await server.wait_for_command("session.status")
            await websocket.send("not-json")

            with pytest.raises(BiDiProtocolError, match="JSON"):
                await asyncio.wait_for(pending, timeout=1)
            assert (await session.client.session.status(timeout=1))["ready"] is True
