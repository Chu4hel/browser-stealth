"""Тесты перетаскивания ползунка на смещение без target-элемента."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from browser_stealth.humanize.pointer.actions import human_drag_offset

_PATCH_TARGET = "browser_stealth.humanize.pointer.drag"
_BACKENDS = "browser_stealth.humanize.pointer._backends"


def _silence_sleep() -> MagicMock:
    """Подменяет asyncio в модуле, чтобы тест не ждал реальных пауз."""
    fake_asyncio = MagicMock()
    fake_asyncio.sleep = AsyncMock()
    return fake_asyncio


@pytest.mark.asyncio
async def test_human_drag_offset_playwright_moves_and_releases() -> None:
    """Playwright: движение к точке, зажатие, смещение, отпускание в конечной точке."""
    page = MagicMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()
    move = AsyncMock()
    with (
        patch(f"{_PATCH_TARGET}.async_move_mouse", new=move),
        patch(f"{_PATCH_TARGET}.asyncio", new=_silence_sleep()),
        patch(f"{_PATCH_TARGET}.random.uniform", return_value=0.12),
    ):
        result = await human_drag_offset(page, 120, 40, 37, -3, settle_ms=80)

    assert move.await_args_list == [
        call(page, x=120, y=40, algorithm="windmouse"),
        call(page, x=157, y=37, start=(120, 40), algorithm="windmouse"),
    ]
    page.mouse.down.assert_awaited_once_with(button="left")
    page.mouse.up.assert_awaited_once_with(button="left")
    assert result.status == "dragged"
    assert (result.x, result.y, result.dx, result.dy) == (120, 40, 37, -3)
    assert (result.end_x, result.end_y) == (157, 37)
    assert result.hold_ms == pytest.approx(120.0)
    assert result.settle_ms == 80
    assert result.moved is True


@pytest.mark.asyncio
async def test_human_drag_offset_nodriver_sends_press_and_release() -> None:
    """nodriver: нажатие и отпускание отправляются CDP-событиями мыши."""
    page = MagicMock()
    page.send = AsyncMock()
    with (
        patch(f"{_BACKENDS}._is_nodriver", return_value=True),
        patch(f"{_BACKENDS}._is_playwright", return_value=False),
        patch(f"{_BACKENDS}._ensure_nodriver"),
        patch(f"{_PATCH_TARGET}.async_move_mouse", new=AsyncMock()),
        patch(f"{_PATCH_TARGET}.asyncio", new=_silence_sleep()),
        patch(f"{_PATCH_TARGET}.random.uniform", return_value=0.1),
    ):
        result = await human_drag_offset(page, 10, 20, 5, 0, settle_ms=0)

    assert page.send.await_count == 2
    pressed = next(iter(page.send.await_args_list[0].args[0]))["params"]
    released = next(iter(page.send.await_args_list[1].args[0]))["params"]
    assert pressed["type"] == "mousePressed"
    assert released["type"] == "mouseReleased"
    assert (released["x"], released["y"]) == (15, 20)
    assert result.end_x == 15
    assert result.end_y == 20


@pytest.mark.asyncio
async def test_human_drag_offset_without_offset_presses_in_place() -> None:
    """Нулевое смещение не двигает курсор второй раз, но нажатие и отпускание есть."""
    page = MagicMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()
    move = AsyncMock()
    with (
        patch(f"{_PATCH_TARGET}.async_move_mouse", new=move),
        patch(f"{_PATCH_TARGET}.asyncio", new=_silence_sleep()),
        patch(f"{_PATCH_TARGET}.random.uniform", return_value=0.0),
    ):
        result = await human_drag_offset(page, 5, 6, 0, 0, settle_ms=0)

    assert move.await_args_list == [call(page, x=5, y=6, algorithm="windmouse")]
    assert result.moved is False
    assert (result.end_x, result.end_y) == (5, 6)


@pytest.mark.asyncio
async def test_human_drag_offset_rejects_bad_arguments() -> None:
    """Отрицательный settle_ms и чужой объект страницы отклоняются с ValueError."""
    page = MagicMock()
    with pytest.raises(ValueError, match="settle_ms"):
        await human_drag_offset(page, 1, 1, 10, settle_ms=-1)

    foreign = MagicMock()
    with (
        patch(f"{_BACKENDS}._is_nodriver", return_value=False),
        patch(f"{_BACKENDS}._is_playwright", return_value=False),
        pytest.raises(ValueError, match="Playwright"),
    ):
        await human_drag_offset(foreign, 1, 1, 10)
