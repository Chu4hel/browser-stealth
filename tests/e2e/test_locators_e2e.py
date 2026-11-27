"""Real-browser E2E-тесты слоя локаторов, healing, shadow DOM, iframe, vision и human_*."""

from __future__ import annotations

import pytest
from playwright.async_api import async_playwright

from browser_stealth import (
    AmbiguousElementError,
    BrowserSession,
    ElementObscuredError,
    ElementResolver,
    FrameSpec,
    LocatorSpec,
    StaleTargetError,
    UnsupportedCapabilityError,
    VisionMatch,
    VisualQuery,
    human_click,
    human_drag,
    human_hover,
    human_scroll_to,
    human_type,
)
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.launchers.nodriver import nodriver_session, safe_get_or_open_tab
from browser_stealth.testing.server import LocalTestServer

pytestmark = pytest.mark.e2e

_E2E_HTML = """<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Locators E2E</title></head>
<body style="height:2000px">
  <button id="btn-primary" data-testid="main-btn" style="position:absolute;left:50px;top:40px;width:120px;height:40px">
    Войти
  </button>
  <button class="dup-btn" style="position:absolute;left:200px;top:40px;width:90px;height:40px">Копия</button>
  <button class="dup-btn" style="position:absolute;left:300px;top:40px;width:90px;height:40px">Копия</button>

  <input id="email-input" aria-label="Почта" style="position:absolute;left:50px;top:110px;width:200px;height:32px" />

  <div id="drag-src" style="position:absolute;left:50px;top:170px;width:60px;height:40px;background:#ccc">SRC</div>
  <div id="drag-dst" style="position:absolute;left:180px;top:170px;width:80px;height:40px;background:#eee">DST</div>

  <div id="shadow-host" style="position:absolute;left:50px;top:240px"></div>
  <iframe id="child-frame" name="child-frame" src="{frame_url}"
          style="position:absolute;left:50px;top:300px;width:260px;height:100px;border:4px solid #333"></iframe>

  <button id="far-btn" style="position:absolute;left:50px;top:1600px;width:120px;height:40px">Дальняя кнопка</button>

  <div id="overlay" style="display:none;position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,0.2)"></div>

  <script>
    window.events = [];
    document.getElementById('btn-primary').addEventListener('click', () => window.events.push('primary_clicked'));
    document.getElementById('far-btn').addEventListener('click', () => window.events.push('far_clicked'));
    document.getElementById('drag-src').addEventListener('mousedown', () => window.events.push('drag_down'));
    document.getElementById('drag-dst').addEventListener('mouseup', () => window.events.push('drag_up'));

    const host = document.getElementById('shadow-host');
    const sr = host.attachShadow({ mode: 'open' });
    sr.innerHTML = '<button id="shadow-btn" style="width:120px;height:36px">Теневая</button>';
    sr.getElementById('shadow-btn').addEventListener('click', () => window.events.push('shadow_clicked'));
  </script>
</body>
</html>
"""

_FRAME_HTML = """<!doctype html>
<html><body>
  <button id="frame-btn" style="width:140px;height:40px">Внутри фрейма</button>
  <script>
    window.frameClicked = false;
    document.getElementById('frame-btn').addEventListener('click', () => { window.frameClicked = true; });
  </script>
</body></html>
"""


