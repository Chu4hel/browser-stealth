"""Тесты декларативного механизма закрытия фоновых оверлеев (dismiss_overlays)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from browser_stealth import (
    OverlayDismissResult,
    OverlayPolicy,
    async_dismiss_overlays,
    dismiss_overlays,
)


@pytest.mark.asyncio
async def test_dismiss_overlays_clicks_close_button_and_stops() -> None:
    """Закрывает промо-баннер нативным кликом по кнопке закрытия."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            {
                "action": "click",
                "method": "close_button",
                "x": 320.0,
                "y": 48.0,
                "skippedProtected": 0,
                "hasOverlay": True,
                "overlayCount": 1,
            },
            {
                "action": "none",
                "skippedProtected": 0,
                "hasOverlay": False,
                "overlayCount": 0,
            },
        ]
    )

    with patch(
        "browser_stealth.humanize.page.overlays.async_click",
        new_callable=AsyncMock,
    ) as mock_click:
        res = await dismiss_overlays(tab, policy=OverlayPolicy(settle_delay=0.0))

    assert isinstance(res, OverlayDismissResult)
    assert bool(res) is True
    assert res.dismissed is True
    assert res.closed_count == 1
    assert res.methods == ("close_button",)
    assert res.skipped_protected == 0
    mock_click.assert_awaited_once_with(tab, x=320, y=48, timeout=5.0)


@pytest.mark.asyncio
async def test_dismiss_overlays_falls_back_to_dom_click_when_native_fails() -> None:
    """При ошибке нативного клика используется DOM-клик по маркеру."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            {
                "action": "click",
                "method": "close_text",
                "x": 150.0,
                "y": 90.0,
                "skippedProtected": 1,
                "hasOverlay": True,
                "overlayCount": 1,
            },
            True,
            {
                "action": "none",
                "skippedProtected": 0,
                "hasOverlay": False,
                "overlayCount": 0,
            },
        ]
    )

    with patch(
        "browser_stealth.humanize.page.overlays.async_click",
        new_callable=AsyncMock,
        side_effect=RuntimeError("click intercepted"),
    ):
        res = await async_dismiss_overlays(
            tab,
            protected_selectors="#apply-form",
            policy=OverlayPolicy(settle_delay=0.0),
        )

    assert res.dismissed is True
    assert res.methods == ("close_text",)
    assert res.skipped_protected == 1
    assert tab.evaluate.await_count == 3


@pytest.mark.asyncio
async def test_dismiss_overlays_uses_escape_when_no_button_or_backdrop() -> None:
    """Отправляет Escape и подтверждает уменьшение числа видимых оверлеев."""
    tab = AsyncMock()
    tab.keyboard = AsyncMock()
    tab.keyboard.press = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            {
                "action": "escape",
                "skippedProtected": 0,
                "hasOverlay": True,
                "overlayCount": 1,
            },
            0,
            {
                "action": "none",
                "skippedProtected": 0,
                "hasOverlay": False,
                "overlayCount": 0,
            },
        ]
    )

    with patch(
        "browser_stealth.humanize.page.overlays._is_playwright",
        return_value=True,
    ):
        res = await dismiss_overlays(tab, policy=OverlayPolicy(settle_delay=0.0))

    assert res.dismissed is True
    assert res.methods == ("escape",)
    tab.keyboard.press.assert_awaited_once_with("Escape")


@pytest.mark.asyncio
async def test_dismiss_overlays_clicks_backdrop_safely() -> None:
    """Клик по безопасному краю backdrop закрывает оверлей при allow_backdrop_click=True."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            {
                "action": "backdrop",
                "method": "backdrop",
                "x": 12.0,
                "y": 12.0,
                "skippedProtected": 0,
                "hasOverlay": True,
                "overlayCount": 1,
            },
            {
                "action": "none",
                "skippedProtected": 0,
                "hasOverlay": False,
                "overlayCount": 0,
            },
        ]
    )

    with patch(
        "browser_stealth.humanize.page.overlays.async_click",
        new_callable=AsyncMock,
    ) as mock_click:
        res = await dismiss_overlays(tab, policy=OverlayPolicy(settle_delay=0.0))

    assert res.dismissed is True
    assert res.methods == ("backdrop",)
    mock_click.assert_awaited_once_with(tab, x=12, y=12, timeout=5.0)


@pytest.mark.asyncio
async def test_dismiss_overlays_respects_protected_forms_and_invalid_tab() -> None:
    """Не закрывает защищённые диалоги и корректно обрабатывает tab=None."""
    empty_res = await dismiss_overlays(None)
    assert empty_res.dismissed is False
    assert bool(empty_res) is False

    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "action": "none",
            "skippedProtected": 2,
            "hasOverlay": False,
            "overlayCount": 0,
        }
    )
    res = await dismiss_overlays(tab, protected_selectors=("#apply-form", ".target-modal"))
    assert res.dismissed is False
    assert res.closed_count == 0
    assert res.skipped_protected == 2
