"""Тесты opt-in hit-test перед физическим async-кликом."""

from __future__ import annotations

import json
import sys
from typing import Literal
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture

from browser_stealth import ClickInterceptedError, ClickResult, humanize
from browser_stealth._click_types import ClickResult as InternalClickResult
from browser_stealth._click_types import ClickStatus as InternalClickStatus
from browser_stealth.exceptions import BrowserStealthError
from browser_stealth.humanize import BehavioralProfile, async_click


def _playwright_page(raw: object = None) -> MagicMock:
    page = MagicMock()
    page.mouse = MagicMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()
    page.evaluate = AsyncMock(return_value=raw)
    return page


@pytest.fixture
def playwright_click(
    mocker: MockerFixture,
) -> tuple[MagicMock, AsyncMock, AsyncMock]:
    page = _playwright_page(
        {"status": "clicked", "reason": "target", "top_element": "button#target"}
    )
    mocker.patch("browser_stealth.humanize.pointer._backends._is_nodriver", return_value=False)
    mocker.patch("browser_stealth.humanize.pointer._backends._is_playwright", return_value=True)
    mocker.patch("browser_stealth.humanize.pointer._backends._ensure_playwright")
    move = mocker.patch(
        "browser_stealth.humanize.pointer.click.async_move_mouse", new_callable=AsyncMock
    )
    sleep = mocker.patch(
        "browser_stealth.humanize.pointer.click.asyncio.sleep", new_callable=AsyncMock
    )
    return page, move, sleep


@pytest.mark.asyncio
async def test_hit_test_disabled_preserves_default_contract(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
) -> None:
    page, _, _ = playwright_click

    result = await async_click(page, x=10, y=20)

    assert result is not None
    assert result.clicked is True
    assert (result.x, result.y) == (10, 20)
    page.evaluate.assert_not_awaited()
    page.mouse.down.assert_awaited_once_with(button="left")
    page.mouse.up.assert_awaited_once_with(button="left")


@pytest.mark.asyncio
@pytest.mark.parametrize("selector", [None, "", "   "])
async def test_hit_test_requires_selector_before_movement(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    selector: str | None,
) -> None:
    page, move, _ = playwright_click

    with pytest.raises(ValueError, match="selector"):
        await async_click(page, selector=selector, x=10, y=20, hit_test=True)

    move.assert_not_awaited()
    page.evaluate.assert_not_awaited()
    page.mouse.down.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["target", "descendant"])
@pytest.mark.parametrize("on_intercept", ["raise", "return"])
async def test_hit_test_allows_target_and_descendant(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    mocker: MockerFixture,
    reason: str,
    on_intercept: Literal["raise", "return"],
) -> None:
    page, _, _ = playwright_click
    page.evaluate.return_value = {
        "status": "clicked",
        "reason": reason,
        "top_element": "span#target-child",
    }
    resolver = mocker.patch(
        "browser_stealth.humanize.pointer.click._resolve_async_element_box_and_coordinates",
        new_callable=AsyncMock,
    )

    result = await async_click(
        page,
        selector="#target",
        x=42,
        y=43,
        hit_test=True,
        on_intercept=on_intercept,
    )

    assert result == ClickResult(
        status="clicked",
        x=42,
        y=43,
        selector="#target",
        reason=reason,
        top_element="span#target-child",
    )
    resolver.assert_not_awaited()
    script = page.evaluate.await_args.args[0]
    assert '"selector":"#target"' in script
    assert '"x":42' in script
    assert '"y":43' in script
    page.mouse.down.assert_awaited_once_with(button="left")
    page.mouse.up.assert_awaited_once_with(button="left")


@pytest.mark.asyncio
async def test_hit_test_uses_resolved_coordinates(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    mocker: MockerFixture,
) -> None:
    page, _, _ = playwright_click
    resolver = mocker.patch(
        "browser_stealth.humanize.pointer.click._resolve_async_element_box_and_coordinates",
        new_callable=AsyncMock,
        return_value=((91, 92), None),
    )

    result = await async_click(page, selector="#target", hit_test=True)

    resolver.assert_awaited_once_with(page, "#target")
    assert result is not None
    assert (result.x, result.y) == (91, 92)


