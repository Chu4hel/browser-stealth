"""Real-browser проверки hit-test перед физическим кликом."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.async_api import async_playwright

from browser_stealth import ClickInterceptedError
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.humanize import async_click
from browser_stealth.launchers.nodriver import nodriver_session, safe_get_or_open_tab
from browser_stealth.testing.server import LocalTestServer

_PAGE_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Click hit-test E2E</title></head>
<body>
  <button id="target" style="position:absolute;left:300px;top:200px;width:140px;height:44px">
    <span id="target-child" style="display:block;width:100%;height:100%">Настоящий клик</span>
  </button>
  <div id="overlay" style="display:none;position:fixed;inset:0;z-index:10"></div>
  <div id="passive" style="display:none;position:fixed;inset:0;z-index:20;pointer-events:none"></div>
  <script>
    window.mouseEvents = [];
    ['mousedown', 'mouseup', 'click'].forEach(function(type) {
      document.addEventListener(type, function(event) {
        window.mouseEvents.push({
          type: type,
          target: event.target.id,
          trusted: event.isTrusted,
          x: event.clientX,
          y: event.clientY
        });
      });
    });
  </script>
</body>
</html>
"""


async def _evaluate_json(target: Any, expression: str) -> Any:
    raw = await target.evaluate(f"JSON.stringify(({expression})())")
    return json.loads(raw) if isinstance(raw, str) else raw


async def _set_mode(target: Any, mode: str) -> None:
    await _evaluate_json(
        target,
        f"""() => {{
          const overlay = document.getElementById('overlay');
          const passive = document.getElementById('passive');
          overlay.style.display = {json.dumps(mode)} === 'blocking' ? 'block' : 'none';
          passive.style.display = {json.dumps(mode)} === 'passive' ? 'block' : 'none';
          window.mouseEvents = [];
        }}""",
    )


async def _events(target: Any) -> list[dict[str, Any]]:
    return await _evaluate_json(target, "() => window.mouseEvents")


def _assert_trusted_click(events: list[dict[str, Any]]) -> None:
    assert [event["type"] for event in events] == ["mousedown", "mouseup", "click"]
    assert all(event["trusted"] is True for event in events)
    assert events[-1]["target"] == "target-child"


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_click_hit_test_playwright_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    page_url = local_test_server.serve_html("/hit-test", _PAGE_HTML)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=e2e_browser_args)
        try:
            page = await browser.new_page()
            await page.goto(page_url, wait_until="load")

            await _set_mode(page, "passive")
            result = await async_click(
                page,
                selector="#target",
                hit_test=True,
                on_intercept="return",
            )
            assert result is not None
            assert result.clicked is True
            assert result.reason == "descendant"
            _assert_trusted_click(await _events(page))

            await _set_mode(page, "blocking")
            result = await async_click(
                page,
                selector="#target",
                hit_test=True,
                on_intercept="return",
            )
            assert result is not None
            assert result.status == "intercepted"
            assert result.reason == "overlay"
            assert result.top_element == "div#overlay"
            assert await _events(page) == []

            with pytest.raises(ClickInterceptedError):
                await async_click(page, selector="#target", hit_test=True)
            assert await _events(page) == []
        finally:
            await browser.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_click_hit_test_nodriver_e2e(
    local_test_server: LocalTestServer,
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
) -> None:
    page_url = local_test_server.serve_html("/hit-test", _PAGE_HTML)
    config = AntidetectConfig.preset_stealth_nodriver()

    async with nodriver_session(
        config=config,
        headless=True,
        proxy=e2e_proxy,
        browser_args=e2e_browser_args,
    ) as browser:
        tab = await safe_get_or_open_tab(browser, page_url, timeout=10.0)
        await config.apply_to_nodriver(tab)

        box = await _evaluate_json(
            tab,
            """() => {
              const rect = document.querySelector('#target').getBoundingClientRect();
              return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
            }""",
        )
        x = int(box["x"])
        y = int(box["y"])

        await _set_mode(tab, "passive")
        result = await async_click(
            tab,
            selector="#target",
            x=x,
            y=y,
            hit_test=True,
            on_intercept="return",
        )
        assert result is not None
        assert result.clicked is True
        assert result.reason == "descendant"
        _assert_trusted_click(await _events(tab))

        await _set_mode(tab, "blocking")
        result = await async_click(
            tab,
            selector="#target",
            x=x,
            y=y,
            hit_test=True,
            on_intercept="return",
        )
        assert result is not None
        assert result.status == "intercepted"
        assert result.reason == "overlay"
        assert result.top_element == "div#overlay"
        assert await _events(tab) == []

        with pytest.raises(ClickInterceptedError):
            await async_click(tab, selector="#target", x=x, y=y, hit_test=True)
        assert await _events(tab) == []
