"""Безопасные структурированные диагностические контракты."""

from __future__ import annotations

from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict

JSONValue: TypeAlias = None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]

ErrorKind: TypeAlias = Literal[
    "configuration",
    "unsupported_capability",
    "timeout",
    "disconnected",
    "connection",
    "protocol",
    "navigation",
    "profile",
    "antidetect",
    "cleanup",
    "dependency",
    "closed",
    "locator",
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
    "JSONValue",
    "SafeCause",
]
