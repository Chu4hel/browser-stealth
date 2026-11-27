"""Unit-тесты бэкендов locators (resolve_backend, Playwright, nodriver, session snapshot)."""

from __future__ import annotations

import types
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.exceptions import UnsupportedCapabilityError
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators.backends.nodriver import NodriverLocatorBackend
from browser_stealth.locators.backends.playwright import PlaywrightLocatorBackend
from browser_stealth.locators.backends.protocol import FrameLocalPoint, TopLevelPoint
from browser_stealth.locators.backends.session import resolve_backend
from browser_stealth.locators.models import LocatorSpec


@pytest.mark.asyncio
async def test_resolve_backend_rejects_unsupported_session_provider() -> None:
    """resolve_backend отклоняет неподдерживаемые провайдеры и неизвестный контекст."""

    class _FakeSession:
        async def _action_target_snapshot(self) -> object:
            return types.SimpleNamespace(
                session_id="s1",
                provider="selenium",
                page=object(),
                target_key="t1",
                generation=1,
                registry=None,
            )

    with pytest.raises(UnsupportedCapabilityError):
        await resolve_backend(_FakeSession())

    with pytest.raises(UnsupportedCapabilityError):
        await resolve_backend(object())

    class _FakePwSession:
        async def _action_target_snapshot(self) -> object:
            return types.SimpleNamespace(
                session_id="s1",
                provider="playwright",
                page=MagicMock(),
                target_key="t1",
                generation=2,
                registry=None,
            )

    backend = await resolve_backend(_FakePwSession())
    assert isinstance(backend, PlaywrightLocatorBackend)
    assert backend.session_id == "s1"
    assert backend.session_generation == 2


@pytest.mark.asyncio
async def test_playwright_backend_unit_methods() -> None:
    """PlaywrightLocatorBackend корректно обрабатывает liveness, bbox, mouse и hit-test."""
    page = MagicMock()
    del page.page
    page.is_closed.return_value = False
    page.is_detached.return_value = False
    page.main_frame = page
    page.url = "https://example.com"
    page.mouse = MagicMock()
    page.mouse.move = AsyncMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()

    doc_handle = MagicMock()
    doc_handle.dispose = AsyncMock()
    page.evaluate_handle = AsyncMock(return_value=doc_handle)
    page.evaluate = AsyncMock(return_value={"status": "target", "top_element": "button#ok"})

    backend = PlaywrightLocatorBackend(page)
    assert await backend.is_target_alive() is True
    identity = await backend.get_document_identity(page, (), "main")
    assert identity.url == "https://example.com"

    handle = MagicMock()
    handle.bounding_box = AsyncMock(return_value={"x": 10, "y": 20, "width": 100, "height": 40})
    handle.scroll_into_view_if_needed = AsyncMock()
    handle.focus = AsyncMock()

    bbox = await backend.get_top_level_bbox(page, (), handle)
    assert (bbox.x, bbox.y, bbox.width, bbox.height) == (10.0, 20.0, 100.0, 40.0)
    await backend.scroll_into_view(page, handle, Deadline.from_timeout(2.0))
    await backend.focus_element(page, handle)
    await backend.move_mouse(TopLevelPoint(15.0, 25.0))
    await backend.mouse_down(TopLevelPoint(15.0, 25.0))
    await backend.mouse_up(TopLevelPoint(15.0, 25.0))

    ht = await backend.hit_test_top_level(page, (), handle, TopLevelPoint(15.0, 25.0))
    assert ht.status == "target"


@pytest.mark.asyncio
async def test_nodriver_backend_unit_methods() -> None:
    """NodriverLocatorBackend корректно обрабатывает probe, bbox, hit-test и cross-frame отказ."""
    tab = MagicMock()
    tab.closed = False
    tab.evaluate = AsyncMock(
        return_value='{"error": null, "count": 1, "candidates": [{"index": 0, "kind": "button", "attached": true, "visible": true, "enabled": true, "editable": false}]}'
    )

    backend = NodriverLocatorBackend(tab)
    assert await backend.is_target_alive() is True

    probe = await backend.probe(
        tab,
        "css",
        LocatorSpec(selector="#btn"),
        expected_state="visible",
        select_index=0,
        deadline=Deadline.from_timeout(2.0),
    )
    assert probe.count == 1
    assert probe.handle is not None

    with pytest.raises(UnsupportedCapabilityError):
        await backend.to_top_level_point(tab, ("child",), FrameLocalPoint(1.0, 2.0))
    with pytest.raises(UnsupportedCapabilityError):
        await backend.get_top_level_bbox(tab, ("child",), probe.handle)
    with pytest.raises(UnsupportedCapabilityError):
        await backend.hit_test_top_level(tab, ("child",), probe.handle, TopLevelPoint(1.0, 2.0))
    with pytest.raises(UnsupportedCapabilityError):
        await backend.resolve_native_locator(
            object(),
            expected_state="visible",
            strict=True,
            candidate_index=None,
            deadline=Deadline.from_timeout(1.0),
        )
