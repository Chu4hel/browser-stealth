"""Посимочный ввод и DOM/CDP-вставка текста для Playwright и nodriver."""

from __future__ import annotations

from ._dom_ops import (
    _dom_safe_clear,
    _dom_safe_heal,
    _dom_safe_paste,
    _dom_verify_value,
    async_safe_clear_text,
    async_safe_insert_text,
    safe_dom_clear_text,
    safe_dom_insert_text,
)
from ._dom_scripts import (
    JS_DOM_CLEAR_SCRIPT,
    JS_DOM_HEAL_ELEMENT_SCRIPT,
    JS_DOM_HEAL_SCRIPT,
    JS_DOM_PASTE_ELEMENT_SCRIPT,
    JS_DOM_PASTE_SCRIPT,
)
from ._nodriver_typing import (
    _async_find_input_element,
    _async_type_nodriver,
    _async_type_nodriver_focused,
    _cdp_native_paste,
)
from ._playwright_typing import _async_type_playwright, _async_type_playwright_handle

__all__ = [
    "JS_DOM_CLEAR_SCRIPT",
    "JS_DOM_HEAL_ELEMENT_SCRIPT",
    "JS_DOM_HEAL_SCRIPT",
    "JS_DOM_PASTE_ELEMENT_SCRIPT",
    "JS_DOM_PASTE_SCRIPT",
    "_async_find_input_element",
    "_async_type_nodriver",
    "_async_type_nodriver_focused",
    "_async_type_playwright",
    "_async_type_playwright_handle",
    "_cdp_native_paste",
    "_dom_safe_clear",
    "_dom_safe_heal",
    "_dom_safe_paste",
    "_dom_verify_value",
    "async_safe_clear_text",
    "async_safe_insert_text",
    "safe_dom_clear_text",
    "safe_dom_insert_text",
]
