"""E2E-тесты автообработки нативных диалогов (beforeunload, alert, confirm) в реальном браузере."""

from __future__ import annotations

import asyncio

import pytest
from playwright.async_api import async_playwright

from browser_stealth import enable_auto_dialog_handler
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.launchers.nodriver import nodriver_session, safe_get_or_open_tab
from browser_stealth.testing.server import LocalTestServer

_BEFOREUNLOAD_LISTENER_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>beforeunload listener</title></head>
<body>
  <textarea id="draft"></textarea>
  <button id="confirm-btn" onclick="window.__confirmed = confirm('Удалить?'); alert('Готово');">
    Confirm
  </button>
  <script>
    window.__confirmed = null;
    window.addEventListener('beforeunload', function(e) {
      e.preventDefault();
      e.returnValue = '';
    });
  </script>
</body>
</html>
"""

_ONBEFOREUNLOAD_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>onbeforeunload</title></head>
<body>
  <textarea id="draft"></textarea>
  <script>
    window.onbeforeunload = function() {
      return 'Leave?';
    };
  </script>
</body>
</html>
"""

_TARGET_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Target</title></head>
<body><div id="done">ok</div></body>
</html>
"""


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_native_dialogs_playwright_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    listener_url = local_test_server.serve_html("/dialog-listener", _BEFOREUNLOAD_LISTENER_HTML)
    onbefore_url = local_test_server.serve_html("/dialog-onbefore", _ONBEFOREUNLOAD_HTML)
    target_url = local_test_server.serve_html("/dialog-target", _TARGET_HTML)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=e2e_browser_args)
        try:
            page = await browser.new_page()
            assert enable_auto_dialog_handler(page) is True

            await page.goto(listener_url, wait_until="load")
            await page.click("#draft")
            await page.fill("#draft", "несохранённый текст")

            await page.click("#confirm-btn")
            confirmed = await asyncio.wait_for(
                page.evaluate("window.__confirmed"),
                timeout=5.0,
            )
            assert confirmed is True

            await asyncio.wait_for(page.goto(target_url, wait_until="load"), timeout=5.0)
            href = await asyncio.wait_for(page.evaluate("window.location.href"), timeout=5.0)
            assert "/dialog-target" in href

            await page.goto(onbefore_url, wait_until="load")
            await page.click("#draft")
            await page.fill("#draft", "ещё черновик")
            await asyncio.wait_for(page.goto(target_url, wait_until="load"), timeout=5.0)
            href2 = await asyncio.wait_for(page.evaluate("window.location.href"), timeout=5.0)
            assert "/dialog-target" in href2
        finally:
            await browser.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_native_dialogs_nodriver_e2e(
    local_test_server: LocalTestServer,
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
) -> None:
    listener_url = local_test_server.serve_html("/dialog-listener", _BEFOREUNLOAD_LISTENER_HTML)
    onbefore_url = local_test_server.serve_html("/dialog-onbefore", _ONBEFOREUNLOAD_HTML)
    target_url = local_test_server.serve_html("/dialog-target", _TARGET_HTML)
    config = AntidetectConfig.preset_stealth_nodriver()

    async with nodriver_session(
        config=config,
        headless=True,
        proxy=e2e_proxy,
        browser_args=e2e_browser_args,
    ) as browser:
        tab = await safe_get_or_open_tab(browser, listener_url, timeout=10.0)
        draft = await asyncio.wait_for(tab.select("#draft", timeout=5.0), timeout=5.0)
        await asyncio.wait_for(draft.click(), timeout=5.0)
        await asyncio.wait_for(draft.send_keys("несохранённый текст"), timeout=5.0)

        confirm_btn = await asyncio.wait_for(tab.select("#confirm-btn", timeout=5.0), timeout=5.0)
        await asyncio.wait_for(confirm_btn.click(), timeout=5.0)
        confirmed = await asyncio.wait_for(tab.evaluate("window.__confirmed"), timeout=5.0)
        assert confirmed is True

        await asyncio.wait_for(tab.get(target_url), timeout=5.0)
        href = await asyncio.wait_for(tab.evaluate("window.location.href"), timeout=5.0)
        assert "/dialog-target" in str(href)

        tab2 = await safe_get_or_open_tab(browser, onbefore_url, timeout=10.0)
        draft2 = await asyncio.wait_for(tab2.select("#draft", timeout=5.0), timeout=5.0)
        await asyncio.wait_for(draft2.click(), timeout=5.0)
        await asyncio.wait_for(draft2.send_keys("ещё черновик"), timeout=5.0)
        await asyncio.wait_for(tab2.get(target_url), timeout=10.0)
        href2 = await asyncio.wait_for(tab2.evaluate("window.location.href"), timeout=5.0)
        assert "/dialog-target" in str(href2)
