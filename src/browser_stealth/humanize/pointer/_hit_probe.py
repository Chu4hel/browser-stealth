"""JavaScript hit-test: проверка, что в точке клика находится целевой элемент."""

from __future__ import annotations

import json
import time
from typing import Any

from ..._click_types import ClickResult, ClickStatus
from ...exceptions import BrowserStealthError
from .._actions_helpers import _is_nodriver
from .scripts import build_hit_test_script

_HIT_TEST_RESPONSES: dict[ClickStatus, frozenset[str]] = {
    "clicked": frozenset({"target", "descendant"}),
    "intercepted": frozenset({"overlay", "no_hit"}),
    "target_not_found": frozenset({"missing_target", "invalid_selector"}),
    "outside_viewport": frozenset({"outside_viewport"}),
}


def _parse_hit_test_response(raw: Any, *, x: int, y: int, selector: str) -> ClickResult:
    """Проверяет и нормализует ответ JavaScript hit-test."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise BrowserStealthError("Hit-test вернул некорректный JSON.") from None
    if not isinstance(raw, dict):
        raise BrowserStealthError("Hit-test вернул неожиданный формат ответа.")

    status = raw.get("status")
    reason = raw.get("reason")
    top_element = raw.get("top_element")
    if not isinstance(status, str) or status not in _HIT_TEST_RESPONSES:
        raise BrowserStealthError("Hit-test вернул неизвестный статус.")
    if not isinstance(reason, str) or reason not in _HIT_TEST_RESPONSES[status]:
        raise BrowserStealthError("Hit-test вернул неизвестную причину результата.")
    if top_element is not None and not isinstance(top_element, str):
        raise BrowserStealthError("Hit-test вернул некорректное описание верхнего элемента.")

    return ClickResult(
        status=status,
        x=x,
        y=y,
        selector=selector,
        reason=reason,
        top_element=top_element,
    )


async def _run_hit_test(
    page: Any,
    *,
    selector: str,
    x: int,
    y: int,
    candidate_count: int | None,
    started_at: float,
) -> ClickResult:
    """Выполняет JavaScript hit-test и формирует ClickResult."""
    script = build_hit_test_script(
        selector=selector,
        x=x,
        y=y,
    )
    if _is_nodriver(page):
        script = f"JSON.stringify({script})"
    raw = await page.evaluate(script)
    parsed = _parse_hit_test_response(
        raw,
        x=x,
        y=y,
        selector=selector,
    )
    return ClickResult(
        parsed.status,
        parsed.x,
        parsed.y,
        parsed.selector,
        reason=parsed.reason,
        top_element=parsed.top_element,
        candidate_count=candidate_count,
        elapsed_ms=(time.monotonic() - started_at) * 1000.0,
    )
