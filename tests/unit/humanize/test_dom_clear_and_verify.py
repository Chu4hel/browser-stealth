"""Тесты очистки React/SPA controlled inputs и верификации ввода."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from browser_stealth.exceptions import BrowserStealthError
from browser_stealth.humanize import async_safe_clear_text, safe_dom_clear_text
from browser_stealth.humanize.actions import async_type_text


@pytest.mark.asyncio
async def test_safe_dom_clear_text_uses_native_setter_and_events() -> None:
    """Очистка использует прототип value и input/change события."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(return_value=True)

    result = await safe_dom_clear_text(tab, "#cover-letter")

    assert result is True
    script = tab.evaluate.call_args.args[0]
    assert "Object.getPrototypeOf" in script
    assert "getOwnPropertyDescriptor" in script
    assert "desc.set.call" in script
    assert "beforeinput" in script
    assert "deleteContentBackward" in script
    assert "dispatchEvent" in script


@pytest.mark.asyncio
async def test_safe_dom_clear_text_edge_cases() -> None:
    """Алиас работает, пустой селектор, таймаут и исключение возвращают False."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(return_value=True)
    assert await async_safe_clear_text(tab, "#cover-letter") is True

    assert await safe_dom_clear_text(tab, "") is False

    slow_tab = AsyncMock()

    async def slow_evaluate(script: str) -> bool:
        await asyncio.sleep(1.0)
        return True

    slow_tab.evaluate = slow_evaluate
    assert await safe_dom_clear_text(slow_tab, "#cover-letter", timeout=0.01) is False

    broken_tab = AsyncMock()
    broken_tab.evaluate = AsyncMock(side_effect=RuntimeError("boom"))
    assert await safe_dom_clear_text(broken_tab, "#cover-letter") is False


@pytest.mark.asyncio
async def test_async_type_text_clear_before_calls_safe_dom_clear_text() -> None:
    """clear_before=True вызывает safe_dom_clear_text перед вводом текста."""
    tab = AsyncMock()
    tab._is_nodriver = True
    tab.select = AsyncMock()
    tab.send = AsyncMock()
    tab.evaluate = AsyncMock()

    element = AsyncMock()
    element._is_nodriver = True
    tab.select.return_value = element

    with patch(
        "browser_stealth.humanize.input.typing_actions.safe_dom_clear_text",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_clear:
        await async_type_text(
            tab,
            selector="#cover-letter",
            text="hi",
            error_rate=0.0,
            speed_wpm=500.0,
            react_fallback=False,
            clear_before=True,
            timeout=5.0,
        )

    mock_clear.assert_awaited_once_with(tab, "#cover-letter", timeout=5.0)


@pytest.mark.asyncio
async def test_async_type_text_verify_value_passes_when_verified() -> None:
    """verify_value=True завершается успешно, если значение закрепилось."""
    tab = AsyncMock()
    tab._is_nodriver = True
    tab.select = AsyncMock()
    tab.send = AsyncMock()

    element = AsyncMock()
    element._is_nodriver = True
    tab.select.return_value = element

    with patch(
        "browser_stealth.humanize.input.typing_actions._dom_verify_value",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_verify:
        await async_type_text(
            tab,
            selector="#cover-letter",
            text="ok",
            error_rate=0.0,
            speed_wpm=500.0,
            react_fallback=False,
            verify_value=True,
        )

    mock_verify.assert_awaited_once_with(tab, "#cover-letter", "ok")


@pytest.mark.asyncio
async def test_async_type_text_verify_value_fallbacks_to_dom_insert_then_passes() -> None:
    """При неудачной первой проверке и react_fallback=True используется safe_dom_insert_text."""
    tab = AsyncMock()
    tab._is_nodriver = True
    tab.select = AsyncMock()
    tab.send = AsyncMock()

    element = AsyncMock()
    element._is_nodriver = True
    tab.select.return_value = element

    with (
        patch(
            "browser_stealth.humanize.input.typing_actions._dom_verify_value",
            new_callable=AsyncMock,
            side_effect=[False, True],
        ) as mock_verify,
        patch(
            "browser_stealth.humanize.input.typing_actions.safe_dom_insert_text",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_insert,
    ):
        await async_type_text(
            tab,
            selector="#cover-letter",
            text="ok",
            error_rate=0.0,
            speed_wpm=500.0,
            react_fallback=True,
            verify_value=True,
            timeout=5.0,
        )

    mock_insert.assert_awaited_once_with(tab, "#cover-letter", "ok", timeout=5.0)
    assert mock_verify.await_count == 2


@pytest.mark.asyncio
async def test_async_type_text_verify_value_raises_when_still_unverified() -> None:
    """Если значение не закрепилось даже после fallback, выбрасывается BrowserStealthError."""
    tab = AsyncMock()
    tab._is_nodriver = True
    tab.select = AsyncMock()
    tab.send = AsyncMock()

    element = AsyncMock()
    element._is_nodriver = True
    tab.select.return_value = element

    with (
        patch(
            "browser_stealth.humanize.input.typing_actions._dom_verify_value",
            new_callable=AsyncMock,
            return_value=False,
        ),
        patch(
            "browser_stealth.humanize.input.typing_actions.safe_dom_insert_text",
            new_callable=AsyncMock,
            return_value=False,
        ),
        pytest.raises(BrowserStealthError) as exc_info,
    ):
        await async_type_text(
            tab,
            selector="#cover-letter",
            text="ok",
            error_rate=0.0,
            speed_wpm=500.0,
            react_fallback=True,
            verify_value=True,
        )

    assert exc_info.value.code == "input_verification_failed"
