import json
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect.clipboard import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    ENABLE_SYSTEM_COPY_MENU_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
    apply_clipboard_isolation,
    copy_to_system_clipboard,
    enable_system_copy_menu,
    get_isolated_clipboard_text,
)
from browser_stealth.antidetect.context_menu_extension import (
    NATIVE_COPY_MENU_ID,
    get_context_menu_extension_dir,
    get_context_menu_launch_args,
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
    script = page.add_init_script.await_args.args[0]
    assert "__BS_SYSTEM_COPY_GRANT__" not in script
    assert script.startswith(INSTALL_CLIPBOARD_HOOK_JS.split("__BS_SYSTEM_COPY_GRANT__")[0])
    page.evaluate.assert_awaited_once_with(script)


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
    assert "addEventListenerSafe(document, 'cut', cutHandler, true)" in INSTALL_CLIPBOARD_HOOK_JS
    assert "command === 'cut'" in INSTALL_CLIPBOARD_HOOK_JS
    assert "command === 'paste'" in INSTALL_CLIPBOARD_HOOK_JS
    assert "clearSelectionWithoutClipboard" in INSTALL_CLIPBOARD_HOOK_JS
    assert "__bsCopyToSystemClipboard" in INSTALL_CLIPBOARD_HOOK_JS
    assert "__BS_SYSTEM_COPY_GRANT__" in INSTALL_CLIPBOARD_HOOK_JS
    assert "anchorEl.isContentEditable" in INSTALL_CLIPBOARD_HOOK_JS


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_none() -> None:
    assert await copy_to_system_clipboard(None, "текст") is False


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_playwright() -> None:
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    assert await apply_clipboard_isolation(page) is True
    page.evaluate.reset_mock()
    result = await copy_to_system_clipboard(page, 'привет "мир"')
    assert result is True
    script = page.evaluate.await_args.args[0]
    assert COPY_TO_SYSTEM_CLIPBOARD_JS in script
    assert '"привет \\"мир\\""' in script


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_nodriver_awaits_promise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_cdp_page = MagicMock()
    mock_cdp_page.add_script_to_evaluate_on_new_document.return_value = "cdp_cmd"
    monkeypatch.setitem(sys.modules, "nodriver.cdp", MagicMock(page=mock_cdp_page))
    monkeypatch.setitem(sys.modules, "nodriver.cdp.page", mock_cdp_page)

    tab = MagicMock()
    tab.send = AsyncMock()
    tab.evaluate = AsyncMock(return_value=True)
    del tab.add_init_script

    assert await apply_clipboard_isolation(tab) is True
    tab.evaluate.reset_mock()
    result = await copy_to_system_clipboard(tab, "текст")
    assert result is True
    tab.evaluate.assert_awaited_once()
    assert tab.evaluate.await_args.kwargs.get("await_promise") is True


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_uses_token_after_isolation() -> None:
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    await apply_clipboard_isolation(page)
    page.evaluate.reset_mock()
    await copy_to_system_clipboard(page, "секрет")
    script = page.evaluate.await_args.args[0]
    assert "null, " not in script


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_selenium() -> None:
    driver = MagicMock()
    del driver.send
    del driver.evaluate
    del driver.add_init_script
    driver.execute_cdp_cmd = MagicMock()
    driver.execute_script = MagicMock(return_value=True)
    driver.execute_async_script = MagicMock(return_value=True)

    assert await apply_clipboard_isolation(driver) is True
    driver.execute_async_script.assert_not_called()
    result = await copy_to_system_clipboard(driver, "текст")
    assert result is True
    driver.execute_async_script.assert_called_once()


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_fallback_execute_script() -> None:
    driver = MagicMock()
    del driver.send
    del driver.evaluate
    del driver.execute_async_script
    del driver.add_init_script
    driver.execute_cdp_cmd = MagicMock()
    driver.execute_script = MagicMock(side_effect=[True, False])

    assert await apply_clipboard_isolation(driver) is True
    result = await copy_to_system_clipboard(driver, "текст")
    assert result is False
    assert driver.execute_script.call_count == 2
    assert driver.execute_script.call_args.args[0].startswith("return ")


def test_system_copy_menu_installed_in_hook() -> None:
    assert "__bsEnableSystemCopyMenu" in INSTALL_CLIPBOARD_HOOK_JS
    assert (
        "addEventListenerSafe(document, 'contextmenu', onContextMenu, true)"
        in INSTALL_CLIPBOARD_HOOK_JS
    )
    assert "Копировать в системный буфер" in INSTALL_CLIPBOARD_HOOK_JS
    assert "data-bs-context-menu" in INSTALL_CLIPBOARD_HOOK_JS
    assert "__bsEnableSystemCopyMenu" in ENABLE_SYSTEM_COPY_MENU_JS


@pytest.mark.asyncio
async def test_enable_system_copy_menu_none() -> None:
    assert await enable_system_copy_menu(None) is False


@pytest.mark.asyncio
async def test_enable_system_copy_menu_playwright() -> None:
    page = MagicMock()
    page.evaluate = AsyncMock(return_value=True)

    result = await enable_system_copy_menu(page, label="В системный")
    assert result is True
    script = page.evaluate.await_args.args[0]
    assert ENABLE_SYSTEM_COPY_MENU_JS in script
    assert '"label": "В системный"' in script


@pytest.mark.asyncio
async def test_enable_system_copy_menu_selenium() -> None:
    driver = MagicMock()
    del driver.evaluate
    driver.execute_script = MagicMock(return_value=True)

    result = await enable_system_copy_menu(driver)
    assert result is True
    driver.execute_script.assert_called_once()


def test_native_context_menu_extension_files() -> None:
    ext_dir = get_context_menu_extension_dir()
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    background = (ext_dir / "background.js").read_text(encoding="utf-8")

    offscreen = (ext_dir / "offscreen.js").read_text(encoding="utf-8")

    assert manifest["manifest_version"] == 3
    assert "contextMenus" in manifest["permissions"]
    assert "clipboardWrite" in manifest["permissions"]
    assert "offscreen" in manifest["permissions"]
    assert "scripting" not in manifest["permissions"]
    assert (ext_dir / "offscreen.html").is_file()
    assert manifest["background"]["service_worker"] == "background.js"
    assert NATIVE_COPY_MENU_ID in background
    assert 'contexts: ["selection"]' in background
    assert "chrome.contextMenus.create" in background
    assert "chrome.contextMenus.onClicked" in background
    assert "chrome.offscreen" in background
    assert "chrome.runtime.sendMessage" in background
    assert "navigator.clipboard" in offscreen


def test_native_context_menu_launch_args() -> None:
    ext_dir = get_context_menu_extension_dir()
    args = get_context_menu_launch_args()
    assert f"--disable-extensions-except={ext_dir}" in args
    assert f"--load-extension={ext_dir}" in args

    custom = get_context_menu_launch_args("/tmp/custom-ext")
    assert any(arg.startswith("--load-extension=") and "custom-ext" in arg for arg in custom)
