"""Unit-тесты безопасных контрактов ошибок BrowserSession."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from pydantic import ValidationError

from browser_stealth.errors import CapabilityReport, SafeCause
from browser_stealth.exceptions import (
    BrowserSessionAntidetectError,
    BrowserSessionClosedError,
    BrowserSessionConfigurationError,
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    BrowserSessionProfileError,
    BrowserSessionTimeoutError,
    BrowserStealthError,
    NavigationDeniedError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.session._errors import raise_backend_error, translate_backend_error


def backend_error(
    name: str,
    *,
    module: str = "tests.backend",
    message: str = "token=backend-sentinel",
    bases: tuple[type[Exception], ...] = (Exception,),
    **attributes: object,
) -> Exception:
    """Создаёт исключение с заданным backend-именем без импорта зависимости."""
    namespace: dict[str, object] = {"__module__": module, **attributes}
    return type(name, bases, namespace)(message)


def test_base_error_serialization_defaults() -> None:
    """Пустая ошибка сохраняет прежний конструктор и безопасную схему."""
    error = BrowserStealthError()

    assert error.args == ()
    assert str(error) == ""
    assert error.to_dict() == {
        "schema_version": 1,
        "code": "browser_stealth_error",
        "kind": "unknown",
        "retryable": False,
        "message": "",
        "operation": None,
    }


def test_diagnostic_dtos_are_frozen_and_forbid_extra_fields() -> None:
    """SafeCause и CapabilityReport не допускают мутаций и неизвестных полей."""
    cause = SafeCause(
        code="backend_failure",
        kind="unknown",
        retryable=False,
        message="Безопасная ошибка",
    )
    report = CapabilityReport(
        provider="playwright",
        operation="pages",
        supported=True,
    )

    with pytest.raises(ValidationError, match="frozen_instance"):
        setattr(cause, "code", "changed")
    with pytest.raises(ValidationError, match="frozen_instance"):
        setattr(report, "supported", False)
    with pytest.raises(ValidationError, match="extra_forbidden"):
        SafeCause.model_validate({**cause.model_dump(), "unexpected": True})
    with pytest.raises(ValidationError, match="extra_forbidden"):
        CapabilityReport.model_validate({**report.model_dump(), "unexpected": True})


def test_base_error_serialization_with_safe_cause_and_capabilities() -> None:
    """Сериализация включает только безопасные структуры и операцию."""
    cause = SafeCause(
        code="ConnectionError",
        kind="disconnected",
        retryable=True,
        message="ConnectionError: token=[REDACTED]",
        operation="new_page",
        error_type="ConnectionError",
    )
    capabilities = CapabilityReport(
        provider="playwright",
        operation="new_page",
        supported=False,
        required=("new_page",),
        missing=("new_page",),
    )
    error = BrowserStealthError(
        "исходное сообщение",
        code="page_unavailable",
        kind="disconnected",
        retryable=True,
        safe_message="token=override-sentinel",
        cause=cause,
        operation="new_page",
        capabilities=capabilities,
    )

    assert str(error) == "token=[REDACTED]"
    assert error.to_dict() == {
        "schema_version": 1,
        "code": "page_unavailable",
        "kind": "disconnected",
        "retryable": True,
        "message": "token=[REDACTED]",
        "operation": "new_page",
        "cause": cause.model_dump(mode="json"),
        "capabilities": capabilities.model_dump(mode="json"),
    }
    assert "override-sentinel" not in json.dumps(error.to_dict())
    assert "исходное сообщение" not in str(error)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("token=text-sentinel", "token=[REDACTED]"),
        (RuntimeError("password=exception-sentinel"), "RuntimeError: password=[REDACTED]"),
        (object(), "[REDACTED]"),
    ],
)
def test_base_error_redacts_positional_values(raw: object, expected: str) -> None:
    """Сырые позиционные значения не попадают в текст и JSON без редактирования."""
    error = BrowserStealthError(raw)

    assert str(error) == expected
    assert error.to_dict()["message"] == expected
    assert "sentinel" not in json.dumps(error.to_dict())


@pytest.mark.parametrize(
    "error_type",
    [
        BrowserStealthError,
        BrowserSessionError,
        BrowserSessionConfigurationError,
        BrowserSessionClosedError,
        BrowserSessionTimeoutError,
        BrowserSessionDisconnectedError,
        BrowserSessionProfileError,
        BrowserSessionAntidetectError,
        UnsupportedProviderCapabilityError,
        NavigationDeniedError,
    ],
)
def test_existing_positional_message_constructor(error_type: type[BrowserStealthError]) -> None:
    """Одна позиционная строка остаётся совместимой для всех ошибок сессии."""
    error = error_type("Операция недоступна")

    assert error.args == ("Операция недоступна",)
    assert str(error) == "Операция недоступна"
    assert error.to_dict()["message"] == "Операция недоступна"


def test_multiple_positional_strings_keep_exception_constructor() -> None:
    """Несколько позиционных строк по-прежнему принимаются базовым классом."""
    error = BrowserStealthError("первая", "вторая")

    assert error.args == ("первая", "вторая")
    assert str(error) == "('первая', 'вторая')"


@pytest.mark.parametrize(
    ("error_type", "code", "kind", "retryable"),
    [
        (BrowserSessionError, "browser_session_error", "unknown", False),
        (BrowserSessionConfigurationError, "configuration", "configuration", False),
        (BrowserSessionClosedError, "closed", "closed", False),
        (BrowserSessionTimeoutError, "timeout", "timeout", True),
        (BrowserSessionDisconnectedError, "disconnected", "disconnected", False),
        (BrowserSessionProfileError, "profile", "profile", False),
        (BrowserSessionAntidetectError, "antidetect", "antidetect", False),
        (
            UnsupportedProviderCapabilityError,
            "unsupported_capability",
            "unsupported_capability",
            False,
        ),
        (NavigationDeniedError, "navigation_denied", "navigation", False),
    ],
)
def test_session_error_class_defaults(
    error_type: type[BrowserSessionError],
    code: str,
    kind: str,
    retryable: bool,
) -> None:
    """Коды и категории session-ошибок стабильны и доступны как константы."""
    error = error_type()

    assert error_type.CODE == code
    assert error_type.KIND == kind
    assert error_type.RETRYABLE is retryable
    assert error.code == code
    assert error.kind == kind
    assert error.retryable is retryable


@pytest.mark.parametrize(
    ("error_type", "operation"),
    [
        (BrowserSessionTimeoutError, "new_page"),
        (BrowserSessionDisconnectedError, "pages"),
        (BrowserSessionProfileError, "profile_data"),
        (BrowserSessionAntidetectError, "antidetect"),
    ],
)
def test_new_session_errors_accept_safe_cause_and_operation(
    error_type: type[BrowserSessionError],
    operation: Any,
) -> None:
    """Новые ошибки принимают безопасную причину и явную операцию."""
    cause = SafeCause(
        code="backend_failure",
        kind=error_type.KIND,
        retryable=error_type.RETRYABLE,
        message="token=[REDACTED]",
        operation=operation,
        error_type="BackendError",
    )
    error = error_type(cause=cause, operation=operation)

    assert error.cause is cause
    assert error.operation == operation
    assert error.to_dict()["cause"] == cause.model_dump(mode="json")


def test_unsupported_capability_accepts_report_and_operation() -> None:
    """Отчёт о возможности добавляется без изменения одного строкового аргумента."""
    report = CapabilityReport(
        provider="selenium",
        operation="native_context",
        supported=False,
        required=("native_context",),
        missing=("native_context",),
    )
    error = UnsupportedProviderCapabilityError(
        "Нативный контекст не поддерживается",
        capabilities=report,
        operation="native_context",
    )

    assert error.args == ("Нативный контекст не поддерживается",)
    assert error.capabilities is report
    assert error.capabilities.schema_version == 1
    assert error.operation == "native_context"
    assert error.to_dict()["capabilities"] == report.model_dump(mode="json")


@pytest.mark.parametrize(
    ("exc", "provider", "expected_type", "code", "kind", "retryable"),
    [
        pytest.param(
            asyncio.TimeoutError("token=backend-sentinel"),  # noqa: UP041
            "playwright",
            BrowserSessionTimeoutError,
            "timeout",
            "timeout",
            True,
            id="asyncio-timeout",
        ),
        pytest.param(
            TimeoutError("token=backend-sentinel"),
            "nodriver",
            BrowserSessionTimeoutError,
            "timeout",
            "timeout",
            True,
            id="builtin-timeout",
        ),
        pytest.param(
            backend_error("TimeoutException", module="selenium.common.exceptions"),
            "selenium",
            BrowserSessionTimeoutError,
            "timeout",
            "timeout",
            True,
            id="selenium-timeout",
        ),
        pytest.param(
            backend_error("TimeoutError", module="playwright._impl._errors"),
            "playwright",
            BrowserSessionTimeoutError,
            "timeout",
            "timeout",
            True,
            id="playwright-timeout",
        ),
        pytest.param(
            backend_error("ConnectionClosed", module="websockets.exceptions"),
            "playwright",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="websocket-closed",
        ),
        pytest.param(
            backend_error("ConnectionClosed", module="nodriver.core.connection"),
            "nodriver",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="nodriver-closed",
        ),
        pytest.param(
            ConnectionError("token=backend-sentinel"),
            "nodriver",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="builtin-connection",
        ),
        pytest.param(
            backend_error("InvalidSessionIdException", module="selenium.common.exceptions"),
            "selenium",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="selenium-invalid-session",
        ),
        pytest.param(
            backend_error("BiDiConnectionError", module="browser_stealth.bidi.exceptions"),
            "bidi",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="bidi-connection",
        ),
        pytest.param(
            backend_error("BiDiTimeoutError", module="browser_stealth.bidi.exceptions"),
            "bidi",
            BrowserSessionTimeoutError,
            "timeout",
            "timeout",
            True,
            id="bidi-timeout",
        ),
        pytest.param(
            backend_error("BiDiSessionError", module="browser_stealth.bidi.exceptions"),
            "bidi",
            BrowserSessionError,
            "bidi_session",
            "protocol",
            False,
            id="bidi-session",
        ),
        pytest.param(
            backend_error("BiDiProtocolError", module="browser_stealth.bidi.exceptions"),
            "bidi",
            BrowserSessionError,
            "bidi_protocol",
            "protocol",
            False,
            id="bidi-protocol",
        ),
        pytest.param(
            backend_error(
                "BiDiCommandError",
                module="browser_stealth.bidi.exceptions",
                error_code="invalid argument",
            ),
            "bidi",
            BrowserSessionError,
            "bidi_command_invalid_argument",
            "configuration",
            False,
            id="bidi-command",
        ),
        pytest.param(
            backend_error(
                "BiDiCommandError",
                module="browser_stealth.bidi.exceptions",
                error_code="no such browsing context",
            ),
            "bidi",
            BrowserSessionError,
            "bidi_command_no_such_browsing_context",
            "disconnected",
            False,
            id="bidi-missing-context",
        ),
        pytest.param(
            backend_error(
                "BiDiCommandError",
                module="browser_stealth.bidi.exceptions",
                error_code="unsupported operation",
            ),
            "bidi",
            BrowserSessionError,
            "bidi_command_unsupported_operation",
            "unsupported_capability",
            False,
            id="bidi-unsupported-operation",
        ),
        pytest.param(
            backend_error(
                "BiDiCommandError",
                module="browser_stealth.bidi.exceptions",
                error_code="operation timed out",
            ),
            "bidi",
            BrowserSessionError,
            "bidi_command_operation_timed_out",
            "timeout",
            True,
            id="bidi-command-timeout",
        ),
        pytest.param(
            backend_error("Error", module="playwright.async_api", closed=True),
            "playwright",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="playwright-closed-flag",
        ),
        pytest.param(
            backend_error("Error", module="playwright.async_api", code="TargetClosed"),
            "playwright",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="playwright-code",
        ),
        pytest.param(
            backend_error("TargetClosedError", module="playwright.async_api"),
            "playwright",
            BrowserSessionDisconnectedError,
            "disconnected",
            "disconnected",
            False,
            id="playwright-type-name",
        ),
        pytest.param(
            backend_error(
                "Error",
                module="playwright.async_api",
                message="TargetClosed TimeoutException ConnectionClosed",
            ),
            "playwright",
            BrowserSessionError,
            "browser_session_error",
            "unknown",
            False,
            id="playwright-message-is-not-classification",
        ),
        pytest.param(
            RuntimeError("TimeoutException ConnectionClosed token=backend-sentinel"),
            "nodriver",
            BrowserSessionError,
            "browser_session_error",
            "unknown",
            False,
            id="unknown",
        ),
    ],
)
def test_backend_error_classification(
    exc: BaseException,
    provider: str,
    expected_type: type[BrowserSessionError],
    code: str,
    kind: str,
    retryable: bool,
) -> None:
    """Таблица классификации проверяет тип, код, категорию и повторяемость."""
    translated = translate_backend_error(exc, provider=provider, operation="launch")

    assert type(translated) is expected_type
    assert translated.code == code
    assert translated.kind == kind
    assert translated.retryable is retryable
    assert translated.operation == "launch"
    assert translated.cause is not None
    assert translated.cause.operation == "launch"
    assert translated.cause.error_type == type(exc).__name__
    assert translated.cause.kind == kind
    assert translated.cause.retryable is retryable
    assert "backend-sentinel" not in str(translated)
    assert "backend-sentinel" not in json.dumps(translated.to_dict())
    assert "backend-sentinel" not in json.dumps(translated.cause.model_dump(mode="json"))


def test_translate_does_not_wrap_browser_stealth_error() -> None:
    """Готовая ошибка библиотеки возвращается тем же объектом."""
    error = BrowserSessionConfigurationError("Некорректная конфигурация")

    translated = translate_backend_error(error, provider="selenium", operation="attach")

    assert translated is error
    assert translated.operation is None


def test_raise_backend_error_preserves_original_as_cause() -> None:
    """Helper поднимает обёртку с оригиналом только в цепочке ``__cause__``."""
    original = ConnectionError("password=backend-sentinel")

    with pytest.raises(BrowserSessionDisconnectedError) as caught:
        raise_backend_error(original, provider="nodriver", operation="new_page")

    assert caught.value.__cause__ is original
    assert caught.value.operation == "new_page"
    assert "backend-sentinel" not in str(caught.value)
    assert "backend-sentinel" not in json.dumps(caught.value.to_dict())


def test_raise_backend_error_does_not_double_wrap() -> None:
    """Helper не создаёт обёртку над ошибкой browser-stealth."""
    error = BrowserSessionClosedError("Сессия закрыта")

    with pytest.raises(BrowserSessionClosedError) as caught:
        raise_backend_error(error, provider="playwright", operation="pages")

    assert caught.value is error
    assert caught.value.__cause__ is None


def test_cancelled_error_is_never_wrapped() -> None:
    """Отмена возвращается тем же объектом и без безопасной обёртки."""
    cancelled = asyncio.CancelledError("token=backend-sentinel")

    with pytest.raises(asyncio.CancelledError) as translated:
        translate_backend_error(cancelled, provider="bidi", operation="launch")
    with pytest.raises(asyncio.CancelledError) as raised:
        raise_backend_error(cancelled, provider="bidi", operation="launch")

    assert translated.value is cancelled
    assert raised.value is cancelled
    assert cancelled.__cause__ is None


def test_backend_diagnostics_never_serialize_raw_message_or_unsafe_code() -> None:
    """DOM, HTTP body и query остаются только в исходном ``__cause__``."""
    payload = "<html><body>dom-sentinel?token=query-sentinel</body></html>"
    original = backend_error(
        "Error",
        module="playwright.async_api",
        message=payload,
        code="https://example.com/?token=code-sentinel",
    )

    translated = translate_backend_error(original, provider="playwright", operation="pages")

    assert translated.cause is not None
    assert translated.cause.code == "Error"
    assert translated.cause.error_type == "Error"
    assert translated.cause.message == "Error: ошибка backend при операции pages"
    serialized = json.dumps(translated.to_dict())
    for secret in ("dom-sentinel", "query-sentinel", "code-sentinel", payload):
        assert secret not in serialized
    assert str(original) == payload


def test_unsafe_bidi_command_code_is_replaced_with_generic_code() -> None:
    """Произвольный backend code не становится машинным кодом команды."""
    original = backend_error(
        "BiDiCommandError",
        module="browser_stealth.bidi.exceptions",
        error_code="invalid argument?token=command-sentinel",
    )

    translated = translate_backend_error(original, provider="bidi", operation="navigation")

    assert translated.code == "bidi_command_failed"
    assert translated.cause is not None
    assert translated.cause.code == "BiDiCommandError"
    assert "command-sentinel" not in json.dumps(translated.to_dict())
