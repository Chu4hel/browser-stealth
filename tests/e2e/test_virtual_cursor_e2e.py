"""Real-browser проверки виртуального курсора внутри страницы."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import async_playwright

from browser_stealth import inspect
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.humanize import VirtualCursor, async_click
from browser_stealth.launchers.nodriver import nodriver_session, safe_get_or_open_tab
from browser_stealth.testing.server import LocalTestServer

_PAGE_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Virtual cursor E2E</title></head>
<body>
  <button id="target" style="position:absolute;left:300px;top:200px;width:140px;height:44px">
    Настоящий клик
  </button>
  <iframe id="widget" title="Frame" src="{frame_url}" style="width:200px;height:80px"></iframe>
  <script>
    window.moveEvents = 0;
    window.lastTrusted = null;
    window.clickEvents = [];
    document.addEventListener('mousemove', () => { window.moveEvents += 1; });
    document.addEventListener('click', (event) => {
      window.clickEvents.push({
        target: event.target.id || event.target.tagName,
        trusted: event.isTrusted,
        x: event.clientX,
        y: event.clientY
      });
      if (event.target.closest('#target')) window.lastTrusted = event.isTrusted;
    });
  </script>
</body>
</html>
"""

_FRAME_HTML = "<!doctype html><html><body><button>Frame button</button></body></html>"
_NEXT_HTML = "<!doctype html><html><head><title>Next</title></head><body>Next page</body></html>"

_STATE_EXPRESSION = """() => {
  const roots = document.querySelectorAll('[data-bs-overlay="virtual-cursor"]');
  if (!roots.length) return null;
  const root = roots[0];
  const style = getComputedStyle(root);
  const rect = root.getBoundingClientRect();
  const trail = root.querySelector('polyline');
  return {
    count: roots.length,
    x: rect.x,
    y: rect.y,
    pointerEvents: style.pointerEvents,
    position: style.position,
    zIndex: style.zIndex,
    visibility: style.visibility,
    transform: root.style.transform,
    points: trail ? trail.getAttribute('points') : '',
    ariaHidden: root.getAttribute('aria-hidden')
  };
}"""

_FRAME_EXPRESSION = """() => Array.from(document.querySelectorAll('iframe')).map((frame) =>
  frame.contentDocument.querySelectorAll('[data-bs-overlay="virtual-cursor"]').length
)"""


async def _evaluate_json(target: Any, expression: str) -> Any:
    raw = await target.evaluate(f"JSON.stringify(({expression})())")
    return json.loads(raw) if isinstance(raw, str) else raw


async def _state(target: Any) -> dict[str, Any] | None:
    return await _evaluate_json(target, _STATE_EXPRESSION)


