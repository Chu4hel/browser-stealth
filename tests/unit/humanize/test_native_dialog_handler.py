"""Юнит-тесты автообработчика нативных JS-диалогов для nodriver и Playwright."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture

from browser_stealth import enable_auto_dialog_handler
from browser_stealth.launchers._nodriver_tabs import safe_get_or_open_tab
from browser_stealth.session._providers.playwright import PlaywrightAdapter
from browser_stealth.session.models import BrowserSessionConfig


def _make_fake_nodriver_cdp() -> tuple[MagicMock, MagicMock, type]:
    """Создаёт минимальную имитацию nodriver.cdp.page для тестов без реального браузера."""

    class FakeDialogType:
        BEFOREUNLOAD = "beforeunload"
        ALERT = "alert"
        CONFIRM = "confirm"
        PROMPT = "prompt"

    class FakeJavascriptDialogOpening:
        def __init__(self, *, type_: object, message: str = "") -> None:
            self.type_ = type_
            self.message = message

    mock_page = MagicMock()
    mock_page.JavascriptDialogOpening = FakeJavascriptDialogOpening
    mock_page.DialogType = FakeDialogType
    mock_page.handle_java_script_dialog = MagicMock(
        side_effect=lambda **kwargs: ("handle_java_script_dialog", kwargs)
    )
    mock_cdp = MagicMock()
    mock_cdp.page = mock_page
    return mock_cdp, mock_page, FakeJavascriptDialogOpening


def _make_nodriver_tab() -> tuple[MagicMock, dict[type, list[object]]]:
    """Создаёт мок вкладки nodriver с регистрацией обработчиков."""
    handlers: dict[type, list[object]] = {}
    tab = MagicMock()
    tab._is_nodriver = True
    tab.send = AsyncMock()

    def _add_handler(event_type: type, callback: object) -> None:
        handlers.setdefault(event_type, []).append(callback)

    tab.add_handler = MagicMock(side_effect=_add_handler)
    return tab, handlers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dialog_type", "expected_kwargs"),
    [
        ("beforeunload", {"accept": True}),
        ("alert", {"accept": True}),
        ("confirm", {"accept": True}),
        ("prompt", {"accept": True, "prompt_text": ""}),
    ],
)
async def test_nodriver_auto_dialog_handler_handles_all_types(
    mocker: MockerFixture,
    dialog_type: str,
    expected_kwargs: dict[str, object],
) -> None:
    mock_cdp, mock_page, event_cls = _make_fake_nodriver_cdp()
    mocker.patch.dict(
        sys.modules,
        {"nodriver": MagicMock(), "nodriver.cdp": mock_cdp, "nodriver.cdp.page": mock_page},
    )
    tab, handlers = _make_nodriver_tab()

    installed = enable_auto_dialog_handler(tab)

    assert installed is True
    assert event_cls in handlers
    assert len(handlers[event_cls]) == 1

    callback = handlers[event_cls][0]
    enum_like = SimpleNamespace(value=dialog_type)
    await callback(event_cls(type_=enum_like))  # type: ignore[operator]

    mock_page.handle_java_script_dialog.assert_called_once_with(**expected_kwargs)
    tab.send.assert_awaited_once_with(("handle_java_script_dialog", expected_kwargs))


@pytest.mark.asyncio
async def test_nodriver_auto_dialog_handler_is_idempotent(mocker: MockerFixture) -> None:
    mock_cdp, mock_page, event_cls = _make_fake_nodriver_cdp()
    mocker.patch.dict(
        sys.modules,
        {"nodriver": MagicMock(), "nodriver.cdp": mock_cdp, "nodriver.cdp.page": mock_page},
    )
    tab, handlers = _make_nodriver_tab()

    first = enable_auto_dialog_handler(tab)
    second = enable_auto_dialog_handler(tab)

    assert first is True
    assert second is False
    assert tab.add_handler.call_count == 1
    assert len(handlers[event_cls]) == 1

    await handlers[event_cls][0](event_cls(type_="beforeunload"))  # type: ignore[operator]
    assert tab.send.await_count == 1


@pytest.mark.asyncio
async def test_nodriver_auto_dialog_handler_survives_closed_tab_error(
    mocker: MockerFixture,
) -> None:
    mock_cdp, mock_page, event_cls = _make_fake_nodriver_cdp()
    mocker.patch.dict(
        sys.modules,
        {"nodriver": MagicMock(), "nodriver.cdp": mock_cdp, "nodriver.cdp.page": mock_page},
    )
    tab, handlers = _make_nodriver_tab()
    tab.send.side_effect = RuntimeError("Target closed")

    assert enable_auto_dialog_handler(tab) is True
    await handlers[event_cls][0](event_cls(type_="beforeunload"))  # type: ignore[operator]
    tab.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_nodriver_auto_dialog_handler_respects_disabled_type(
    mocker: MockerFixture,
) -> None:
    mock_cdp, mock_page, event_cls = _make_fake_nodriver_cdp()
    mocker.patch.dict(
        sys.modules,
        {"nodriver": MagicMock(), "nodriver.cdp": mock_cdp, "nodriver.cdp.page": mock_page},
    )
    tab, handlers = _make_nodriver_tab()

    assert enable_auto_dialog_handler(tab, handle_beforeunload=False) is True
    await handlers[event_cls][0](event_cls(type_="beforeunload"))  # type: ignore[operator]
    tab.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_playwright_auto_dialog_handler_accepts_and_is_idempotent() -> None:
    listeners: dict[str, list[object]] = {}
    page = MagicMock()
    page.on = MagicMock(side_effect=lambda event, cb: listeners.setdefault(event, []).append(cb))

    first = enable_auto_dialog_handler(page)
    second = enable_auto_dialog_handler(page)

    assert first is True
    assert second is False
    assert page.on.call_count == 1
    assert len(listeners["dialog"]) == 1

    dialog = MagicMock()
    dialog.type = "beforeunload"
    dialog.accept = AsyncMock()
    dialog.dismiss = AsyncMock()

    await listeners["dialog"][0](dialog)  # type: ignore[operator]
    dialog.accept.assert_awaited_once_with()
    dialog.dismiss.assert_not_awaited()


@pytest.mark.asyncio
async def test_playwright_auto_dialog_handler_dismiss_mode_and_errors() -> None:
    listeners: dict[str, list[object]] = {}
    page = MagicMock()
    page.on = MagicMock(side_effect=lambda event, cb: listeners.setdefault(event, []).append(cb))

    assert enable_auto_dialog_handler(page, accept=False) is True

    dialog = MagicMock()
    dialog.type = "confirm"
    dialog.accept = AsyncMock()
    dialog.dismiss = AsyncMock(side_effect=RuntimeError("Page closed"))

    await listeners["dialog"][0](dialog)  # type: ignore[operator]
    dialog.dismiss.assert_awaited_once_with()
    dialog.accept.assert_not_awaited()


@pytest.mark.asyncio
async def test_safe_get_or_open_tab_respects_auto_accept_dialogs(mocker: MockerFixture) -> None:
    attach = mocker.patch(
        "browser_stealth.launchers._nodriver_tabs.async_enable_auto_dialog_handler",
        new_callable=AsyncMock,
        return_value=True,
    )
    tab = MagicMock()
    browser = MagicMock()
    browser.targets = [MagicMock(target=MagicMock(type_="page"))]
    browser.get = AsyncMock(return_value=tab)

    await safe_get_or_open_tab(browser, "https://example.com", auto_accept_dialogs=True)
    attach.assert_awaited_once_with(tab, browser=browser)

    attach.reset_mock()
    await safe_get_or_open_tab(browser, "https://example.com", auto_accept_dialogs=False)
    attach.assert_not_awaited()


def test_playwright_adapter_and_session_config_default_auto_accept_dialogs() -> None:
    cfg = BrowserSessionConfig(provider="playwright")
    assert cfg.auto_accept_dialogs is True
    cfg_disabled = BrowserSessionConfig(provider="playwright", auto_accept_dialogs=False)
    assert cfg_disabled.auto_accept_dialogs is False
    assert PlaywrightAdapter().capabilities().native is True