@pytest.mark.asyncio
async def test_locators_and_human_actions_playwright_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    """Проверяет полный цикл LocatorSpec/ElementResolver/human_* на реальном Playwright."""
    frame_url = local_test_server.serve_html("/frame", _FRAME_HTML)
    page_url = local_test_server.serve_html("/page", _E2E_HTML.replace("{frame_url}", frame_url))

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=e2e_browser_args)
        try:
            page = await browser.new_page()
            await page.goto(page_url, wait_until="load")

            # 1. Ambiguity
            with pytest.raises(AmbiguousElementError) as exc_info:
                await ElementResolver().resolve(page, LocatorSpec(selector="button.dup-btn"))
            assert exc_info.value.candidate_count == 2

            # 2. CSS / role / test_id / xpath + human_click + human_hover
            res_click = await human_click(
                page, LocatorSpec(test_id="main-btn", role="button", name="Войти")
            )
            assert res_click.status == "clicked"
            assert res_click.target is not None
            assert res_click.target.session_id is None

            res_hover = await human_hover(page, LocatorSpec(xpath="//button[@id='btn-primary']"))
            assert res_hover.status == "hovered"

            # 3. human_type
            res_type = await human_type(
                page,
                LocatorSpec(role="textbox", name="Почта", state="editable"),
                text="qa@example.com",
                paste_threshold=5,
            )
            assert res_type.status == "typed"
            assert await page.locator("#email-input").input_value() == "qa@example.com"

            # 4. Scroll + click far button
            res_scroll = await human_scroll_to(page, LocatorSpec(text="Дальняя кнопка", exact=True))
            assert res_scroll.status == "scrolled"
            await human_click(page, LocatorSpec(selector="#far-btn"))

            # 5. Open shadow DOM (shadow=False -> not found, shadow=True -> clicked)
            await page.evaluate("window.scrollTo(0, 0)")
            with pytest.raises(Exception):
                await ElementResolver().resolve(
                    page, LocatorSpec(selector="#shadow-btn", shadow=False), timeout=0.3
                )
            await human_click(page, LocatorSpec(selector="#shadow-btn", shadow=True))

            # 6. Explicit FrameSpec click
            await human_click(
                page,
                LocatorSpec(frame=FrameSpec(name="child-frame"), selector="#frame-btn"),
            )
            frame = page.frame(name="child-frame")
            assert frame is not None
            assert await frame.evaluate("window.frameClicked") is True

            # 7. Drag
            res_drag = await human_drag(
                page, LocatorSpec(selector="#drag-src"), LocatorSpec(selector="#drag-dst")
            )
            assert res_drag.status == "dragged"

            events = await page.evaluate("window.events")
            assert "primary_clicked" in events
            assert "far_clicked" in events
            assert "shadow_clicked" in events
            assert "drag_down" in events and "drag_up" in events

            # 8. Overlay -> ElementObscuredError
            await page.evaluate("document.getElementById('overlay').style.display = 'block'")
            with pytest.raises(ElementObscuredError):
                await human_click(page, LocatorSpec(selector="#btn-primary"))
            await page.evaluate("document.getElementById('overlay').style.display = 'none'")

            # 9. VisionProvider -> bbox conversion + hit-test
            box = await page.locator("#btn-primary").bounding_box()
            assert box is not None
            dpr = await page.evaluate("window.devicePixelRatio || 1")

            class _FakeVision:
                async def locate(self, image: bytes, query: VisualQuery) -> list[VisionMatch]:
                    assert len(image) > 100
                    return [
                        VisionMatch(
                            bbox=(
                                box["x"] * dpr,
                                box["y"] * dpr,
                                box["width"] * dpr,
                                box["height"] * dpr,
                            ),
                            confidence=0.99,
                            label="login",
                        )
                    ]

            with pytest.raises(UnsupportedCapabilityError):
                await ElementResolver().resolve(page, LocatorSpec(vision=VisualQuery(text="Войти")))
            v_res = await human_click(
                page,
                LocatorSpec(vision=VisualQuery(text="Войти")),
                vision_provider=_FakeVision(),
            )
            assert v_res.status == "clicked"

            # 10. Stale on pushState / reload
            target = await ElementResolver().resolve(page, LocatorSpec(selector="#btn-primary"))
            assert await target.is_alive() is True
            await page.evaluate("history.pushState({}, '', '/next-state')")
            assert await target.is_alive() is False
            await page.reload(wait_until="load")
            assert await target.is_alive() is False
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_session_bound_element_ref_and_nodriver_e2e(
    local_test_server: LocalTestServer,
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
) -> None:
    """Проверяет session-bound ElementRef в BrowserSession и работу nodriver Tab."""
    frame_url = local_test_server.serve_html("/frame", _FRAME_HTML)
    page_url = local_test_server.serve_html("/page", _E2E_HTML.replace("{frame_url}", frame_url))

    # 1. BrowserSession + Playwright session-bound ElementRef
    async with BrowserSession.open(
        provider="playwright",
        mode="launch",
        headless=True,
        browser_args=tuple(e2e_browser_args),
    ) as session:
        await session.goto(page_url)
        resolved = await ElementResolver().resolve(
            session, LocatorSpec(selector="#btn-primary", role="button", name="Войти")
        )
        assert resolved.ref.session_id is not None
        res = await human_click(session, resolved.ref)
        assert res.status == "clicked"

        # Навигация делает прежний session ElementRef устаревшим
        await session.goto(f"{page_url}?reloaded=1")
        with pytest.raises(StaleTargetError):
            await ElementResolver().resolve(session, resolved.ref)

    # 2. nodriver Tab
    config = AntidetectConfig.preset_stealth_nodriver()
    async with nodriver_session(
        config=config,
        headless=True,
        proxy=e2e_proxy,
        browser_args=e2e_browser_args,
    ) as browser:
        tab = await safe_get_or_open_tab(browser, page_url, timeout=10.0)
        await config.apply_to_nodriver(tab)
        res_nd = await human_click(tab, LocatorSpec(role="button", name="Войти"))
        assert res_nd.status == "clicked"
        await human_type(
            tab,
            LocatorSpec(selector="#email-input", state="editable"),
            text="nd@example.com",
            paste_threshold=3,
        )
        val = await tab.evaluate("document.getElementById('email-input').value")
        assert val == "nd@example.com"
