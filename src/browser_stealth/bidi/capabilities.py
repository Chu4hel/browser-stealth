"""Диагностика фактической поддержки WebDriver BiDi операций."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from browser_stealth.bidi.client import BiDiClient
from browser_stealth.bidi.exceptions import (
    BiDiCommandError,
    BiDiConnectionError,
    BiDiProtocolError,
    BiDiSessionError,
    BiDiTimeoutError,
)
from browser_stealth.bidi.session import BiDiSession
from browser_stealth.redaction import safe_message

OperationStatus = Literal["supported", "unsupported", "unknown", "failed"]
OperationEvidence = Literal["probe", "lifecycle", "none"]


class BiDiOperationReport(BaseModel):
    """Результат проверки одной операции WebDriver BiDi."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: str
    implemented: bool
    status: OperationStatus
    evidence: OperationEvidence
    side_effecting: bool
    error_code: str | None = None
    detail: str


class BiDiCapabilityReport(BaseModel):
    """Безопасный отчёт о поддержке операций конкретным BiDi backend."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    session_bound: bool
    browser_name: str | None = None
    browser_version: str | None = None
    declared_capabilities: dict[str, object]
    operations: list[BiDiOperationReport]
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class _Operation:
    method: str
    side_effecting: bool = False


_OPERATIONS = (
    _Operation("session.status"),
    _Operation("session.new", side_effecting=True),
    _Operation("session.end", side_effecting=True),
    _Operation("session.subscribe", side_effecting=True),
    _Operation("session.unsubscribe", side_effecting=True),
    _Operation("browsingContext.getTree"),
    _Operation("browsingContext.create", side_effecting=True),
    _Operation("browsingContext.navigate", side_effecting=True),
    _Operation("browsingContext.close", side_effecting=True),
    _Operation("script.evaluate"),
    _Operation("script.callFunction"),
    _Operation("script.addPreloadScript", side_effecting=True),
    _Operation("script.removePreloadScript", side_effecting=True),
)
_UNSUPPORTED_ERRORS = frozenset({"unknown command", "unsupported operation"})
_ERROR_CODE_PATTERN = re.compile(r"^[a-z0-9 _-]{1,80}$")
_CAPABILITY_KEYS = ("browserName", "browserVersion", "platformName")
_CAPABILITY_VALUE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,159}$")
_UUID_PATTERN = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)


async def get_bidi_capability_report(
    target: BiDiSession | BiDiClient,
    *,
    probe_side_effects: bool = False,
    timeout: float = 5.0,
) -> BiDiCapabilityReport:
    """Проверяет операции, которые реально поддерживает BiDi backend.

    Args:
        target: Активный BiDiClient или BiDiSession.
        probe_side_effects: Разрешить временные вкладки, навигацию, подписки и preload scripts.
        timeout: Таймаут каждой пробы.

    Returns:
        Отчёт с раздельными статусами ``supported``, ``unsupported``, ``unknown`` и ``failed``.
    """
    client, declared, active_context = _resolve_target(target)
    session_identifiers = _session_identifiers(client)
    results: dict[str, BiDiOperationReport] = {}
    warnings: list[str] = []
    temporary_context: str | None = None
    subscribed = False
    preload_script: str | None = None

    def record(
        operation: _Operation,
        status: OperationStatus,
        *,
        evidence: OperationEvidence = "none",
        error_code: str | None = None,
        detail: str | None = None,
    ) -> None:
        results[operation.method] = BiDiOperationReport(
            method=operation.method,
            implemented=True,
            status=status,
            evidence=evidence,
            side_effecting=operation.side_effecting,
            error_code=error_code,
            detail=detail or _detail(status, error_code),
        )

    def unknown(operation: _Operation, detail: str) -> None:
        record(operation, "unknown", detail=detail)

    async def probe(operation: _Operation, awaitable: Awaitable[object]) -> object | None:
        status, value, error_code = await _run_probe(awaitable)
        record(
            operation,
            status,
            evidence="probe" if status != "unknown" else "none",
            error_code=error_code,
        )
        return value if status == "supported" else None

    try:
        for operation in _OPERATIONS:
            method = operation.method
            if method == "session.new":
                if client.session_created:
                    record(operation, "supported", evidence="lifecycle")
                elif client.last_session_new_error_code is not None:
                    error_code = _safe_error_code_value(client.last_session_new_error_code)
                    status: OperationStatus = (
                        "unsupported" if error_code in _UNSUPPORTED_ERRORS else "failed"
                    )
                    record(
                        operation,
                        status,
                        evidence="lifecycle",
                        error_code=error_code,
                    )
                else:
                    unknown(operation, "Для проверки требуется создание отдельной сессии")
                continue
            if method == "session.end":
                unknown(operation, "Завершение текущей сессии не используется как проба")
                continue
            if operation.side_effecting and not probe_side_effects:
                unknown(operation, "Побочная проба отключена; включите probe_side_effects=True")
                continue
            if method != "session.status" and not client.session_bound:
                unknown(operation, "WebSocket не привязан к сессии")
                continue

            if method == "session.status":
                await probe(operation, client.session.status(timeout=timeout))
            elif method == "session.subscribe":
                status, _, error_code = await _run_probe(
                    client.session.subscribe(["browsingContext.load"], timeout=timeout)
                )
                record(operation, status, evidence="probe", error_code=error_code)
                subscribed = status == "supported"
            elif method == "session.unsubscribe":
                if not subscribed:
                    unknown(operation, "Подписка не была подтверждена")
                else:
                    status, _, error_code = await _run_probe(
                        client.session.unsubscribe(["browsingContext.load"], timeout=timeout)
                    )
                    record(operation, status, evidence="probe", error_code=error_code)
                    if status == "supported":
                        subscribed = False
            elif method == "browsingContext.getTree":

                async def get_tree() -> object:
                    contexts = await client.browsing_context.get_tree(max_depth=0, timeout=timeout)
                    return contexts[0].get("context") if contexts else None

                value = await probe(operation, get_tree())
                if isinstance(value, str) and value:
                    active_context = value
            elif method == "browsingContext.create":
                value = await probe(operation, client.browsing_context.create(timeout=timeout))
                if isinstance(value, dict):
                    context = value.get("context")
                    if isinstance(context, str) and context:
                        temporary_context = context
                    elif results[method].status == "supported":
                        record(
                            operation,
                            "failed",
                            evidence="probe",
                            detail="Ответ не содержит context",
                        )
            elif method == "browsingContext.navigate":
                if not temporary_context:
                    unknown(operation, "Нет временного контекста после проверки create")
                else:
                    await probe(
                        operation,
                        client.browsing_context.navigate(
                            temporary_context, "about:blank", wait="none", timeout=timeout
                        ),
                    )
            elif method == "browsingContext.close":
                if not temporary_context:
                    unknown(operation, "Нет временного контекста после проверки create")
                else:
                    status, _, error_code = await _run_probe(
                        client.browsing_context.close(temporary_context, timeout=timeout)
                    )
                    record(operation, status, evidence="probe", error_code=error_code)
                    if status == "supported":
                        temporary_context = None
            elif method == "script.evaluate":
                if not active_context:
                    unknown(operation, "Нет контекста для безопасного выполнения JavaScript")
                else:
                    await probe(
                        operation,
                        client.script.evaluate(
                            "1 + 1", {"context": active_context}, timeout=timeout
                        ),
                    )
            elif method == "script.callFunction":
                if not active_context:
                    unknown(operation, "Нет контекста для безопасного вызова JavaScript")
                else:
                    await probe(
                        operation,
                        client.script.call_function(
                            "() => 1 + 1", {"context": active_context}, timeout=timeout
                        ),
                    )
            elif method == "script.addPreloadScript":
                value = await probe(
                    operation, client.script.add_preload_script("() => {}", timeout=timeout)
                )
                if isinstance(value, str) and value:
                    preload_script = value
                elif results[method].status == "supported":
                    record(operation, "failed", evidence="probe", detail="Ответ не содержит script")
            elif method == "script.removePreloadScript":
                if not preload_script:
                    unknown(operation, "Preload script не был зарегистрирован")
                else:
                    status, _, error_code = await _run_probe(
                        client.script.remove_preload_script(preload_script, timeout=timeout)
                    )
                    record(operation, status, evidence="probe", error_code=error_code)
                    if status == "supported":
                        preload_script = None
    finally:
        if subscribed:
            status, _, _ = await _run_probe(
                client.session.unsubscribe(["browsingContext.load"], timeout=timeout)
            )
            if status != "supported":
                warnings.append("Не удалось отписаться от browsingContext.load")
        if preload_script:
            status, _, _ = await _run_probe(
                client.script.remove_preload_script(preload_script, timeout=timeout)
            )
            if status != "supported":
                warnings.append("Не удалось удалить временный preload script")
        if temporary_context:
            status, _, _ = await _run_probe(
                client.browsing_context.close(temporary_context, timeout=timeout)
            )
            if status != "supported":
                warnings.append("Не удалось закрыть временную вкладку")

    operations = [results[operation.method] for operation in _OPERATIONS]
    safe_operations = [
        operation.model_copy(
            update={
                "error_code": _without_session_identifiers(
                    operation.error_code, session_identifiers
                ),
                "detail": _redact_session_identifiers(operation.detail, session_identifiers),
            }
        )
        for operation in operations
    ]
    return BiDiCapabilityReport(
        session_bound=client.session_bound,
        browser_name=_capability_string(declared, "browserName", session_identifiers),
        browser_version=_capability_string(declared, "browserVersion", session_identifiers),
        declared_capabilities=_safe_capabilities(declared, session_identifiers),
        operations=safe_operations,
        warnings=warnings,
    )


async def _run_probe(
    awaitable: Awaitable[object],
) -> tuple[OperationStatus, object | None, str | None]:
    try:
        return "supported", await awaitable, None
    except BiDiCommandError as exc:
        error_code = _safe_error_code(exc)
        status: OperationStatus = "unsupported" if error_code in _UNSUPPORTED_ERRORS else "failed"
        return status, None, error_code
    except (BiDiConnectionError, BiDiTimeoutError, BiDiProtocolError, BiDiSessionError):
        return "failed", None, None
    except Exception:
        return "failed", None, None


def _resolve_target(
    target: BiDiSession | BiDiClient,
) -> tuple[BiDiClient, dict[str, object], str | None]:
    if isinstance(target, BiDiSession):
        return target.client, target.declared_capabilities, target.active_context_id
    if isinstance(target, BiDiClient):
        return target, target.declared_capabilities, None
    raise TypeError("target должен быть BiDiSession или BiDiClient")


def _capability_value(capabilities: dict[str, object], key: str) -> object:
    value = capabilities.get(key)
    if value is not None:
        return value
    always_match = capabilities.get("alwaysMatch")
    if isinstance(always_match, Mapping):
        return always_match.get(key)
    return None


def _session_identifiers(client: BiDiClient) -> frozenset[str]:
    return frozenset(identifier.casefold() for identifier in client.redaction_identifiers())


def _redact_session_identifiers(value: str, identifiers: frozenset[str]) -> str:
    for identifier in identifiers:
        value = re.sub(re.escape(identifier), "[REDACTED]", value, flags=re.IGNORECASE)
    return value


def _without_session_identifiers(value: str | None, identifiers: frozenset[str]) -> str | None:
    if value is None:
        return None
    folded = value.casefold()
    return None if any(identifier in folded for identifier in identifiers) else value


def _capability_string(
    capabilities: dict[str, object], key: str, identifiers: frozenset[str]
) -> str | None:
    return _safe_capability_text(_capability_value(capabilities, key), identifiers)


def _safe_capability_text(value: object, identifiers: frozenset[str]) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    safe = safe_message(value)
    if _without_session_identifiers(safe, identifiers) is None:
        return None
    if not _CAPABILITY_VALUE_PATTERN.fullmatch(safe) or _UUID_PATTERN.fullmatch(safe):
        return None
    return safe


def _safe_capabilities(
    capabilities: dict[str, object], identifiers: frozenset[str]
) -> dict[str, object]:
    return {
        key: safe
        for key in _CAPABILITY_KEYS
        if isinstance(
            (safe := _safe_capability_text(_capability_value(capabilities, key), identifiers)), str
        )
    }


def _safe_error_code(error: BiDiCommandError) -> str | None:
    return _safe_error_code_value(error.error_code)


def _safe_error_code_value(value: object) -> str | None:
    safe = safe_message(value)
    if _ERROR_CODE_PATTERN.fullmatch(safe) and "[REDACTED]" not in safe:
        return safe
    return None


def _detail(status: OperationStatus, error_code: str | None) -> str:
    if status == "supported":
        return "Операция успешно выполнена"
    if status == "unsupported":
        return "Backend сообщил об неподдерживаемой операции"
    if status == "failed":
        return f"Операция не выполнена: {error_code or 'ошибка транспорта или протокола'}"
    return "Поддержка операции не подтверждена"


__all__ = [
    "BiDiCapabilityReport",
    "BiDiOperationReport",
    "get_bidi_capability_report",
]