@pytest.mark.asyncio
async def test_hit_test_runs_after_pause_and_before_mouse_down(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
) -> None:
    page, move, sleep = playwright_click
    timeline = MagicMock()
    timeline.attach_mock(move, "move")
    timeline.attach_mock(sleep, "sleep")
    timeline.attach_mock(page.evaluate, "evaluate")
    timeline.attach_mock(page.mouse.down, "down")

    await async_click(page, selector="#target", x=10, y=20, hit_test=True)

    names = [entry[0] for entry in timeline.mock_calls]
    assert names[0] == "evaluate"
    move_idx = names.index("move")
    sleep_idx = names.index("sleep")
    down_idx = names.index("down")
    assert move_idx < sleep_idx < down_idx
    assert any(sleep_idx < idx < down_idx for idx, name in enumerate(names) if name == "evaluate")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "status", "reason"),
    [
        (
            {"status": "intercepted", "reason": "overlay", "top_element": "div#modal"},
            "intercepted",
            "overlay",
        ),
        (
            {"status": "intercepted", "reason": "no_hit", "top_element": None},
            "intercepted",
            "no_hit",
        ),
        (
            {"status": "target_not_found", "reason": "missing_target", "top_element": None},
            "target_not_found",
            "missing_target",
        ),
        (
            {"status": "target_not_found", "reason": "invalid_selector", "top_element": None},
            "target_not_found",
            "invalid_selector",
        ),
        (
            {"status": "outside_viewport", "reason": "outside_viewport", "top_element": None},
            "outside_viewport",
            "outside_viewport",
        ),
    ],
)
async def test_hit_test_return_mode_blocks_semantic_failures(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    payload: dict[str, object],
    status: str,
    reason: str,
) -> None:
    page, move, sleep = playwright_click
    page.evaluate.return_value = payload

    result = await async_click(
        page,
        selector="#target",
        x=10,
        y=20,
        hit_test=True,
        on_intercept="return",
    )

    assert result is not None
    assert result.status == status
    assert result.reason == reason
    assert result.clicked is False
    move.assert_not_awaited()
    sleep.assert_not_awaited()
    page.mouse.down.assert_not_awaited()
    page.mouse.up.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("on_intercept", ["raise", "return"])
async def test_pre_move_hit_test_blocks_movement_and_click(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    on_intercept: Literal["raise", "return"],
) -> None:
    page, move, sleep = playwright_click
    page.evaluate.return_value = {
        "status": "intercepted",
        "reason": "overlay",
        "top_element": "button.complain",
    }

    if on_intercept == "raise":
        with pytest.raises(ClickInterceptedError) as exc_info:
            await async_click(
                page,
                selector="#target",
                x=10,
                y=20,
                hit_test=True,
                on_intercept="raise",
            )
        assert exc_info.value.result.status == "intercepted"
    else:
        result = await async_click(
            page,
            selector="#target",
            x=10,
            y=20,
            hit_test=True,
            on_intercept="return",
        )
        assert result.status == "intercepted"
        assert result.clicked is False

    move.assert_not_awaited()
    sleep.assert_not_awaited()
    page.mouse.down.assert_not_awaited()
    page.mouse.up.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("on_intercept", ["raise", "return"])
async def test_mid_flight_layout_shift_blocks_click_after_movement(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    on_intercept: Literal["raise", "return"],
) -> None:
    page, move, sleep = playwright_click
    page.evaluate.side_effect = [
        {"status": "clicked", "reason": "target", "top_element": "button#target"},
        1,
        {"status": "intercepted", "reason": "overlay", "top_element": "button.complain"},
    ]

    if on_intercept == "raise":
        with pytest.raises(ClickInterceptedError) as exc_info:
            await async_click(
                page,
                selector="#target",
                x=10,
                y=20,
                hit_test=True,
                on_intercept="raise",
            )
        assert exc_info.value.result.status == "intercepted"
    else:
        result = await async_click(
            page,
            selector="#target",
            x=10,
            y=20,
            hit_test=True,
            on_intercept="return",
        )
        assert result.status == "intercepted"
        assert result.clicked is False

    move.assert_awaited_once()
    sleep.assert_awaited_once()
    page.mouse.down.assert_not_awaited()
    page.mouse.up.assert_not_awaited()


@pytest.mark.asyncio
async def test_hit_test_raise_mode_exposes_result(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
) -> None:
    page, _, _ = playwright_click
    page.evaluate.return_value = {
        "status": "intercepted",
        "reason": "overlay",
        "top_element": "div#modal.overlay",
    }

    with pytest.raises(ClickInterceptedError) as exc_info:
        await async_click(page, selector="#target", x=10, y=20, hit_test=True)

    assert exc_info.value.result.status == "intercepted"
    assert exc_info.value.result.reason == "overlay"
    assert "#target" not in str(exc_info.value)
    page.mouse.down.assert_not_awaited()
    page.mouse.up.assert_not_awaited()


@pytest.mark.asyncio
async def test_hit_test_evaluate_error_is_not_silenced(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
) -> None:
    page, _, _ = playwright_click
    page.evaluate.side_effect = RuntimeError("evaluate failed")

    with pytest.raises(RuntimeError, match="evaluate failed"):
        await async_click(
            page,
            selector="#target",
            x=10,
            y=20,
            hit_test=True,
            on_intercept="return",
        )

    page.mouse.down.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        '{"status":',
        {"status": "unknown", "reason": "target", "top_element": None},
        {"status": "clicked", "reason": "overlay", "top_element": None},
        {"status": "clicked", "reason": "target", "top_element": 123},
    ],
)
async def test_hit_test_rejects_malformed_payload(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
    payload: object,
) -> None:
    page, _, _ = playwright_click
    page.evaluate.return_value = payload

    with pytest.raises(BrowserStealthError):
        await async_click(
            page,
            selector="#target",
            x=10,
            y=20,
            hit_test=True,
            on_intercept="return",
        )

    page.mouse.down.assert_not_awaited()


