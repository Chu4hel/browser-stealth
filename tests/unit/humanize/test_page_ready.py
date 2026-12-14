"""Тесты универсального ожидания готовности SPA-страницы (wait_for_page_ready)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from browser_stealth import PageReadyResult, wait_for_page_ready
from browser_stealth.exceptions import BrowserSessionTimeoutError, BrowserStealthError


@pytest.mark.asyncio
async def test_wait_for_page_ready_succeeds_on_ready_spa() -> None:
    """Возвращает ready=True при готовом readyState, непустом body и найденном селекторе."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "readyState": "complete",
            "hasBody": True,
            "matchedSelector": "#app-root",
        }
    )

    with patch(
        "browser_stealth.humanize.page.ready.detect_cf_turnstile",
        new_callable=AsyncMock,
        return_value=None,
    ) as mock_cf:
        result = await wait_for_page_ready(
            tab,
            expected_selectors=(".missing", "#app-root"),
            check_anti_bot=True,
            timeout=2.0,
        )

    assert isinstance(result, PageReadyResult)
    assert bool(result) is True
    assert result.ready is True
    assert result.ready_state == "complete"
    assert result.has_body is True
    assert result.matched_selector == "#app-root"
    assert result.anti_bot_detected is False
    assert result.timed_out is False
    mock_cf.assert_awaited_once_with(tab)


@pytest.mark.asyncio
async def test_wait_for_page_ready_polls_until_selector_appears() -> None:
    """Поллит страницу, пока SPA не отрендерит ожидаемый селектор."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            {"readyState": "loading", "hasBody": False, "matchedSelector": None},
            {"readyState": "interactive", "hasBody": True, "matchedSelector": None},
            {"readyState": "complete", "hasBody": True, "matchedSelector": ".dashboard"},
        ]
    )

    result = await wait_for_page_ready(
        tab,
        expected_selectors=".dashboard",
        check_anti_bot=False,
        timeout=2.0,
        poll_interval=0.01,
    )

    assert result.ready is True
    assert result.matched_selector == ".dashboard"
    assert tab.evaluate.await_count == 3


@pytest.mark.asyncio
async def test_wait_for_page_ready_handles_anti_bot_challenge() -> None:
    """При активном Turnstile страница не считается готовой и может выбросить ошибку."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "readyState": "complete",
            "hasBody": True,
            "matchedSelector": "#app",
        }
    )

    with (
        patch(
            "browser_stealth.humanize.page.ready.detect_cf_turnstile",
            new_callable=AsyncMock,
            return_value={"found": True, "solved": False},
        ),
        pytest.raises(BrowserStealthError) as exc_info,
    ):
        await wait_for_page_ready(
            tab,
            expected_selectors="#app",
            check_anti_bot=True,
            raise_on_anti_bot=True,
        )

    assert exc_info.value.code == "anti_bot_detected"


@pytest.mark.asyncio
async def test_wait_for_page_ready_waits_for_turnstile_then_succeeds() -> None:
    """Если Turnstile сначала активен, а затем решён — ожидание успешно завершается."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "readyState": "complete",
            "hasBody": True,
            "matchedSelector": None,
        }
    )

    with patch(
        "browser_stealth.humanize.page.ready.detect_cf_turnstile",
        new_callable=AsyncMock,
        side_effect=[
            {"found": True, "solved": False},
            {"found": True, "solved": True},
        ],
    ):
        result = await wait_for_page_ready(
            tab,
            check_anti_bot=True,
            timeout=2.0,
            poll_interval=0.01,
            anti_bot_check_interval=0.0,
        )

    assert result.ready is True
    assert result.anti_bot_detected is False


@pytest.mark.asyncio
async def test_wait_for_page_ready_timeout_returns_result_or_raises() -> None:
    """При таймауте возвращает timed_out=True или выбрасывает BrowserSessionTimeoutError."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "readyState": "complete",
            "hasBody": True,
            "matchedSelector": None,
        }
    )

    res = await wait_for_page_ready(
        tab,
        expected_selectors="#never-appears",
        check_anti_bot=False,
        timeout=0.03,
        poll_interval=0.01,
    )
    assert res.ready is False
    assert bool(res) is False
    assert res.timed_out is True

    with pytest.raises(BrowserSessionTimeoutError):
        await wait_for_page_ready(
            tab,
            expected_selectors="#never-appears",
            check_anti_bot=False,
            timeout=0.02,
            poll_interval=0.01,
            raise_on_timeout=True,
        )


