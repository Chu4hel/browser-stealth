"""Безопасное представление узлов и снимков семантической инспекции."""

from __future__ import annotations

from typing import Any

from browser_stealth.redaction import (
    DEFAULT_REDACTION_POLICY,
    RedactionPolicy,
    _is_sensitive_key,
    redact,
    safe_url,
)

_FIELD_TAGS = frozenset({"input", "textarea", "select"})
_LABEL_INPUT_TYPES = frozenset({"button", "image", "reset", "submit"})
_STRUCTURAL_ATTRS = frozenset(
    {"autocomplete", "contenteditable", "id", "maxlength", "name", "type"}
)


def _policy_or_default(policy: RedactionPolicy | None) -> RedactionPolicy:
    return policy if policy is not None else DEFAULT_REDACTION_POLICY


def _scrub_string(value: object, policy: RedactionPolicy) -> str:
    scrubbed = redact(value, policy=policy)
    return scrubbed if isinstance(scrubbed, str) else policy.placeholder


def _is_contenteditable(attrs: dict[str, Any]) -> bool:
    if "contenteditable" not in attrs:
        return False
    value = str(attrs.get("contenteditable") or "").casefold()
    return value in {"", "plaintext-only", "true"}


def _is_field(node: dict[str, Any], attrs: dict[str, Any]) -> bool:
    return str(node.get("tag") or "").casefold() in _FIELD_TAGS or _is_contenteditable(attrs)


def _is_label_input(node: dict[str, Any], attrs: dict[str, Any]) -> bool:
    return (
        str(node.get("tag") or "").casefold() == "input"
        and str(attrs.get("type") or "").casefold() in _LABEL_INPUT_TYPES
    )


def _is_sensitive_field(
    node: dict[str, Any], attrs: dict[str, Any], policy: RedactionPolicy
) -> bool:
    tag = str(node.get("tag") or "").casefold()
    input_type = str(attrs.get("type") or "").casefold()
    autocomplete = str(attrs.get("autocomplete") or "").casefold()
    if tag == "textarea" or input_type == "password":
        return True
    if autocomplete == "one-time-code" or autocomplete.startswith("cc-"):
        return True
    signals = (
        tag,
        input_type,
        autocomplete,
        str(attrs.get("aria-label") or ""),
        str(attrs.get("id") or ""),
        str(attrs.get("name") or ""),
    )
    return any(_is_sensitive_key(signal, policy) for signal in signals)


def _redact_field_value(
    value: str,
    *,
    policy: RedactionPolicy,
    sensitive: bool,
) -> str:
    if policy.field_mode == "hidden":
        return policy.hidden_placeholder
    if policy.field_mode == "all":
        return value
    if sensitive:
        return policy.placeholder
    return _scrub_string(value, policy)


def redact_node(node: dict[str, Any], *, policy: RedactionPolicy | None = None) -> dict[str, Any]:
    """Возвращает копию узла с безопасными значениями полей и URL.

    Args:
        node: Нормализованное описание элемента.
        policy: Политика редактирования; по умолчанию безопасная.

    Returns:
        Новый словарь узла без изменения исходных данных.
    """
    active_policy = _policy_or_default(policy)
    if not active_policy.enabled:
        return node

    result = dict(node)
    raw_attrs = node.get("attrs")
    attrs = dict(raw_attrs) if isinstance(raw_attrs, dict) else {}
    if attrs:
        result["attrs"] = attrs
    else:
        result.pop("attrs", None)

    field = _is_field(node, attrs)
    label_input = _is_label_input(node, attrs)
    sensitive = _is_sensitive_field(node, attrs, active_policy)
    raw_text = str(node.get("text") or "")
    raw_value = str(attrs.get("value") or "")
    raw_name = str(node.get("name") or "")
    derived_name = field and bool(raw_name) and raw_name in {raw_text, raw_value}

    if "text" in result:
        if field and not label_input:
            result["text"] = _redact_field_value(
                raw_text, policy=active_policy, sensitive=sensitive
            )
        else:
            result["text"] = _scrub_string(raw_text, active_policy)

    if "name" in result:
        if derived_name and not label_input:
            result["name"] = _redact_field_value(
                raw_name, policy=active_policy, sensitive=sensitive
            )
        elif (
            str(node.get("tag") or "").casefold() == "iframe"
            and raw_name
            and raw_name == str(attrs.get("src") or "")
        ):
            result["name"] = safe_url(raw_name, policy=active_policy)
        else:
            result["name"] = _scrub_string(raw_name, active_policy)

    for key, value in list(attrs.items()):
        if key in {"href", "src"}:
            attrs[key] = safe_url(value, policy=active_policy)
        elif key == "value" and field and not label_input:
            attrs[key] = _redact_field_value(str(value), policy=active_policy, sensitive=sensitive)
        elif key not in _STRUCTURAL_ATTRS:
            attrs[key] = _scrub_string(value, active_policy)

    return result


def redact_snapshot(
    page: dict[str, Any], *, policy: RedactionPolicy | None = None
) -> dict[str, Any]:
    """Возвращает безопасную копию семантического снимка страницы.

    Args:
        page: Нормализованный снимок страницы.
        policy: Политика редактирования; по умолчанию безопасная.

    Returns:
        Новый словарь снимка с отредактированными URL, текстом и значениями полей.
    """
    active_policy = _policy_or_default(policy)
    if not active_policy.enabled:
        return page

    result = dict(page)
    result["url"] = safe_url(page.get("url", ""), policy=active_policy)
    result["title"] = _scrub_string(page.get("title", ""), active_policy)
    raw_nodes = page.get("nodes")
    if isinstance(raw_nodes, (list, tuple)):
        result["nodes"] = [
            redact_node(node, policy=active_policy) for node in raw_nodes if isinstance(node, dict)
        ]
    return result


__all__ = ["redact_node", "redact_snapshot"]
