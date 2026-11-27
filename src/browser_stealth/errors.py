"""Безопасные структурированные диагностические контракты."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, JsonValue

JSONScalar: TypeAlias = str | int | float | bool | None
if TYPE_CHECKING:
    JSONValue: TypeAlias = JSONScalar | list["JSONValue"] | dict[str, "JSONValue"]
else:
    JSONValue = JsonValue

ErrorKind: TypeAlias = Literal[
    "configuration",
    "capability",
    "unsupported_capability",
    "navigation",
    "locator",
    "timeout",
    "browser_disconnected",
    "disconnected",
    "proxy",
    "profile",
    "antidetect",
    "storage",
    "queue",
    "cancelled",
    "connection",
    "protocol",
    "cleanup",
    "dependency",
    "closed",
    "stale",
    "obscured",
    "unknown",
]

CapabilityOperation: TypeAlias = Literal[
    "launch",
    "attach",
    "new_page",
    "pages",
    "native",
    "native_context",
    "refresh",
    "navigation",
    "profile_data",
    "antidetect",
    "rollback",
    "detach",
    "resolve",
    "action",
    "vision",
]


class _DiagnosticModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SafeCause(_DiagnosticModel):
    """Безопасное представление причины ошибки без сырых backend-данных."""

    schema_version: Literal[1] = 1
    code: str
    kind: ErrorKind
    retryable: bool
    message: str
    operation: CapabilityOperation | None = None
    error_type: str | None = None


class CapabilityReport(_DiagnosticModel):
    """Отчёт о поддержке операции конкретным провайдером."""

    schema_version: Literal[1] = 1
    provider: str
    operation: CapabilityOperation
    supported: bool
    required: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    operations: dict[str, Literal["supported", "unsupported", "unknown"]] | None = None
    details: dict[str, JSONValue] | None = None


class CleanupIssue(_DiagnosticModel):
    """Безопасная диагностика одной неуспешной очистки."""

    label: str
    code: str = "cleanup_failed"
    message: str
    error_type: str | None = None
    retryable: bool = False


__all__ = [
    "CapabilityOperation",
    "CapabilityReport",
    "CleanupIssue",
    "ErrorKind",
    "JSONScalar",
    "JSONValue",
    "SafeCause",
]