@pytest.mark.asyncio
async def test_wait_for_page_ready_recovers_from_transient_evaluate_errors() -> None:
    """Временная ошибка evaluate во время SPA-навигации не прерывает ожидание."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            RuntimeError("Execution context was destroyed"),
            {"readyState": "complete", "hasBody": True, "matchedSelector": "#content"},
        ]
    )

    res = await wait_for_page_ready(
        tab,
        expected_selectors=["#content"],
        check_anti_bot=False,
        timeout=2.0,
        poll_interval=0.01,
    )

    assert res.ready is True
    assert res.matched_selector == "#content"


@pytest.mark.asyncio
async def test_wait_for_page_ready_invalid_tab_returns_false() -> None:
    """При tab=None возвращается ready=False без исключения."""
    res = await wait_for_page_ready(None, check_anti_bot=False)
    assert res.ready is False
    assert res.timed_out is False


@pytest.mark.asyncio
async def test_wait_for_page_ready_detects_image_captcha_and_recovers() -> None:
    """check_anti_bot=True обнаруживает image-капчу и ждёт её исчезновения или падает при raise_on_anti_bot."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "readyState": "complete",
            "hasBody": True,
            "matchedSelector": "#app",
        }
    )

    with (
        patch(
            "browser_stealth.humanize.page.ready.detect_cf_turnstile",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "browser_stealth.humanize.page.ready.detect_image_captcha",
            new_callable=AsyncMock,
            return_value={"found": True, "captcha_key": "abc"},
        ),
        pytest.raises(BrowserStealthError) as exc_info,
    ):
        await wait_for_page_ready(
            tab,
            expected_selectors="#app",
            check_anti_bot=True,
            raise_on_anti_bot=True,
        )

    assert exc_info.value.code == "anti_bot_detected"

    with (
        patch(
            "browser_stealth.humanize.page.ready.detect_cf_turnstile",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "browser_stealth.humanize.page.ready.detect_image_captcha",
            new_callable=AsyncMock,
            side_effect=[
                {"found": True, "captcha_key": "abc"},
                {"found": False, "captcha_key": ""},
            ],
        ),
    ):
        res = await wait_for_page_ready(
            tab,
            expected_selectors="#app",
            check_anti_bot=True,
            timeout=2.0,
            poll_interval=0.01,
            anti_bot_check_interval=0.0,
        )

    assert res.ready is True
    assert res.anti_bot_detected is False


@pytest.mark.asyncio
async def test_wait_for_page_ready_waits_for_dom_quiet() -> None:
    """quiet_ms удерживает ожидание, пока DOM не перестанет меняться на заданный срок."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=[
            {"readyState": "complete", "hasBody": True, "matchedSelector": "#app", "quietMs": 0},
            {"readyState": "complete", "hasBody": True, "matchedSelector": "#app", "quietMs": 120},
            {"readyState": "complete", "hasBody": True, "matchedSelector": "#app", "quietMs": 620},
        ]
    )

    result = await wait_for_page_ready(
        tab,
        expected_selectors="#app",
        check_anti_bot=False,
        timeout=2.0,
        poll_interval=0.01,
        quiet_ms=500,
    )

    assert result.ready is True
    assert result.timed_out is False
    assert result.quiet_ms == 620.0
    assert tab.evaluate.await_count == 3


@pytest.mark.asyncio
async def test_wait_for_page_ready_quiet_timeout() -> None:
    """Если DOM не успокаивается за quiet_ms до таймаута, возвращается timed_out=True."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "readyState": "complete",
            "hasBody": True,
            "matchedSelector": "#app",
            "quietMs": 0,
        }
    )

    result = await wait_for_page_ready(
        tab,
        expected_selectors="#app",
        check_anti_bot=False,
        timeout=0.05,
        poll_interval=0.01,
        quiet_ms=500,
    )

    assert result.ready is False
    assert bool(result) is False
    assert result.timed_out is True
    assert result.quiet_ms == 0.0