async def _wait_for_cursor(target: Any, timeout: float = 5.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        state = await _state(target)
        if state is not None:
            return state
        await asyncio.sleep(0.05)
    raise AssertionError("Виртуальный курсор не появился после навигации.")


def _serve_pages(server: LocalTestServer) -> tuple[str, str, str]:
    frame_url = server.serve_html("/frame", _FRAME_HTML)
    page_url = server.serve_html("/page", _PAGE_HTML.replace("{frame_url}", frame_url))
    next_url = server.serve_html("/next", _NEXT_HTML)
    return page_url, next_url, frame_url


def _assert_common_state(state: dict[str, Any]) -> None:
    assert state["count"] == 1
    assert state["pointerEvents"] == "none"
    assert state["position"] == "fixed"
    assert state["zIndex"] == "2147483647"
    assert state["visibility"] == "visible"
    assert state["ariaHidden"] == "true"


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_virtual_cursor_playwright_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
    tmp_path: Path,
) -> None:
    page_url, next_url, _ = _serve_pages(local_test_server)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=e2e_browser_args)
        try:
            page = await browser.new_page()
            await page.goto(page_url, wait_until="load")

            async with VirtualCursor(page, x=100, y=100, trail_length=3) as cursor:
                _assert_common_state(await _state(page))
                assert await _evaluate_json(page, _FRAME_EXPRESSION) == [0]

                moves_before = await page.evaluate("window.moveEvents")
                box = await page.locator("#target").bounding_box()
                assert box is not None
                x = box["x"] + box["width"] / 2
                y = box["y"] + box["height"] / 2
                await cursor.move_to(x, y)
                assert await page.evaluate("window.moveEvents") == moves_before

                await page.locator("#target").click()
                assert await page.evaluate("window.lastTrusted") is True

                visible_shot = tmp_path / "cursor-visible.png"
                hidden_shot = tmp_path / "cursor-hidden.png"
                await page.screenshot(path=str(visible_shot))
                await cursor.hide()
                assert (await _state(page))["visibility"] == "hidden"
                await page.screenshot(path=str(hidden_shot))
                assert visible_shot.read_bytes() != hidden_shot.read_bytes()
                await cursor.show()

                matches = await inspect.find(
                    page,
                    selector='[data-bs-overlay="virtual-cursor"]',
                    include_hidden=True,
                )
                assert matches == []

                await page.goto(next_url, wait_until="load")
                state = await _wait_for_cursor(page)
                _assert_common_state(state)
                await cursor.install()
                await cursor.move_to(222, 111)
                moved = await _state(page)
                assert moved["x"] == 222
                assert moved["y"] == 111
                assert len(moved["points"].split()) == 2
                assert moved["points"].split()[-1] == "222,111"

            assert await _state(page) is None
            await page.reload(wait_until="load")
            assert await _state(page) is None

            async with VirtualCursor(page, x=5, y=6):
                replaced = await _state(page)
                assert replaced["count"] == 1
                assert replaced["x"] == 5
                assert replaced["y"] == 6
            await page.reload(wait_until="load")
            assert await _state(page) is None
        finally:
            await browser.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_virtual_cursor_nodriver_e2e(
    local_test_server: LocalTestServer,
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
    tmp_path: Path,
) -> None:
    page_url, next_url, _ = _serve_pages(local_test_server)
    config = AntidetectConfig.preset_stealth_nodriver()

    async with nodriver_session(
        config=config,
        headless=True,
        proxy=e2e_proxy,
        browser_args=e2e_browser_args,
    ) as browser:
        tab = await safe_get_or_open_tab(browser, page_url, timeout=10.0)
        await config.apply_to_nodriver(tab)

        async with VirtualCursor(tab, x=100, y=100, trail_length=3) as cursor:
            _assert_common_state(await _state(tab))
            assert await _evaluate_json(tab, _FRAME_EXPRESSION) == [0]

            moves_before = await tab.evaluate("window.moveEvents")
            box = await _evaluate_json(
                tab,
                """() => {
                  const rect = document.querySelector('#target').getBoundingClientRect();
                  return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
                }""",
            )
            await cursor.move_to(box["x"], box["y"])
            assert await tab.evaluate("window.moveEvents") == moves_before

            await async_click(tab, x=int(box["x"]), y=int(box["y"]))
            diagnostics = await _evaluate_json(
                tab,
                f"""() => {{
                  const hit = document.elementFromPoint(
                    {json.dumps(box["x"])}, {json.dumps(box["y"])}
                  );
                  return {{
                    trusted: window.lastTrusted,
                    clicks: window.clickEvents,
                    hit: hit ? hit.id || hit.tagName : null
                  }};
                }}""",
            )
            assert diagnostics["trusted"] is True, diagnostics

            visible_shot = tmp_path / "nodriver-cursor-visible.png"
            hidden_shot = tmp_path / "nodriver-cursor-hidden.png"
            await inspect.screenshot(tab, visible_shot)
            await cursor.hide()
            assert (await _state(tab))["visibility"] == "hidden"
            await inspect.screenshot(tab, hidden_shot)
            assert visible_shot.read_bytes() != hidden_shot.read_bytes()
            await cursor.show()

            matches = await inspect.find(
                tab,
                selector='[data-bs-overlay="virtual-cursor"]',
                include_hidden=True,
            )
            assert matches == []

            await tab.get(next_url)
            state = await _wait_for_cursor(tab)
            _assert_common_state(state)
            await cursor.install()
            await cursor.move_to(222, 111)
            moved = await _state(tab)
            assert moved["x"] == 222
            assert moved["y"] == 111
            assert len(moved["points"].split()) == 2
            assert moved["points"].split()[-1] == "222,111"

        assert await _state(tab) is None
        await tab.get(next_url)
        assert await _state(tab) is None

        async with VirtualCursor(tab, x=7, y=8):
            replaced = await _state(tab)
            assert replaced["count"] == 1
            assert replaced["x"] == 7
            assert replaced["y"] == 8
        await tab.get(next_url)
        assert await _state(tab) is None
