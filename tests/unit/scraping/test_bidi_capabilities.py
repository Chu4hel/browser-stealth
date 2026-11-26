"""Unit-тесты безопасной диагностики поддержки WebDriver BiDi."""

from __future__ import annotations

import asyncio
import json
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
from pydantic import ValidationError

from browser_stealth.bidi.capabilities import (
    BiDiCapabilityReport,
    BiDiOperationReport,
    get_bidi_capability_report,
)
from browser_stealth.bidi.client import BiDiClient
from browser_stealth.bidi.exceptions import BiDiCommandError
from browser_stealth.bidi.session import BiDiSession

OPERATION_METHODS = (
    "session.status",
    "session.new",
    "session.end",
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
)
SIDE_EFFECTING_METHODS = {
    "session.new",
    "session.end",
    "session.subscribe",
    "session.unsubscribe",
    "browsingContext.navigate",
    "browsingContext.create",
    "browsingContext.close",
    "script.addPreloadScript",
    "script.removePreloadScript",
}


def _operations(report: BiDiCapabilityReport) -> dict[str, BiDiOperationReport]:
    return {operation.method: operation for operation in report.operations}


@pytest.mark.asyncio
async def test_default_report_uses_only_safe_probes_and_filters_secrets() -> None:
    """По умолчанию report не меняет сессию и не сериализует секреты."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.session_url())
        await session.start()
        session.declared_capabilities.update(
            {
                "browserName": "chrome",
                "browserVersion": "128.0",
                "platformName": "linux",
                "webSocketUrl": server.session_url() + "?token=report-token#report-fragment",
                "sessionId": SESSION_ID,
                "custom:credentials": {
                    "username": "report-user",
                    "password": "report-password",
                },
                "custom:number": 42,
            }
        )
        server.commands.clear()

        report = await get_bidi_capability_report(session, timeout=1)
        operations = _operations(report)

        assert report.schema_version == 1
        assert report.session_bound is True
        assert report.browser_name == "chrome"
        assert report.browser_version == "128.0"
        assert report.declared_capabilities == {
            "browserName": "chrome",
            "browserVersion": "128.0",
            "platformName": "linux",
        }
        assert {operation.method for operation in report.operations} == set(OPERATION_METHODS)
        assert len(report.operations) == len(OPERATION_METHODS)
        assert [command["method"] for command in server.commands] == [
            "session.status",
            "browsingContext.getTree",
            "script.evaluate",
            "script.callFunction",
        ]
        assert server.commands[1]["params"] == {"maxDepth": 0}
        assert server.commands[2]["params"]["expression"] == "1 + 1"
        assert server.commands[2]["params"]["target"] == {"context": CONTEXT_ID}
        assert server.commands[3]["params"]["functionDeclaration"] == "() => 1 + 1"

        for method in (
            "session.status",
            "browsingContext.getTree",
            "script.evaluate",
            "script.callFunction",
        ):
            assert operations[method].status == "supported"
            assert operations[method].evidence == "probe"
        for method in SIDE_EFFECTING_METHODS:
            assert operations[method].status == "unknown"
            assert operations[method].evidence == "none"
        assert operations["session.new"].status == "unknown"
        assert operations["session.new"].evidence == "none"
        assert all(operation.implemented for operation in report.operations)
        assert all(
            operation.side_effecting is (operation.method in SIDE_EFFECTING_METHODS)
            for operation in report.operations
        )
        assert report.warnings == []

        serialized_values = (
            report.model_dump_json(),
            repr(report),
            json.dumps(report.model_dump(mode="json")),
        )
        for serialized in serialized_values:
            for secret in (
                server.session_url(),
                SESSION_ID,
                "report-user",
                "report-password",
                "report-token",
                "report-fragment",
                "custom:credentials",
            ):
                assert secret not in serialized

        await session.close()


@pytest.mark.asyncio
async def test_unbound_report_probes_only_status() -> None:
    """Непривязанный клиент получает unknown для операций, требующих сессию."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            report = await get_bidi_capability_report(client, probe_side_effects=True, timeout=1)
            operations = _operations(report)

            assert report.session_bound is False
            assert [command["method"] for command in server.commands] == ["session.status"]
            assert operations["session.status"].status == "supported"
            for method in OPERATION_METHODS[1:]:
                assert operations[method].status == "unknown"
                assert operations[method].evidence == "none"
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_owned_client_report_uses_session_new_lifecycle_evidence() -> None:
    """Созданная клиентом сессия подтверждает session.new без повторной команды."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            await client.session_new({"alwaysMatch": {"browserName": "mock-browser"}})
            server.commands.clear()
            report = await get_bidi_capability_report(client, timeout=1)
            operations = _operations(report)

            assert operations["session.new"].status == "supported"
            assert operations["session.new"].evidence == "lifecycle"
            assert operations["session.end"].status == "unknown"
            assert server.commands_for("session.new") == []
            assert server.commands_for("session.end") == []
            assert report.declared_capabilities == {
                "browserName": "mock-browser",
                "browserVersion": "1.0",
                "platformName": "test-platform",
            }
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_code", "expected_status"),
    [
        ("unknown command", "unsupported"),
        ("unsupported operation", "unsupported"),
        ("invalid argument", "failed"),
    ],
)
async def test_failed_session_new_is_reported_without_repeating_probe(
    error_code: str,
    expected_status: str,
) -> None:
    """Ошибка уже выполненного session.new сохраняется в отчёте без новой пробы."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            error_response(command, error_code)
            if command["method"] == "session.new"
            else default_response(command)
        ),
    ) as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            with pytest.raises(BiDiCommandError) as exc_info:
                await client.session_new()
            assert exc_info.value.error_code == error_code
            server.commands.clear()

            report = await get_bidi_capability_report(client, timeout=1)
            operation = _operations(report)["session.new"]

            assert operation.status == expected_status
            assert operation.evidence == "lifecycle"
            assert operation.error_code == error_code
            assert server.commands_for("session.new") == []
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_side_effect_probes_use_temporary_resources_and_clean_them_up() -> None:
    """Opt-in режим проверяет временные ресурсы и удаляет их после отчёта."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.session_url())
        await session.start()
        server.commands.clear()

        report = await get_bidi_capability_report(session, probe_side_effects=True, timeout=1)
        operations = _operations(report)

        assert [command["method"] for command in server.commands] == [
            "session.status",
            "session.subscribe",
            "session.unsubscribe",
            "browsingContext.getTree",
            "browsingContext.create",
            "browsingContext.navigate",
            "browsingContext.close",
            "script.evaluate",
            "script.callFunction",
            "script.addPreloadScript",
            "script.removePreloadScript",
        ]
        assert server.commands_for("session.subscribe")[0]["params"] == {
            "events": ["browsingContext.load"]
        }
        assert server.commands_for("session.unsubscribe")[0]["params"] == {
            "events": ["browsingContext.load"]
        }
        assert server.commands_for("browsingContext.create")[0]["params"] == {"type": "tab"}
        assert server.commands_for("browsingContext.navigate")[0]["params"] == {
            "context": "ctx-new-tab",
            "url": "about:blank",
            "wait": "none",
        }
        assert server.commands_for("browsingContext.close")[0]["params"] == {
            "context": "ctx-new-tab"
        }
        assert server.commands_for("script.evaluate")[0]["params"]["target"] == {
            "context": CONTEXT_ID
        }
        assert server.commands_for("script.addPreloadScript")[0]["params"] == {
            "functionDeclaration": "() => {}"
        }
        assert server.commands_for("script.removePreloadScript")[0]["params"] == {
            "script": "preload-script-uuid-999"
        }
        assert server.commands_for("session.new") == []
        assert server.commands_for("session.end") == []
        assert all(
            operations[method].status == "supported"
            for method in SIDE_EFFECTING_METHODS - {"session.new", "session.end"}
        )
        assert operations["session.new"].status == "unknown"
        assert operations["session.end"].status == "unknown"
        assert report.warnings == []

        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_code", "expected_status"),
    [
        ("unknown command", "unsupported"),
        ("unsupported operation", "unsupported"),
        ("invalid argument", "failed"),
        ("no such frame", "failed"),
        ("invalid session id", "failed"),
    ],
)
async def test_backend_error_classification(
    error_code: str,
    expected_status: str,
) -> None:
    """Только явные unsupported-коды отличаются от ошибок использования API."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            error_response(command, error_code)
            if command["method"] == "session.status"
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        server.commands.clear()

        report = await get_bidi_capability_report(session, timeout=1)
        operation = _operations(report)["session.status"]

        assert operation.status == expected_status
        assert operation.error_code == error_code
        assert operation.evidence == "probe"
        assert _operations(report)["browsingContext.getTree"].status == "supported"
        await session.close()


