"""JS-шаблоны для безопасной вставки, очистки и восстановления controlled inputs."""

from __future__ import annotations

_JS_PROTO_DESC = (
    "var tag = (el.tagName || '').toUpperCase();"
    "var isInput = tag === 'INPUT';"
    "var isTextArea = tag === 'TEXTAREA';"
    "var isContentEditable = el.isContentEditable === true || "
    "  el.getAttribute('contenteditable') === '' || "
    "  el.getAttribute('contenteditable') === 'true';"
    "var desc = null;"
    "if (isInput || isTextArea) {"
    "  var proto = Object.getPrototypeOf(el);"
    "  var fieldProto = isInput ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;"
    "  desc = Object.getOwnPropertyDescriptor(proto, 'value') || "
    "         Object.getOwnPropertyDescriptor(fieldProto, 'value');"
    "}"
)


def _build_set_value_body(
    value_expr: str,
    input_type: str,
    data_expr: str,
) -> str:
    """Формирует JS-тело установки значения поля с событиями beforeinput/input/change.

    Args:
        value_expr: JS-выражение нового значения поля.
        input_type: Значение ``inputType`` для ``InputEvent``.
        data_expr: JS-выражение поля ``data`` для ``InputEvent``.

    Returns:
        Фрагмент JS-кода для выполнения над элементом ``el``.
    """
    return (
        f"  {_JS_PROTO_DESC}"
        "  try {"
        f"    el.dispatchEvent(new InputEvent('beforeinput', {{ bubbles: true, cancelable: true, "
        f"inputType: '{input_type}', data: {data_expr} }}));"
        "  } catch (e) {}"
        "  if (desc && desc.set) {"
        f"    desc.set.call(el, {value_expr});"
        "  } else if (isContentEditable) {"
        f"    el.textContent = {value_expr};"
        "  } else if ('value' in el) {"
        f"    el.value = {value_expr};"
        "  } else {"
        f"    el.textContent = {value_expr};"
        "  }"
        "  try {"
        f"    el.dispatchEvent(new InputEvent('input', {{ bubbles: true, "
        f"inputType: '{input_type}', data: {data_expr} }}));"
        "  } catch (e) {"
        "    el.dispatchEvent(new Event('input', { bubbles: true }));"
        "  }"
        "  el.dispatchEvent(new Event('change', { bubbles: true }));"
    )


JS_DOM_PASTE_SCRIPT = (
    "(function(sel, val) {"
    "  var el = document.querySelector(sel);"
    "  if (!el) return false;"
    f"{_build_set_value_body('val', 'insertFromPaste', 'val')}"
    "  return true;"
    "})"
)

JS_DOM_HEAL_SCRIPT = (
    "(function(sel, expected) {"
    "  var el = document.querySelector(sel);"
    "  if (!el) return;"
    "  var current = el.value !== undefined ? el.value : el.textContent;"
    "  if (current !== expected) {"
    f"{_build_set_value_body('expected', 'insertReplacementText', 'expected')}"
    "  }"
    "})"
)

JS_DOM_CLEAR_SCRIPT = (
    "(function(sel) {"
    "  var el = document.querySelector(sel);"
    "  if (!el) return false;"
    + _build_set_value_body("''", "deleteContentBackward", "null")
    + "  return true;"
    "})"
)

JS_DOM_PASTE_ELEMENT_SCRIPT = (
    "(el, val) => {"
    "  if (!el) return false;"
    f"{_build_set_value_body('val', 'insertFromPaste', 'val')}"
    "  return true;"
    "}"
)

JS_DOM_HEAL_ELEMENT_SCRIPT = (
    "(el, expected) => {"
    "  if (!el) return;"
    "  var current = el.value !== undefined ? el.value : el.textContent;"
    "  if (current !== expected) {"
    f"{_build_set_value_body('expected', 'insertReplacementText', 'expected')}"
    "  }"
    "}"
)

__all__ = [
    "JS_DOM_CLEAR_SCRIPT",
    "JS_DOM_HEAL_ELEMENT_SCRIPT",
    "JS_DOM_HEAL_SCRIPT",
    "JS_DOM_PASTE_ELEMENT_SCRIPT",
    "JS_DOM_PASTE_SCRIPT",
]
