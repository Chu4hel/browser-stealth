"""Регрессионные тесты на замечания CodeRabbit раунда 4 (PR #7)."""

from __future__ import annotations

import json
import re
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect._clipboard_scripts import (
    ENABLE_SYSTEM_COPY_MENU_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
)
from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
    enable_system_copy_menu,
)
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager
from browser_stealth.testing.assertions import assert_valid_price


def _extract_grant(script: str) -> str:
    match = re.search(r'__bsSystemCopyGrant = "([^"]+)"', script)
    assert match is not None
    return match.group(1)


def test_clipboard_hook_has_no_dom_fallback_and_requires_trusted_events() -> None:
    """Хук не создаёт textarea в DOM страницы и проверяет isTrusted."""
    assert "createElement('textarea')" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "systemCopyAllowed" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "e.isTrusted !== true" in INSTALL_CLIPBOARD_HOOK_JS
    assert "ev.isTrusted !== true" in INSTALL_CLIPBOARD_HOOK_JS
    assert "enableSystemCopyMenu = (token, options)" in INSTALL_CLIPBOARD_HOOK_JS
    assert "(token, options) => {" in ENABLE_SYSTEM_COPY_MENU_JS


@pytest.mark.asyncio
async def test_enable_system_copy_menu_passes_isolation_token() -> None:
    """Включение меню передаёт в хук токен установленной изоляции."""
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    assert await apply_clipboard_isolation(page) is True
    token = _extract_grant(page.add_init_script.await_args.args[0])

    page.evaluate.reset_mock()
    assert await enable_system_copy_menu(page) is True
    script = page.evaluate.await_args.args[0]
    assert json.dumps(token) in script


@pytest.mark.asyncio
async def test_clipboard_token_shared_between_page_and_context() -> None:
    """Страница и её контекст используют один и тот же токен изоляции."""
    context = MagicMock()
    del context.send
    context.add_init_script = AsyncMock()
    context.evaluate = AsyncMock(return_value=True)

    page = MagicMock()
    del page.send
    page.context = context
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    assert await apply_clipboard_isolation(page) is True
    page_token = _extract_grant(page.add_init_script.await_args.args[0])

    assert await apply_clipboard_isolation(context) is True
    context_token = _extract_grant(context.add_init_script.await_args.args[0])
    assert context_token == page_token

    page.evaluate.reset_mock()
    await copy_to_system_clipboard(page, "секрет")
    assert json.dumps(page_token) in page.evaluate.await_args.args[0]


def test_assert_valid_price_does_not_join_following_number() -> None:
    """Запятая с пробелом после цены — граница, а не разделитель тысяч."""
    with pytest.raises(AssertionError):
        assert_valid_price("19.99, 2 шт.", min_value=1000.0)


def test_assert_valid_price_supports_space_thousands_separator() -> None:
    """Пробелы-разделители тысяч между группами из трёх цифр распознаются."""
    assert_valid_price("1 499,50", min_value=1000.0)
    assert_valid_price("1\u00a0499,50", min_value=1000.0)


def test_assert_valid_price_does_not_join_across_newline() -> None:
    """Числа через перенос строки не склеиваются в одно значение."""
    with pytest.raises(AssertionError):
        assert_valid_price("19\n2025", min_value=1000.0)


@pytest.mark.asyncio
async def test_chromium_manager_stop_without_flag_keeps_preserved_session(tmp_path) -> None:
    """stop() без флага preserve_session_tabs сохраняет сессию после launch с ним."""
    profile_dir = tmp_path / "prof_preserve_stop"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("tabs", encoding="utf-8")

    mgr = ChromiumProcessManager()
    tab = MagicMock()
    tab.close = AsyncMock()
    mock_browser = MagicMock()
    mock_browser.tabs = [tab]
    mock_browser.update_targets = AsyncMock()
    mock_browser.aclose = AsyncMock()
    mock_browser.stop = MagicMock()
    mock_browser._process = None

    from unittest.mock import patch

    with (
        patch("nodriver.start", new=AsyncMock(return_value=mock_browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=False,
            profile_name="prof_preserve_stop",
            preserve_session_tabs=True,
        )

    await mgr.stop(browser=mock_browser, profile_path=profile_dir)
    assert session_file.exists()