@pytest.mark.asyncio
async def test_hit_test_closed_connection_is_not_reported_as_success(
    playwright_click: tuple[MagicMock, AsyncMock, AsyncMock],
) -> None:
    page, _, _ = playwright_click

    class ConnectionClosedOK(Exception):
        pass

    page.evaluate.side_effect = ConnectionClosedOK("closed")

    with pytest.raises(BrowserStealthError, match="Не удалось подтвердить"):
        await async_click(page, selector="#target", x=10, y=20, hit_test=True)

    page.mouse.down.assert_not_awaited()


@pytest.fixture
def nodriver_click(mocker: MockerFixture) -> tuple[MagicMock, AsyncMock, AsyncMock, MagicMock]:
    mock_cdp = MagicMock()
    mock_input = MagicMock()
    mock_input.dispatch_mouse_event.side_effect = lambda **kwargs: ("dispatch_mouse_event", kwargs)
    mock_input.MouseButton.side_effect = lambda value: value
    mock_cdp.input_ = mock_input
    mocker.patch.dict(
        sys.modules,
        {
            "nodriver": MagicMock(),
            "nodriver.cdp": mock_cdp,
            "nodriver.cdp.input_": mock_input,
        },
    )
    mocker.patch("browser_stealth.humanize.pointer._backends._is_nodriver", return_value=True)
    mocker.patch("browser_stealth.humanize.pointer._backends._is_playwright", return_value=False)
    mocker.patch("browser_stealth.humanize.pointer._backends._ensure_nodriver")
    move = mocker.patch(
        "browser_stealth.humanize.pointer.click.async_move_mouse", new_callable=AsyncMock
    )
    sleep = mocker.patch(
        "browser_stealth.humanize.pointer.click.asyncio.sleep", new_callable=AsyncMock
    )
    tab = MagicMock()
    tab.send = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value=json.dumps(
            {"status": "clicked", "reason": "target", "top_element": "button#target"}
        )
    )
    return tab, move, sleep, mock_input


@pytest.mark.asyncio
async def test_nodriver_hit_test_sends_physical_click(
    nodriver_click: tuple[MagicMock, AsyncMock, AsyncMock, MagicMock],
) -> None:
    tab, _, _, _ = nodriver_click

    result = await async_click(tab, selector="#target", x=150, y=250, hit_test=True)

    assert result is not None
    assert result.clicked is True
    sent_types = [entry.args[0][1]["type_"] for entry in tab.send.await_args_list]
    assert sent_types == ["mousePressed", "mouseReleased"]
    for entry in tab.send.await_args_list:
        payload = entry.args[0][1]
        assert (payload["x"], payload["y"]) == (150, 250)
        assert payload["click_count"] == 1


@pytest.mark.asyncio
async def test_nodriver_hit_test_blocks_mouse_pressed(
    nodriver_click: tuple[MagicMock, AsyncMock, AsyncMock, MagicMock],
) -> None:
    tab, _, _, _ = nodriver_click
    tab.evaluate.return_value = {
        "status": "intercepted",
        "reason": "overlay",
        "top_element": "div#modal",
    }

    result = await async_click(
        tab,
        selector="#target",
        x=150,
        y=250,
        hit_test=True,
        on_intercept="return",
    )

    assert result is not None
    assert result.status == "intercepted"
    tab.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_behavioral_profile_forwards_hit_test_options(mocker: MockerFixture) -> None:
    profile = BehavioralProfile()
    page = MagicMock()
    expected = ClickResult(
        status="clicked",
        x=10,
        y=20,
        selector="#target",
        reason="target",
        top_element="button#target",
    )
    click = mocker.patch(
        "browser_stealth.humanize.behavior.async_click",
        new_callable=AsyncMock,
        return_value=expected,
    )

    result = await profile.async_click(
        page,
        selector="#target",
        x=10,
        y=20,
        hit_test=True,
        on_intercept="return",
    )

    assert result is expected
    click.assert_awaited_once_with(
        page=page,
        selector="#target",
        x=10,
        y=20,
        start=None,
        button="left",
        algorithm="windmouse",
        hold_time=profile.click_hold_time,
        gravity=profile.gravity,
        wind=profile.wind,
        max_step=profile.max_step,
        target_area=profile.target_area,
        hit_test=True,
        on_intercept="return",
    )


def test_hit_test_types_use_stable_public_exports() -> None:
    assert ClickResult is InternalClickResult is humanize.ClickResult
    assert humanize.ClickStatus is InternalClickStatus
