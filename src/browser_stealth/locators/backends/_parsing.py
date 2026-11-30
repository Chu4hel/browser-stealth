"""Общие функции разбора probe-ответов и типов кандидатов для бэкендов локаторов."""

from __future__ import annotations

from typing import Any, cast

from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
    LocatorError,
)
from browser_stealth.locators.backends.protocol import ProbeMatch, ProbeResult
from browser_stealth.locators.models import CandidateKind

_ALLOWED_CANDIDATE_KINDS = frozenset(
    {
        "button",
        "link",
        "input",
        "select",
        "textarea",
        "checkbox",
        "radio",
        "switch",
        "tab",
        "menuitem",
        "option",
        "combobox",
        "interactive",
        "element",
    }
)


def to_candidate_kind(raw: object) -> CandidateKind:
    """Нормализует строковый тип кандидата из JS-probe в ``CandidateKind``.

    Args:
        raw: Значение поля ``kind`` из ответа браузера.

    Returns:
        Валидный ``CandidateKind`` (по умолчанию ``"element"``).
    """
    if isinstance(raw, str) and raw in _ALLOWED_CANDIDATE_KINDS:
        return cast(CandidateKind, raw)
    return "element"


def parse_probe_payload(payload: dict[str, Any], *, handle: Any | None = None) -> ProbeResult:
    """Разбирает словарь результата JS-probe и преобразует ошибки в исключения локаторов.

    Args:
        payload: Словарь ``{error, count, candidates}`` от JS-скрипта.
        handle: Опциональный нативный handle выбранного элемента.

    Returns:
        Структурированный ``ProbeResult``.

    Raises:
        LocatorError: При некорректном селекторе.
        ElementNotFoundError: Если корневой элемент ``scope`` не найден.
        AmbiguousElementError: Если ``scope`` соответствует нескольким элементам.
    """
    error = payload.get("error")
    if error == "invalid_selector":
        raise LocatorError("Некорректный селектор", operation="resolve")
    if error == "scope_not_found":
        raise ElementNotFoundError("Корневой элемент scope не найден", operation="resolve")
    if error == "scope_ambiguous":
        raise AmbiguousElementError(
            candidate_count=int(payload.get("count", 0)),
            safe_message="Scope соответствует нескольким элементам",
            operation="resolve",
        )
    raw_candidates = payload.get("candidates") or []
    candidates = tuple(
        ProbeMatch(
            index=int(item["index"]),
            kind=to_candidate_kind(item.get("kind")),
            attached=bool(item.get("attached", True)),
            visible=bool(item.get("visible", False)),
            enabled=bool(item.get("enabled", False)),
            editable=bool(item.get("editable", False)),
        )
        for item in raw_candidates
    )
    return ProbeResult(
        count=int(payload.get("count", len(candidates))),
        candidates=candidates,
        handle=handle,
    )


__all__ = ["parse_probe_payload", "to_candidate_kind"]
