"""Обязательные локальные E2E-проверки antidetect в реальных Playwright и Selenium."""

from __future__ import annotations

import pytest
from playwright.async_api import async_playwright
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from browser_stealth.antidetect import (
    apply_antidetect_nodriver,
    apply_antidetect_playwright,
    apply_antidetect_selenium,
)
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.launchers.nodriver import nodriver_session
from browser_stealth.testing.server import LocalTestServer

pytestmark = pytest.mark.e2e

_COOKIE_NAME = "local_antidetect_cookie"
_COOKIE_VALUE = "ready"
_PAGE_SCRIPT = f"""
window.__localAntidetectScript = "executed";
document.documentElement.dataset.javascript = "executed";
document.cookie = "{_COOKIE_NAME}={_COOKIE_VALUE}; Path=/; SameSite=Lax";
"""
_PAGE_HTML = f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Local antidetect page</title>
  <script>{_PAGE_SCRIPT}</script>
</head>
<body>
  <h1 id="local-title">Local antidetect DOM</h1>
  <a id="local-next-link" href="/destination">Continue to destination</a>
</body>
</html>
"""
_DESTINATION_HTML = f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Local antidetect destination</title>
  <script>{_PAGE_SCRIPT}</script>
</head>
<body><h1 id="destination-title">Destination DOM</h1></body>
</html>
"""
_RUNTIME_SCRIPT = """({
  hardwareConcurrency: navigator.hardwareConcurrency,
  deviceMemory: navigator.deviceMemory,
  webdriver: navigator.webdriver,
  pageScript: window.__localAntidetectScript
})"""


def _antidetect_config() -> AntidetectConfig:
    """Возвращает общий агрессивный отпечаок для локальных браузерных проверок."""
    return AntidetectConfig.preset_aggressive(
        hardware_concurrency=12,
        device_memory=16,
        session_seed="local-antidetect-e2e",
    )


def _serve_pages(server: LocalTestServer) -> tuple[str, str]:
    """Регистрирует общую исходную страницу и страницу перехода по DOM-ссылке."""
    page_url = server.serve_html("/antidetect", _PAGE_HTML)
    destination_url = server.serve_html("/destination", _DESTINATION_HTML)
    return page_url, destination_url


def _assert_runtime(runtime: object) -> None:
    """Проверяет runtime-отпечаок и исполнение страничного JavaScript до body."""
    assert isinstance(runtime, dict), f"Неожиданный runtime-результат: {runtime!r}"
    assert runtime["hardwareConcurrency"] == 12
    assert runtime["deviceMemory"] == 8
    assert runtime.get("webdriver") is False or runtime.get("webdriver") is None
    assert runtime["pageScript"] == "executed"


def _assert_destination_cookie_header(server: LocalTestServer) -> None:
    """Проверяет, что браузер отправил JavaScript-cookie при переходе по ссылке."""
    destination_requests = [
        request for request in server.requests_log if request.path == "/destination"
    ]
    assert destination_requests, "Браузер не запросил страницу перехода по DOM-ссылке"
    cookie_header = destination_requests[-1].headers.get("Cookie", "")
    assert f"{_COOKIE_NAME}={_COOKIE_VALUE}" in cookie_header


@pytest.mark.asyncio
async def test_local_antidetect_playwright_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    """Применяет antidetect к BrowserContext до new_page и проверяет навигацию."""
    page_url, destination_url = _serve_pages(local_test_server)
    config = _antidetect_config()

    async with async_playwright() as playwright:
        browser = None
        try:
            browser = await playwright.chromium.launch(
                headless=True,
                args=e2e_browser_args,
            )
            context = await browser.new_context()
            await apply_antidetect_playwright(context, config=config)
            page = await context.new_page()

            await page.goto(page_url, wait_until="load")
            _assert_runtime(await page.evaluate(_RUNTIME_SCRIPT))
            assert await page.locator("html").get_attribute("data-javascript") == "executed"
            assert await page.locator("#local-title").inner_text() == "Local antidetect DOM"
            cookies = await context.cookies([page_url])
            assert any(
                cookie["name"] == _COOKIE_NAME and cookie["value"] == _COOKIE_VALUE
                for cookie in cookies
            )

            link = page.get_by_role("link", name="Continue to destination")
            assert await link.get_attribute("href") == "/destination"
            await link.click()
            await page.wait_for_url(destination_url, wait_until="load")

            assert page.url == destination_url
            _assert_runtime(await page.evaluate(_RUNTIME_SCRIPT))
            assert await page.locator("#destination-title").inner_text() == "Destination DOM"
            cookies = await context.cookies([destination_url])
            assert any(
                cookie["name"] == _COOKIE_NAME and cookie["value"] == _COOKIE_VALUE
                for cookie in cookies
            )
            _assert_destination_cookie_header(local_test_server)
        finally:
            if browser is not None:
                await browser.close()


