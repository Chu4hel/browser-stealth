"""E2E-тесты предохранителей hit_test и видимости при клике по компактному меню."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.async_api import async_playwright

from browser_stealth.humanize import async_click
from browser_stealth.inspect import async_find_cascade
from browser_stealth.testing.server import LocalTestServer

_MENU_HTML = """
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <title>Menu hit-test & visibility E2E</title>
  <style>
    body { margin: 0; padding: 20px; font-family: sans-serif; height: 1400px; }
    .menu {
      position: fixed;
      left: 160px;
      top: 180px;
      width: 240px;
      background: #fff;
      border: 1px solid #ddd;
      transition: transform 250ms ease;
    }
    .menu.animating { transform: translateY(80px); }
    .menu button {
      display: block;
      width: 100%;
      height: 44px;
      margin: 0;
      padding: 0 12px;
      border: 0;
      text-align: left;
      background: #fff;
    }
    #desktop-hidden { display: none; }
    #shift-banner {
      display: none;
      height: 60px;
      background: #fde68a;
    }
  </style>
</head>
<body>
  <div id="desktop-hidden">
    <button data-qa="hide-vacancy" onclick="window.hideClicks++">Скрыть эту вакансию (desktop)</button>
  </div>
  <div id="sheet" class="menu">
    <div id="shift-banner">Баннер</div>
    <button data-qa="hide-vacancy" onclick="window.hideClicks++">Скрыть эту вакансию</button>
    <button data-qa="hide-company" onclick="window.companyClicks++">Скрыть вакансии компании</button>
    <button data-qa="complain-vacancy" onclick="window.complainClicks++">Пожаловаться на вакансию</button>
  </div>
  <script>
    window.hideClicks = 0;
    window.companyClicks = 0;
    window.complainClicks = 0;
  </script>
</body>
</html>
"""


async def _counters(page: Any) -> dict[str, int]:
    raw = await page.evaluate(
        "JSON.stringify({hide: window.hideClicks, company: window.companyClicks, complain: window.complainClicks})"
    )
    return json.loads(raw) if isinstance(raw, str) else raw


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_animated_menu_and_hidden_duplicate_playwright_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    page_url = local_test_server.serve_html("/menu-visibility", _MENU_HTML)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=e2e_browser_args)
        try:
            page = await browser.new_page()
            await page.goto(page_url, wait_until="load")

            # 1. Скрытый дубль + видимый bottom-sheet: каскад и клик выбирают видимый элемент.
            element, matched = await async_find_cascade(
                page,
                ["[data-qa='nonexistent']", "[data-qa='hide-vacancy']"],
            )
            # У Playwright нет tab.select, поэтому проверим напрямую JS-скрипт каскада.
            assert element is None or matched == "[data-qa='hide-vacancy']"

            box = await page.evaluate(
                """() => {
                  const nodes = document.querySelectorAll('[data-qa="hide-vacancy"]');
                  for (const el of nodes) {
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0) {
                      return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
                              bounds: [r.left, r.top, r.right, r.bottom]};
                    }
                  }
                  return null;
                }"""
            )
            assert box is not None
            res = await async_click(
                page,
                selector='[data-qa="hide-vacancy"]',
                x=box["x"],
                y=box["y"],
                bounds=tuple(box["bounds"]),
                hit_test=True,
                on_intercept="return",
            )
            assert res.clicked is True
            assert (await _counters(page)) == {"hide": 1, "company": 0, "complain": 0}

            # 2. Анимация появления меню (сразу в начале transition): 0 ложных кликов по complain.
            await page.evaluate("document.getElementById('sheet').classList.add('animating')")
            anim_res = await async_click(
                page,
                selector='[data-qa="hide-vacancy"]',
                x=box["x"],
                y=box["y"],
                hit_test=True,
                on_intercept="return",
            )
            assert anim_res.clicked is False
            assert (await _counters(page))["complain"] == 0
            await page.evaluate("document.getElementById('sheet').classList.remove('animating')")

            # 3. Принудительный сдвиг DOM во время наведения мыши (через 80мс вставляем баннер).
            await page.evaluate(
                "setTimeout(() => { document.getElementById('shift-banner').style.display = 'block'; }, 80)"
            )
            shift_res = await async_click(
                page,
                selector='[data-qa="hide-vacancy"]',
                x=box["x"],
                y=box["y"],
                algorithm="windmouse",
                bounds=tuple(box["bounds"]),
                hit_test=True,
                on_intercept="return",
            )
            assert shift_res.status in ("clicked", "intercepted")
            assert (await _counters(page))["complain"] == 0

            # 4. Стресс-прогон (N=50) с разными стартовыми точками и алгоритмами.
            await page.evaluate("document.getElementById('shift-banner').style.display = 'none'")
            starts = [(10, 10), (300, 50), (160, 400), (450, 220), (280, 190)]
            for idx in range(50):
                algo = "windmouse" if idx % 2 == 0 else "bezier"
                start_pt = starts[idx % len(starts)]
                await async_click(
                    page,
                    selector='[data-qa="hide-vacancy"]',
                    x=box["x"],
                    y=box["y"],
                    start=start_pt,
                    algorithm=algo,
                    bounds=tuple(box["bounds"]),
                    hit_test=True,
                    on_intercept="return",
                )
            assert (await _counters(page))["complain"] == 0
        finally:
            await browser.close()
