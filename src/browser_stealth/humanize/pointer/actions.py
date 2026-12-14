"""Фасад действий мыши: реэкспорт реализаций из подмодулей pointer.

Модуль больше не содержит логики: движение и прокрутка живут в move.py,
клик — в click.py, перетаскивание — в drag.py, hit-test — в _hit_probe.py.
Имена сохранены ради совместимости импортов `browser_stealth.humanize.pointer.actions`.
"""

from __future__ import annotations

from ..._click_types import ActionResult, ClickResult, ClickStatus, DragOffsetResult
from .._actions_helpers import (
    _build_selenium_key_map,
    _ensure_nodriver,
    _ensure_playwright,
    _ensure_selenium,
    _generate_scroll_points,
    _is_nodriver,
    _is_playwright,
    _safe_get_async_url,
    async_human_sleep,
    async_safe_clear_text,
    async_safe_insert_text,
    click,
    human_sleep,
    safe_dom_clear_text,
    safe_dom_insert_text,
)
from ..input.typing_actions import async_type_text, estimate_typing_duration, type_text
from ..touch.actions import (
    TouchGestureGenerator,
    TouchPoint,
    async_touch_swipe,
    async_touch_tap,
)
from .click import async_click
from .drag import human_drag_offset
from .move import async_move_mouse, async_scroll_to, move_mouse, scroll_to

__all__ = [
    "ActionResult",
    "ClickResult",
    "ClickStatus",
    "DragOffsetResult",
    "TouchGestureGenerator",
    "TouchPoint",
    "_build_selenium_key_map",
    "_ensure_nodriver",
    "_ensure_playwright",
    "_ensure_selenium",
    "_generate_scroll_points",
    "_is_nodriver",
    "_is_playwright",
    "_safe_get_async_url",
    "async_click",
    "async_human_sleep",
    "async_move_mouse",
    "async_safe_clear_text",
    "async_safe_insert_text",
    "async_scroll_to",
    "async_touch_swipe",
    "async_touch_tap",
    "async_type_text",
    "click",
    "estimate_typing_duration",
    "human_drag_offset",
    "human_sleep",
    "move_mouse",
    "safe_dom_clear_text",
    "safe_dom_insert_text",
    "scroll_to",
    "type_text",
]
