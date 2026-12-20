import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect.clipboard import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
    apply_clipboard_isolation,
    copy_to_system_clipboard,
    get_isolated_clipboard_text,
)


@pytest.mark.asyncio
async def test_apply_clipboard_isolation_none() -> None:
    assert await apply_clipboard_isolation(None) is False
    assert await get_isolated_clipboard_text(None) is None


@pytest.mark.asyncio
async def test_apply_clipboard_isolation_playwright() -> None:
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    result = await apply_clipboard_isolation(page)
    assert result is True
    page.add_init_script.assert_awaited_once_with(INSTALL_CLIPBOARD_HOOK_JS)
    page.evaluate.assert_awaited_once_with(INSTALL_CLIPBOARD_HOOK_JS)


@pytest.mark.asyncio
async def test_apply_clipboard_isolation_nodriver(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_cdp_page = MagicMock()
    mock_cdp_page.add_script_to_evaluate_on_new_document.return_value = "cdp_cmd"
    monkeypatch.setitem(sys.modules, "nodriver.cdp", MagicMock(page=mock_cdp_page))
    monkeypatch.setitem(sys.modules, "nodriver.cdp.page", mock_cdp_page)

    tab = MagicMock()
    tab.send = AsyncMock()
    tab.evaluate = AsyncMock(return_value=True)
    del tab.add_init_script

    result = await apply_clipboard_isolation(tab)
    assert result is True
    assert tab.send.await_count == 1
    assert tab.evaluate.await_count == 1


@pytest.mark.asyncio
async def test_get_isolated_clipboard_text() -> None:
    tab = MagicMock()
    tab.evaluate = AsyncMock(return_value="copied text content")
    text = await get_isolated_clipboard_text(tab)
    assert text == "copied text content"


def test_clipboard_hook_blocks_cut_and_paste_leaks() -> None:
    assert "addEventListener('cut', cutHandler, true)" in INSTALL_CLIPBOARD_HOOK_JS
    assert "command === 'cut'" in INSTALL_CLIPBOARD_HOOK_JS
    assert "command === 'paste'" in INSTALL_CLIPBOARD_HOOK_JS
    assert "clearSelectionWithoutClipboard" in INSTALL_CLIPBOARD_HOOK_JS
    assert "__bsCopyToSystemClipboard" in INSTALL_CLIPBOARD_HOOK_JS


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_none() -> None:
    assert await copy_to_system_clipboard(None, "текст") is False


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_playwright() -> None:
    page = MagicMock()
    page.evaluate = AsyncMock(return_value=True)

    result = await copy_to_system_clipboard(page, 'привет "мир"')
    assert result is True
    script = page.evaluate.await_args.args[0]
    assert COPY_TO_SYSTEM_CLIPBOARD_JS in script
    assert '"привет \\"мир\\""' in script


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_selenium() -> None:
    driver = MagicMock()
    del driver.evaluate
    driver.execute_async_script = MagicMock(return_value=True)

    result = await copy_to_system_clipboard(driver, "текст")
    assert result is True
    driver.execute_async_script.assert_called_once()


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_fallback_execute_script() -> None:
    driver = MagicMock()
    del driver.evaluate
    del driver.execute_async_script
    driver.execute_script = MagicMock(return_value=False)

    result = await copy_to_system_clipboard(driver, "текст")
    assert result is False
    driver.execute_script.assert_called_once()