@pytest.mark.asyncio
async def test_unsafe_error_code_and_backend_message_are_not_exposed() -> None:
    """Небезопасный error code и message backend не попадают в отчёт."""
    secret = "backend-secret"

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "session.status":
            response = error_response(command, f"invalid argument token={secret}", secret)
            response["data"] = {"credentials": secret}
            return response
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        report = await get_bidi_capability_report(session, timeout=1)
        operation = _operations(report)["session.status"]

        assert operation.status == "failed"
        assert operation.error_code is None
        assert secret not in report.model_dump_json()
        assert secret not in operation.detail
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        (
            {
                "browserName": f"chrome-{SESSION_ID}",
                "browserVersion": "ws://user:password@browser.example/session?token=secret",
                "platformName": SESSION_ID,
            },
            {},
        ),
        (
            {
                "alwaysMatch": {
                    "browserName": "nested-browser",
                    "browserVersion": "1.2",
                    "platformName": "linux",
                    "custom:credentials": {"password": "nested-secret"},
                }
            },
            {
                "browserName": "nested-browser",
                "browserVersion": "1.2",
                "platformName": "linux",
            },
        ),
    ],
)
async def test_report_filters_unsafe_and_nested_capability_values(
    declared: dict[str, object],
    expected: dict[str, object],
) -> None:
    """В отчёт попадают только безопасные строковые capability-значения."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.session_url())
        await session.start()
        session.declared_capabilities = declared

        report = await get_bidi_capability_report(session, timeout=1)

        assert report.declared_capabilities == expected
        for secret in (SESSION_ID, "password", "secret", "ws://"):
            assert secret not in report.model_dump_json()
        await session.close()


@pytest.mark.asyncio
async def test_report_removes_session_identifier_from_backend_error_code() -> None:
    """sessionId в error code backend не раскрывается через отчёт."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            error_response(command, f"invalid argument {SESSION_ID}", SESSION_ID)
            if command["method"] == "session.status"
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        report = await get_bidi_capability_report(session, timeout=1)
        operation = _operations(report)["session.status"]

        assert operation.status == "failed"
        assert operation.error_code is None
        assert SESSION_ID not in report.model_dump_json()
        await session.close()