def test_local_antidetect_selenium_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    """Применяет antidetect к реальному Chrome и проверяет runtime, cookie и ссылку."""
    page_url, destination_url = _serve_pages(local_test_server)
    config = _antidetect_config()
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--disable-dev-shm-usage")
    for argument in e2e_browser_args:
        options.add_argument(argument)

    driver: WebDriver | None = None
    try:
        driver = webdriver.Chrome(options=options)
        apply_antidetect_selenium(driver, config=config)
        driver.get(page_url)

        _assert_runtime(driver.execute_script(f"return {_RUNTIME_SCRIPT}"))
        assert driver.find_element(By.TAG_NAME, "html").get_attribute("data-javascript") == (
            "executed"
        )
        assert driver.find_element(By.ID, "local-title").text == "Local antidetect DOM"
        cookie = driver.get_cookie(_COOKIE_NAME)
        assert cookie is not None and cookie["value"] == _COOKIE_VALUE

        link = driver.find_element(By.ID, "local-next-link")
        assert link.text == "Continue to destination"
        assert link.get_attribute("href") == destination_url
        link.click()
        WebDriverWait(driver, 10).until(EC.url_to_be(destination_url))

        assert driver.current_url == destination_url
        _assert_runtime(driver.execute_script(f"return {_RUNTIME_SCRIPT}"))
        assert driver.find_element(By.ID, "destination-title").text == "Destination DOM"
        cookie = driver.get_cookie(_COOKIE_NAME)
        assert cookie is not None and cookie["value"] == _COOKIE_VALUE
        _assert_destination_cookie_header(local_test_server)
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                driver.service.stop()


@pytest.mark.asyncio
async def test_local_antidetect_nodriver_preserves_client_hints_headers_e2e(
    local_test_server: LocalTestServer,
    e2e_browser_args: list[str],
) -> None:
    """Регрессия: при переопределении User-Agent в nodriver браузер обязан отправлять Sec-Ch-Ua*."""
    import asyncio

    page_url, _ = _serve_pages(local_test_server)
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/136.0.7103.92 Safari/537.36"
    )
    config = AntidetectConfig.preset_aggressive(
        hardware_concurrency=12,
        device_memory=16,
        session_seed="local-nodriver-client-hints-e2e",
        user_agent=ua,
    )

    async with nodriver_session(
        config=config,
        headless=True,
        browser_args=e2e_browser_args,
        apply_config_to_tab=False,
    ) as browser:
        tab = browser.main_tab
        await apply_antidetect_nodriver(tab, config=config, strict=True)
        localhost_url = page_url.replace("127.0.0.1", "localhost")
        await tab.get(localhost_url)
        await asyncio.sleep(0.5)

        matching = [req for req in local_test_server.requests_log if req.path == "/antidetect"]
        assert matching, "Браузер nodriver не выполнил запрос к локальному серверу"
        headers = {k.lower(): v for k, v in matching[-1].headers.items()}
        assert headers.get("user-agent") == ua
        sec_ch_ua = headers.get("sec-ch-ua", "")
        assert sec_ch_ua, f"Заголовок Sec-Ch-Ua отсутствует. Полученные заголовки: {headers}"
        assert "136" in sec_ch_ua
        assert headers.get("sec-ch-ua-platform") == '"Windows"'
        assert headers.get("sec-ch-ua-mobile") == "?0"