@pytest.mark.asyncio
async def test_protocol_error_is_failed_and_does_not_stop_other_probes() -> None:
    """Malformed response даёт failed, а диагностика продолжает безопасные пробы."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            {"id": command["id"], "type": "success", "result": None}
            if command["method"] == "session.status"
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        report = await get_bidi_capability_report(session, timeout=1)
        operations = _operations(report)

        assert operations["session.status"].status == "failed"
        assert operations["session.status"].error_code is None
        assert operations["session.status"].evidence == "probe"
        assert operations["browsingContext.getTree"].status == "supported"
        await session.close()


@pytest.mark.asyncio
async def test_timeout_is_failed_and_applied_to_probe() -> None:
    """Timeout одной пробы отражается в отчёте, а не прерывает диагностику."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            None if command["method"] == "session.status" else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        report = await get_bidi_capability_report(session, timeout=0.05)
        operations = _operations(report)

        assert operations["session.status"].status == "failed"
        assert operations["session.status"].error_code is None
        assert operations["browsingContext.getTree"].status == "supported"
        await session.close()


@pytest.mark.asyncio
async def test_missing_context_leaves_script_probes_unknown() -> None:
    """Без контекста evaluate/callFunction не отправляются и остаются unknown."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            success_response(command, {"contexts": []})
            if command["method"] == "browsingContext.getTree"
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        server.commands.clear()
        report = await get_bidi_capability_report(session, timeout=1)
        operations = _operations(report)

        assert operations["browsingContext.getTree"].status == "supported"
        assert operations["script.evaluate"].status == "unknown"
        assert operations["script.callFunction"].status == "unknown"
        assert server.commands_for("script.evaluate") == []
        assert server.commands_for("script.callFunction") == []
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failed_method", "dependent_method"),
    [
        ("session.subscribe", "session.unsubscribe"),
        ("browsingContext.create", "browsingContext.navigate"),
        ("browsingContext.create", "browsingContext.close"),
        ("script.addPreloadScript", "script.removePreloadScript"),
    ],
)
async def test_failed_prerequisite_leaves_dependent_probe_unknown(
    failed_method: str,
    dependent_method: str,
) -> None:
    """Ошибка prerequisite не выдаётся за unsupported зависимой операции."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            error_response(command, "invalid argument")
            if command["method"] == failed_method
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        server.commands.clear()
        report = await get_bidi_capability_report(session, probe_side_effects=True, timeout=1)
        operations = _operations(report)

        assert operations[failed_method].status == "failed"
        assert operations[dependent_method].status == "unknown"
        assert operations[dependent_method].evidence == "none"
        assert server.commands_for(dependent_method) == []
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "dependent_method"),
    [
        ("browsingContext.create", "browsingContext.close"),
        ("script.addPreloadScript", "script.removePreloadScript"),
    ],
)
async def test_missing_required_result_field_is_failed(
    method: str,
    dependent_method: str,
) -> None:
    """Успешный ответ без обязательного ID считается failed, а не supported."""
    async with start_mock_bidi_server(
        responder=lambda command, _websocket: (
            success_response(command, {})
            if command["method"] == method
            else default_response(command)
        ),
    ) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        report = await get_bidi_capability_report(session, probe_side_effects=True, timeout=1)
        operations = _operations(report)

        assert operations[method].status == "failed"
        assert operations[dependent_method].status == "unknown"
        await session.close()


@pytest.mark.asyncio
async def test_cleanup_failures_are_retried_and_reported_as_warnings() -> None:
    """Неудачная очистка подписки, вкладки и preload даёт warnings без исключения."""
    cleanup_methods = {
        "session.unsubscribe",
        "browsingContext.close",
        "script.removePreloadScript",
    }

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] in cleanup_methods:
            return error_response(command, "invalid argument")
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        report = await get_bidi_capability_report(session, probe_side_effects=True, timeout=1)

        assert len(server.commands_for("session.unsubscribe")) == 2
        assert len(server.commands_for("browsingContext.close")) == 2
        assert len(server.commands_for("script.removePreloadScript")) == 2
        assert report.warnings == [
            "Не удалось отписаться от browsingContext.load",
            "Не удалось удалить временный preload script",
            "Не удалось закрыть временную вкладку",
        ]
        await session.close()


@pytest.mark.asyncio
async def test_cancelled_report_still_closes_temporary_context() -> None:
    """Отмена report во время close не оставляет созданную временную вкладку."""
    hold_first_close = True

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any] | None:
        nonlocal hold_first_close
        if command["method"] == "browsingContext.close" and hold_first_close:
            hold_first_close = False
            return None
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        session = BiDiSession(server.session_url())
        await session.start()
        server.commands.clear()
        reporting = asyncio.create_task(
            get_bidi_capability_report(session, probe_side_effects=True, timeout=30)
        )
        await server.wait_for_command("browsingContext.close")
        reporting.cancel()

        with pytest.raises(asyncio.CancelledError):
            await reporting
        assert len(server.commands_for("browsingContext.close")) == 2
        assert server.commands_for("browsingContext.close")[-1]["params"] == {
            "context": "ctx-new-tab"
        }
        await session.close()


@pytest.mark.asyncio
async def test_report_redacts_owned_session_id_from_error_code() -> None:
    """Session ID в ошибочном коде не попадает в detail и не ломает модель отчёта."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "session.status":
            return error_response(command, f"invalid argument {SESSION_ID}")
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            await client.session_new()
            report = await get_bidi_capability_report(client, timeout=1)
            operation = _operations(report)["session.status"]

            assert operation.status == "failed"
            assert operation.error_code is None
            assert "[REDACTED]" in operation.detail
            assert SESSION_ID not in report.model_dump_json()
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_report_remembers_session_identifiers_after_disconnect() -> None:
    """Обрыв соединения не позволяет session ID просочиться через capabilities."""

    def responder(command: dict[str, Any], _websocket: Any) -> dict[str, Any]:
        if command["method"] == "session.new":
            return success_response(
                command,
                {
                    "sessionId": SESSION_ID,
                    "capabilities": {"browserName": f"chrome {SESSION_ID}"},
                },
            )
        return default_response(command)

    async with start_mock_bidi_server(responder=responder) as server:
        client = BiDiClient(server.url)
        await client.connect()
        try:
            await client.session_new()
            await server.close_clients()
            async with asyncio.timeout(1):
                while client.session_bound:
                    await asyncio.sleep(0)

            report = await get_bidi_capability_report(client, timeout=1)
            assert report.session_bound is False
            assert report.browser_name is None
            assert SESSION_ID not in report.model_dump_json()
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_capability_report_rejects_unknown_target_type() -> None:
    """Передача произвольного объекта даёт понятный TypeError."""
    with pytest.raises(TypeError, match="BiDiSession или BiDiClient"):
        await get_bidi_capability_report(object())  # type: ignore[arg-type]


def test_capability_report_models_are_frozen_and_forbid_extra_fields() -> None:
    """Pydantic-модели отчёта неизменяемы и запрещают лишние поля."""
    operation = BiDiOperationReport(
        method="session.status",
        implemented=True,
        status="supported",
        evidence="probe",
        side_effecting=False,
        detail="Операция успешно выполнена",
    )
    with pytest.raises(ValidationError):
        operation.status = "failed"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        BiDiOperationReport(**operation.model_dump(), unexpected="field")  # type: ignore[call-arg]

    report = BiDiCapabilityReport(
        session_bound=True,
        declared_capabilities={},
        operations=[operation],
        warnings=[],
    )
    with pytest.raises(ValidationError):
        report.session_bound = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        BiDiCapabilityReport(**report.model_dump(), unexpected="field")  # type: ignore[call-arg]
