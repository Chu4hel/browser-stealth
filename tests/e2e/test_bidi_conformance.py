"""Conformance-тесты WebDriver BiDi на реальных Selenium Chrome и Firefox."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

pytest.importorskip("websockets", minversion="14.0", reason="WebDriver BiDi требует websockets")
pytest.importorskip("selenium", minversion="4.15.0", reason="WebDriver BiDi требует Selenium")
websockets = pytest.importorskip("websockets")
webdriver = pytest.importorskip("selenium.webdriver")
ChromeOptions = pytest.importorskip("selenium.webdriver.chrome.options").Options
ChromeService = pytest.importorskip("selenium.webdriver.chrome.service").Service
By = pytest.importorskip("selenium.webdriver.common.by").By
SeleniumManager = pytest.importorskip("selenium.webdriver.common.selenium_manager").SeleniumManager
FirefoxOptions = pytest.importorskip("selenium.webdriver.firefox.options").Options
FirefoxService = pytest.importorskip("selenium.webdriver.firefox.service").Service
WebDriver = pytest.importorskip("selenium.webdriver.remote.webdriver").WebDriver
EC = pytest.importorskip("selenium.webdriver.support.expected_conditions")
WebDriverWait = pytest.importorskip("selenium.webdriver.support.ui").WebDriverWait

from browser_stealth import BrowserSession
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.bidi import (
    BiDiClient,
    BiDiCommandError,
    BiDiConnectionError,
    BiDiError,
    BiDiSession,
    apply_antidetect_bidi,
    get_bidi_capability_report,
    resolve_bidi_endpoint,
)
from browser_stealth.exceptions import UnsupportedProviderCapabilityError
from browser_stealth.session import BrowserSessionEvent, ResourceOwnership
from browser_stealth.testing.server import LocalTestServer

pytestmark = [pytest.mark.e2e, pytest.mark.bidi]

_BROWSERS = ("chrome", "firefox")
_OPERATION_METHODS = (
    "session.status",
    "session.new",
    "session.end",
    "session.subscribe",
    "session.unsubscribe",
    "browsingContext.getTree",
    "browsingContext.navigate",
    "browsingContext.create",
    "browsingContext.close",
    "script.evaluate",
    "script.callFunction",
    "script.addPreloadScript",
    "script.removePreloadScript",
)
_PAGE_HTML = """
<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>BiDi conformance</title></head>
<body><h1>Local BiDi page</h1></body>
</html>
"""
_ANTIDETECT_COOKIE_NAME = "bidi_antidetect_cookie"
_ANTIDETECT_PAGE_SCRIPT = f"""
window.__bidiAntidetectScript = "executed";
document.documentElement.dataset.javascript = "executed";
document.cookie = "{_ANTIDETECT_COOKIE_NAME}=ready; Path=/; SameSite=Lax";
"""
_ANTIDETECT_PAGE_HTML = f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>BiDi antidetect page</title>
  <script>{_ANTIDETECT_PAGE_SCRIPT}</script>
</head>
<body>
  <h1 id="bidi-antidetect-title">BiDi antidetect DOM</h1>
  <a id="bidi-antidetect-next" href="/bidi-antidetect-destination">Continue</a>
</body>
</html>
"""
_ANTIDETECT_DESTINATION_HTML = f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>BiDi antidetect destination</title>
  <script>{_ANTIDETECT_PAGE_SCRIPT}</script>
</head>
<body><h1 id="bidi-antidetect-destination-title">BiDi destination DOM</h1></body>
</html>
"""
_ANTIDETECT_RUNTIME_SCRIPT = """({
  hardwareConcurrency: navigator.hardwareConcurrency,
  deviceMemory: navigator.deviceMemory,
  webdriver: navigator.webdriver,
  pageScript: window.__bidiAntidetectScript
})"""


@dataclass
class _BrowserHandle:
    """Selenium driver и признак уже завершённого браузерного процесса."""

    driver: WebDriver
    killed: bool = False


DriverFactory = Callable[..., _BrowserHandle]


@pytest.fixture
def browser_factory(
    browser_name: str,
    e2e_browser_args: list[str],
) -> Iterator[DriverFactory]:
    """Создаёт реальные Selenium-сессии и гарантированно остановляет их сервисы."""
    browser_path, driver_path = _resolve_browser_paths(browser_name)

    with ExitStack() as stack:

        def create(*, chrome_debug_port: int | None = None) -> _BrowserHandle:
            service = (
                ChromeService(executable_path=driver_path)
                if browser_name == "chrome"
                else FirefoxService(executable_path=driver_path)
            )
            stack.callback(service.stop)
            driver = _create_driver(
                browser_name,
                browser_path,
                e2e_browser_args,
                chrome_debug_port,
                service=service,
            )
            handle = _BrowserHandle(driver)
            stack.callback(_close_browser, handle)
            _validate_bidi_capability(driver, browser_name)
            return handle

        yield create


def _kill_process_sync(process_id: int) -> None:
    """Синхронно завершает процесс браузера/сервиса и его дерево."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process_id)],
            check=False,
            capture_output=True,
            text=True,
        )
    else:
        try:
            os.kill(process_id, signal.SIGKILL)
        except OSError:
            pass


def _close_browser(handle: _BrowserHandle) -> None:
    """Завершает браузер или принудительно чистит дерево процессов при сбое."""
    if handle.killed:
        handle.driver.service.stop()
        return
    try:
        handle.driver.quit()
    except Exception:
        moz_pid = handle.driver.capabilities.get("moz:processID")
        if isinstance(moz_pid, int) and not isinstance(moz_pid, bool):
            _kill_process_sync(moz_pid)
        service_proc = getattr(handle.driver.service, "process", None)
        service_pid = getattr(service_proc, "pid", None)
        if isinstance(service_pid, int) and not isinstance(service_pid, bool):
            _kill_process_sync(service_pid)
        try:
            handle.driver.service.stop()
        except Exception:
            pass


def _resolve_browser_paths(browser_name: str) -> tuple[str, str]:
    """Возвращает пути браузера и драйвера или пропускает E2E без установленного браузера."""
    if browser_name not in _BROWSERS:
        raise AssertionError(f"Неизвестный браузер conformance-теста: {browser_name}")
    try:
        paths = SeleniumManager().binary_paths(
            [
                "--browser",
                browser_name,
                "--driver",
                "chromedriver" if browser_name == "chrome" else "geckodriver",
                "--avoid-browser-download",
            ]
        )
    except Exception as exc:
        pytest.skip(f"Selenium Manager не нашёл {browser_name}: {exc}")
    browser_path = paths.get("browser_path")
    driver_path = paths.get("driver_path")
    if not isinstance(browser_path, str) or not Path(browser_path).is_file():
        pytest.skip(f"Браузер {browser_name} не установлен")
    if not isinstance(driver_path, str) or not Path(driver_path).is_file():
        pytest.skip(f"Драйвер {browser_name} не установлен")
    return browser_path, driver_path


def _create_driver(
    browser_name: str,
    browser_path: str,
    browser_args: list[str],
    chrome_debug_port: int | None = None,
    *,
    service: ChromeService | FirefoxService,
) -> WebDriver:
    """Запускает headless-браузер с BiDi по явно найденным путям."""
    if browser_name == "chrome":
        options = ChromeOptions()
        options.binary_location = browser_path
        options.enable_bidi = True
        options.add_argument("--headless=new")
        options.add_argument("--disable-dev-shm-usage")
        if chrome_debug_port is not None:
            options.add_argument(f"--remote-debugging-port={chrome_debug_port}")
        for argument in browser_args:
            options.add_argument(argument)
        return webdriver.Chrome(options=options, service=service)

    if browser_name == "firefox":
        options = FirefoxOptions()
        options.binary_location = browser_path
        options.enable_bidi = True
        options.add_argument("-headless")
        return webdriver.Firefox(options=options, service=service)

    raise AssertionError(f"Неизвестный браузер conformance-теста: {browser_name}")


def _validate_bidi_capability(driver: WebDriver, browser_name: str) -> None:
    """Проверяет настоящий pre-associated endpoint из capabilities Selenium."""
    ws_url = driver.capabilities.get("webSocketUrl")
    assert isinstance(ws_url, str) and ws_url, (
        f"{browser_name} не вернул capabilities['webSocketUrl'] при enable_bidi=True"
    )
    assert driver.capabilities.get("browserName") == browser_name
    assert isinstance(driver.session_id, str) and driver.session_id

    endpoint = resolve_bidi_endpoint(driver)
    assert endpoint.url == ws_url
    assert endpoint.is_pre_associated
    assert endpoint.session_id is not None
    assert endpoint.session_id.casefold() == driver.session_id.casefold()


def _required_context(result: dict[str, object]) -> str:
    """Извлекает непустой идентификатор контекста из ответа браузера."""
    context = result.get("context")
    assert isinstance(context, str) and context, "Ответ BiDi не содержит идентификатор context"
    return context


def _remote_value(result: dict[str, object]) -> object:
    """Извлекает примитивное значение успешного script-результата."""
    assert result.get("type") == "success", f"script-команда завершилась ошибкой: {result}"
    remote_result = result.get("result")
    assert isinstance(remote_result, dict), "script-результат не содержит объект result"
    return remote_result.get("value")


def _assert_antidetect_runtime(runtime: object) -> None:
    """Проверяет общий aggressive-отпечаок и исполнение страничного JavaScript."""
    assert isinstance(runtime, dict), f"Неожиданный antidetect runtime-результат: {runtime!r}"
    assert runtime["hardwareConcurrency"] == 12
    assert runtime["deviceMemory"] == 16
    assert runtime.get("webdriver") is False or runtime.get("webdriver") is None
    assert runtime["pageScript"] == "executed"


def _context_ids(contexts: list[dict[str, object]]) -> set[str]:
    """Возвращает идентификаторы контекстов верхнего уровня."""
    return {
        context
        for item in contexts
        if isinstance((context := item.get("context")), str) and context
    }


async def _wait_for_load(
    events: asyncio.Queue[dict[str, object]],
    context: str,
    url: str,
    timeout: float = 10.0,
) -> dict[str, object]:
    """Ждёт настоящее событие browsingContext.load нужного контекста."""
    async with asyncio.timeout(timeout):
        while True:
            event = await events.get()
            if event.get("context") == context and event.get("url") == url:
                return event


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_bidi_core_operations(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Проверяет status, getTree, create, navigate, evaluate, callFunction и close."""
    handle = browser_factory()
    page_url = local_test_server.serve_html("/core", _PAGE_HTML)

    async with BiDiSession(handle.driver) as session:
        client = session.client
        assert session.ws_url == handle.driver.capabilities["webSocketUrl"]
        assert not session.owns_session
        status = await client.session.status()
        assert isinstance(status.get("ready"), bool)
        message = status.get("message")
        assert isinstance(message, str) and message

        contexts = await client.browsing_context.get_tree(max_depth=0)
        assert isinstance(contexts, list)
        created_context = _required_context(await client.browsing_context.create(type="tab"))
        try:
            navigation = await client.browsing_context.navigate(
                created_context,
                page_url,
                wait="complete",
            )
            assert navigation.get("url") == page_url

            target = {"context": created_context}
            evaluated = await client.script.evaluate("document.title", target)
            assert _remote_value(evaluated) == "BiDi conformance"

            called = await client.script.call_function(
                "(value) => value + 1",
                target,
                arguments=[{"type": "number", "value": 41}],
            )
            assert _remote_value(called) == 42
        finally:
            await client.browsing_context.close(created_context)

        remaining = await client.browsing_context.get_tree(max_depth=0)
        assert created_context not in _context_ids(remaining)


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_bidi_events_subscribe_unsubscribe(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Проверяет реальные subscribe/unsubscribe и событие browsingContext.load."""
    handle = browser_factory()
    page_url = local_test_server.serve_html("/events", _PAGE_HTML)

    async with BiDiSession(handle.driver) as session:
        context = session.active_context_id
        assert isinstance(context, str) and context
        events: asyncio.Queue[dict[str, object]] = asyncio.Queue()

        async def record_load(params: dict[str, object]) -> None:
            await events.put(params)

        client = session.client
        client.events.on("browsingContext.load", record_load)
        subscribed = False
        try:
            await client.session.subscribe(["browsingContext.load"])
            subscribed = True
            await session.navigate(page_url, context_id=context, wait="complete")
            event = await _wait_for_load(events, context, page_url)
            assert event["context"] == context

            await client.session.unsubscribe(["browsingContext.load"])
            subscribed = False
            while not events.empty():
                events.get_nowait()
            await session.navigate(
                f"{page_url}?after-unsubscribe", context_id=context, wait="complete"
            )
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(events.get(), timeout=0.5)
        finally:
            client.events.off("browsingContext.load", record_load)
            if subscribed:
                await client.session.unsubscribe(["browsingContext.load"])


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_bidi_preload_script_add_and_remove(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Проверяет marker preload script на новой странице и его удаление."""
    handle = browser_factory()
    first_url = local_test_server.serve_html("/preload-first", _PAGE_HTML)
    second_url = local_test_server.serve_html("/preload-second", _PAGE_HTML)

    async with BiDiSession(handle.driver) as session:
        script_id: str | None = await session.add_preload_script(
            "() => { window.__bidiConformancePreload = 1; }"
        )
        context_id: str | None = None
        try:
            context_id = await session.new_tab()
            await session.navigate(first_url, context_id=context_id)
            assert (
                await session.evaluate_value(
                    "window.__bidiConformancePreload", context_id=context_id
                )
                == 1
            )

            await session.remove_preload_script(script_id)
            script_id = None
            await session.navigate(second_url, context_id=context_id)
            assert (
                await session.evaluate_value(
                    "window.__bidiConformancePreload", context_id=context_id
                )
                is None
            )
        finally:
            if script_id:
                await session.remove_preload_script(script_id)
            if context_id is not None:
                await session.close_tab(context_id)


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_bidi_antidetect_runtime_and_borrowed_driver(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Применяет BiDi preload, удаляет его и проверяет рабочий borrowed Selenium driver."""
    handle = browser_factory()
    original_handles = set(handle.driver.window_handles)
    native_concurrency = handle.driver.execute_script("return navigator.hardwareConcurrency")
    page_url = local_test_server.serve_html("/bidi-antidetect", _ANTIDETECT_PAGE_HTML)
    destination_url = local_test_server.serve_html(
        "/bidi-antidetect-destination",
        _ANTIDETECT_DESTINATION_HTML,
    )
    config = AntidetectConfig.preset_aggressive(
        hardware_concurrency=12,
        device_memory=16,
        session_seed="bidi-antidetect-e2e",
    )

    async with BiDiSession(handle.driver) as session:
        assert resolve_bidi_endpoint(handle.driver).url == session.ws_url
        assert not session.owns_session
        script_id = await apply_antidetect_bidi(session, config=config)
        assert isinstance(script_id, str) and script_id

        context_id = await session.new_tab()
        await session.navigate(page_url, context_id=context_id)
        runtime_json = await session.evaluate_value(
            f"JSON.stringify({_ANTIDETECT_RUNTIME_SCRIPT})",
            context_id=context_id,
        )
        assert isinstance(runtime_json, str), f"Неожиданный BiDi runtime JSON: {runtime_json!r}"
        _assert_antidetect_runtime(json.loads(runtime_json))
        assert (
            await session.evaluate_value(
                "document.documentElement.dataset.javascript",
                context_id=context_id,
            )
            == "executed"
        )
        assert (
            await session.evaluate_value(
                "document.querySelector('#bidi-antidetect-title').textContent",
                context_id=context_id,
            )
            == "BiDi antidetect DOM"
        )
        assert (
            await session.evaluate_value(
                "document.querySelector('#bidi-antidetect-next').getAttribute('href')",
                context_id=context_id,
            )
            == "/bidi-antidetect-destination"
        )
        await session.remove_preload_script(script_id)

        new_handles = WebDriverWait(handle.driver, 10).until(
            lambda current: [
                window for window in current.window_handles if window not in original_handles
            ]
        )
        assert len(new_handles) == 1
        handle.driver.switch_to.window(new_handles[0])
        assert handle.driver.title == "BiDi antidetect page"
        _assert_antidetect_runtime(
            handle.driver.execute_script(f"return {_ANTIDETECT_RUNTIME_SCRIPT}")
        )
        cookie = handle.driver.get_cookie(_ANTIDETECT_COOKIE_NAME)
        assert cookie is not None and cookie["value"] == "ready"

        handle.driver.find_element(By.ID, "bidi-antidetect-next").click()
        WebDriverWait(handle.driver, 10).until(EC.url_to_be(destination_url))
        assert handle.driver.title == "BiDi antidetect destination"
        assert handle.driver.find_element(By.ID, "bidi-antidetect-destination-title").text == (
            "BiDi destination DOM"
        )
        assert (
            handle.driver.execute_script("return document.documentElement.dataset.javascript")
            == "executed"
        )
        assert (
            handle.driver.execute_script("return navigator.hardwareConcurrency")
            == native_concurrency
        )
        cookie = handle.driver.get_cookie(_ANTIDETECT_COOKIE_NAME)
        assert cookie is not None and cookie["value"] == "ready"
        assert handle.driver.execute_script("return 6 * 7") == 42

    assert handle.driver.current_url == destination_url
    assert handle.driver.title == "BiDi antidetect destination"
    assert handle.driver.execute_script("return 6 * 7") == 42
    destination_requests = [
        request
        for request in local_test_server.requests_log
        if request.path == "/bidi-antidetect-destination"
    ]
    assert destination_requests
    assert f"{_ANTIDETECT_COOKIE_NAME}=ready" in destination_requests[-1].headers.get("Cookie", "")


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_bidi_capability_report_is_safe(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Проверяет capability report, безопасные пробы и отсутствие секретов."""
    handle = browser_factory()
    page_url = local_test_server.serve_html("/report", _PAGE_HTML)

    async with BiDiSession(handle.driver) as session:
        if session.active_context_id is None:
            await session.new_tab()
        await session.navigate(page_url)

        ws_url = handle.driver.capabilities["webSocketUrl"]
        session_id = handle.driver.session_id
        assert isinstance(ws_url, str) and ws_url
        assert isinstance(session_id, str) and session_id
        username = "bidi-report-user"
        password = "bidi-report-password"
        token = "bidi-report-token"
        fragment = "bidi-report-fragment"
        session.declared_capabilities.update(
            {
                "webSocketUrl": f"{ws_url}?token={token}#{fragment}",
                "sessionId": session_id,
                "custom:credentials": {"username": username, "password": password},
            }
        )

        contexts_before = await session.get_contexts()
        report = await get_bidi_capability_report(session, timeout=10.0)
        contexts_after = await session.get_contexts()

        assert report.session_bound is True
        assert report.browser_name == browser_name
        assert isinstance(report.browser_version, str) and report.browser_version
        assert set(report.declared_capabilities) <= {
            "browserName",
            "browserVersion",
            "platformName",
        }
        assert {operation.method for operation in report.operations} == set(_OPERATION_METHODS)

        statuses = {operation.method: operation.status for operation in report.operations}
        for method in (
            "session.status",
            "browsingContext.getTree",
            "script.evaluate",
            "script.callFunction",
        ):
            assert statuses[method] == "supported"
        for operation in report.operations:
            if operation.side_effecting:
                assert operation.status == "unknown"
                assert operation.evidence == "none"

        assert _context_ids(contexts_before) == _context_ids(contexts_after)
        serialized_values = (
            report.model_dump_json(),
            repr(report),
            json.dumps(report.model_dump(mode="json")),
        )
        for serialized in serialized_values:
            for secret in (ws_url, session_id, username, password, token, fragment):
                assert secret not in serialized


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_borrowed_close_keeps_selenium_driver(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Закрытие borrowed BiDiSession не отправляет session.end классической сессии."""
    handle = browser_factory()
    first_url = local_test_server.serve_html("/borrowed-first", _PAGE_HTML)
    second_url = local_test_server.serve_html(
        "/borrowed-second",
        _PAGE_HTML.replace("BiDi conformance", "Borrowed driver is alive"),
    )

    session = BiDiSession(handle.driver)
    await session.start()
    try:
        assert not session.owns_session
        await session.navigate(first_url)
        assert await session.evaluate_value("document.title") == "BiDi conformance"
    finally:
        await session.close()

    await session.close()
    assert session.session_id is None
    assert session.active_context_id is None
    assert not session.client.session_bound
    assert handle.driver.title == "BiDi conformance"
    assert handle.driver.execute_script("return 6 * 7") == 42

    handle.driver.get(second_url)
    assert handle.driver.title == "Borrowed driver is alive"


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_browser_session_bidi_borrowed_lifecycle(
    browser_name: str,
    browser_factory: DriverFactory,
) -> None:
    """BrowserSession использует borrowed BiDi и detach оставляет Selenium driver живым."""
    handle = browser_factory()
    original_handles = set(handle.driver.window_handles)
    original_session_id = handle.driver.session_id
    page_url = "data:text/html,<title>BiDi session page</title>"
    session = BrowserSession.open(provider="bidi", mode="attach", driver=handle.driver)
    await session.start()
    try:
        status = await session.status()
        assert status.state == "ready"
        assert status.connection_mode == "attach"
        assert status.proxy.source == "inherited"
        assert status.ownership is not None
        assert status.ownership.transport is True
        assert status.ownership.browser_process is False
        assert status.ownership.browser_context is False
        assert status.ownership.protocol_session is False
        assert status.ownership.driver_runtime is False

        native = session.native
        assert isinstance(native, BiDiSession)
        assert not native.owns_session
        assert native.ws_url == handle.driver.capabilities["webSocketUrl"]
        initial_pages = await session.pages()
        assert isinstance(initial_pages, tuple) and initial_pages

        created_context = await session.new_page()
        assert isinstance(created_context, str) and created_context
        pages = await session.pages()
        assert isinstance(pages, tuple)
        assert created_context in _context_ids(list(pages))

        await session.goto(page_url)
        assert native.active_context_id == created_context
        assert await native.evaluate_value("document.title") == "BiDi session page"
    finally:
        await session.detach()

    status = await session.status()
    assert status.state == "closed"
    assert status.connected is False
    assert status.cleanup_complete is True
    assert status.cleanup_issues == ()
    assert native.session_id is None
    assert not native.client.is_connected
    assert handle.driver.session_id == original_session_id

    new_handles = WebDriverWait(handle.driver, 10).until(
        lambda current: [
            window for window in current.window_handles if window not in original_handles
        ]
    )
    assert len(new_handles) == 1
    handle.driver.switch_to.window(new_handles[0])
    WebDriverWait(handle.driver, 10).until(EC.title_is("BiDi session page"))
    assert handle.driver.execute_script("return 6 * 7") == 42


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_browser_session_bidi_borrowed_detects_native_transport_close(
    browser_name: str,
    browser_factory: DriverFactory,
) -> None:
    """Закрытие native BiDi transport даёт disconnected без reconnect и quit Selenium."""
    handle = browser_factory()
    original_session_id = handle.driver.session_id
    original_handles = tuple(handle.driver.window_handles)
    session = BrowserSession.open(provider="bidi", mode="attach", driver=handle.driver)
    await session.start()
    try:
        status = await session.status()
        assert status.state == "ready"
        assert status.connection_mode == "attach"
        assert status.ownership == ResourceOwnership(transport=True)
        native = session.native
        assert isinstance(native, BiDiSession)
        assert not native.owns_session
        assert native.client.is_connected
        assert isinstance(native.session_id, str)
        assert native.session_id.casefold() == original_session_id.casefold()
        assert await session.pages()

        await native.close()
        assert native.session_id is None
        assert native.active_context_id is None
        assert not native.client.is_connected

        disconnected = await session.refresh()
        assert disconnected.state == "disconnected"
        assert disconnected.connected is False
        assert disconnected.health == "disconnected"
        assert disconnected.last_error is not None
        assert disconnected.last_error_type == "BrowserSessionDisconnectedError"
        assert disconnected.last_error_message
        assert await session.refresh() == disconnected
        assert not native.client.is_connected
        assert native.session_id is None
        assert handle.driver.session_id == original_session_id
        assert tuple(handle.driver.window_handles) == original_handles
        handle.driver.get("data:text/html,<title>External Selenium alive</title>")
        assert handle.driver.title == "External Selenium alive"
        assert handle.driver.execute_script("return 6 * 7") == 42

        await session.close()
    finally:
        await session.close()

    status = await session.status()
    assert status.state == "closed"
    assert status.connected is False
    assert status.health == "disconnected"
    assert status.last_error_type == "BrowserSessionDisconnectedError"
    assert status.cleanup_complete is True
    assert status.cleanup_errors == ()
    assert status.cleanup_issues == ()
    assert status.possible_resource_leak is False
    assert native.session_id is None
    assert native.active_context_id is None
    assert not native.client.is_connected
    assert handle.driver.session_id == original_session_id
    assert tuple(handle.driver.window_handles) == original_handles
    handle.driver.get("data:text/html,<title>Borrowed cleanup complete</title>")
    assert handle.driver.title == "Borrowed cleanup complete"
    assert handle.driver.execute_script("return 6 * 7") == 42


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_browser_session_bidi_owned_launch_rejected_before_side_effects(
    browser_name: str,
    browser_factory: DriverFactory,
    tmp_path: Path,
) -> None:
    """BiDi owned launch отклоняется до opening, профиля и команд браузеру."""
    handle = browser_factory()
    handles_before = tuple(handle.driver.window_handles)
    session_id_before = handle.driver.session_id
    profile = tmp_path / "bidi-owned-profile"
    events: list[str] = []

    async def observe(event: BrowserSessionEvent) -> None:
        events.append(event.kind)

    session = BrowserSession.open(
        provider="bidi",
        mode="launch",
        driver=handle.driver,
        profile_dir=profile,
    )
    await session.add_observer(observe)
    with pytest.raises(UnsupportedProviderCapabilityError) as raised:
        await session.start()

    assert raised.value.operation == "launch"
    assert events == []
    status = await session.status()
    assert status.state == "failed"
    assert status.connection_mode is None
    assert status.profile_dir is None
    assert status.last_error_type == "UnsupportedProviderCapabilityError"
    assert status.cleanup_complete is True
    assert status.cleanup_errors == ()
    assert status.cleanup_issues == ()
    assert status.possible_resource_leak is False
    assert not profile.exists()
    assert tuple(handle.driver.window_handles) == handles_before
    assert handle.driver.session_id == session_id_before
    assert handle.driver.execute_script("return 6 * 7") == 42


@pytest.mark.parametrize("browser_name", _BROWSERS)
@pytest.mark.asyncio
async def test_browser_kill_fails_pending_command_fast(
    browser_name: str,
    browser_factory: DriverFactory,
    local_test_server: LocalTestServer,
) -> None:
    """Убийство браузера быстро завершает pending-команду BiDiConnectionError."""
    chrome_debug_port = _free_port() if browser_name == "chrome" else None
    handle = browser_factory(chrome_debug_port=chrome_debug_port)
    local_test_server.serve_html("/pending-page", _PAGE_HTML)
    pending: asyncio.Task[dict[str, object]] | None = None

    async with BiDiSession(handle.driver) as session:
        try:
            context = session.active_context_id
            assert isinstance(context, str) and context
            await session.navigate(
                local_test_server.url_for("/pending-page"),
                context_id=context,
            )
            pending = asyncio.create_task(
                session.evaluate(
                    "fetch('/pending').then(() => new Promise(() => {}))",
                    context_id=context,
                )
            )
            await _wait_for_request(local_test_server, "/pending")

            started = asyncio.get_running_loop().time()
            await _kill_browser(handle.driver, browser_name, chrome_debug_port)
            handle.killed = True
            with pytest.raises(BiDiConnectionError):
                await asyncio.wait_for(pending, timeout=5.0)
            assert asyncio.get_running_loop().time() - started < 5.0
        finally:
            if pending is not None:
                if not pending.done():
                    pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def _wait_for_request(server: LocalTestServer, path: str, timeout: float = 10.0) -> None:
    """Ждёт попадания fetch из браузера на локальный HTTP-сервер."""
    async with asyncio.timeout(timeout):
        while not any(request.path == path for request in server.requests_log):
            await asyncio.sleep(0.05)


def _free_port() -> int:
    """Выбирает свободный localhost-порт для Chrome DevTools."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _kill_browser(
    driver: WebDriver,
    browser_name: str,
    chrome_debug_port: int | None,
) -> None:
    """Завершает браузер, не отправляя WebDriver quit или BiDi session.end."""
    if browser_name == "chrome":
        assert chrome_debug_port is not None
        await _kill_chrome(chrome_debug_port)
        return
    if browser_name == "firefox":
        process_id = driver.capabilities.get("moz:processID")
        assert isinstance(process_id, int) and not isinstance(process_id, bool)
        await _kill_process(process_id)
        return
    raise AssertionError(f"Неизвестный браузер conformance-теста: {browser_name}")


async def _kill_process(process_id: int) -> None:
    """Аварийно завершает процесс браузера и его дерево на Windows."""
    if os.name == "nt":
        await asyncio.to_thread(
            subprocess.run,
            ["taskkill", "/F", "/T", "/PID", str(process_id)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.kill(process_id, signal.SIGKILL)


async def _kill_chrome(debug_port: int) -> None:
    """Находит PID Chrome через DevTools и аварийно завершает браузер."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{debug_port}/json/version")
    with opener.open(request, timeout=5.0) as response:
        version = json.load(response)
    ws_url = version.get("webSocketDebuggerUrl") if isinstance(version, dict) else None
    assert isinstance(ws_url, str) and ws_url, "Chrome не вернул webSocketDebuggerUrl"

    async with websockets.connect(ws_url, open_timeout=5.0, close_timeout=2.0) as websocket:
        await websocket.send(json.dumps({"id": 1, "method": "SystemInfo.getProcessInfo"}))
        async with asyncio.timeout(5.0):
            response_payload = json.loads(await websocket.recv())
    result = response_payload.get("result") if isinstance(response_payload, dict) else None
    process_info = result.get("processInfo") if isinstance(result, dict) else None
    assert isinstance(process_info, list), "Chrome не вернул processInfo"
    process_id = next(
        (
            info.get("id")
            for info in process_info
            if isinstance(info, dict) and info.get("type") == "browser"
        ),
        None,
    )
    assert isinstance(process_id, int) and not isinstance(process_id, bool), (
        "Chrome не вернул PID основного процесса браузера"
    )
    await _kill_process(process_id)


def _service_bidi_endpoint(service: ChromeService) -> str:
    """Формирует непривязанный BiDi endpoint запущенного ChromeDriver Service."""
    service_url = urlsplit(service.service_url)
    return urlunsplit(("ws", service_url.netloc, "/session", "", ""))


def _create_owned_service() -> ChromeService:
    """Разрешает ChromeDriver через Selenium Manager без создания WebDriver-сессии."""
    _, driver_path = _resolve_browser_paths("chrome")
    return ChromeService(executable_path=driver_path)


@pytest.mark.parametrize("browser_name", ["chrome"])
@pytest.mark.asyncio
async def test_bidi_only_owned_session_core_chrome(
    browser_name: str,
    e2e_browser_args: list[str],
) -> None:
    """Проверяет обязательный BiDi-only /session + session.new без классической сессии."""
    assert browser_name == "chrome"
    service = _create_owned_service()
    client: BiDiClient | None = None
    service.start()
    try:
        endpoint = _service_bidi_endpoint(service)
        resolved = resolve_bidi_endpoint(endpoint)
        assert resolved.url == endpoint
        assert not resolved.is_pre_associated

        client = BiDiClient(endpoint)
        try:
            await client.connect()
            assert not client.session_bound
            assert (await client.session.status()).get("ready") is True
            capabilities = {
                "alwaysMatch": {
                    "browserName": "chrome",
                    "goog:chromeOptions": {
                        "args": [
                            "--headless=new",
                            "--disable-dev-shm-usage",
                            *e2e_browser_args,
                        ]
                    },
                }
            }
            created = await client.session.new(capabilities)
            owned_session_id = client.session_id
            assert isinstance(owned_session_id, str) and owned_session_id
            assert created.get("sessionId") == owned_session_id
            assert client.session_created is True
            assert client.session_bound is True

            contexts = await client.browsing_context.get_tree(max_depth=0)
            if contexts:
                context = _required_context(contexts[0])
            else:
                context = _required_context(await client.browsing_context.create(type="tab"))
            target = {"context": context}
            assert _remote_value(await client.script.evaluate("1 + 1", target)) == 2
            assert _remote_value(await client.script.call_function("() => 1 + 1", target)) == 2

            report = await get_bidi_capability_report(client, timeout=10.0)
            assert report.session_bound is True
            assert owned_session_id not in report.model_dump_json()
            statuses = {operation.method: operation.status for operation in report.operations}
            assert statuses["session.new"] == "supported"
            assert statuses["session.status"] == "supported"
            assert statuses["browsingContext.getTree"] == "supported"
            assert statuses["script.evaluate"] == "supported"
            assert statuses["script.callFunction"] == "supported"

            await client.session.end()
            assert client.session_id is None
            assert client.session_bound is False
        except BiDiError as exc:
            failure_report = await get_bidi_capability_report(client, timeout=5.0)
            error_code = exc.error_code if isinstance(exc, BiDiCommandError) else None
            pytest.fail(
                "Обязательный Chrome BiDi-only core не выполнен: "
                f"{type(exc).__name__}, error_code={error_code}; "
                f"capability report={failure_report.model_dump_json()}",
                pytrace=False,
            )
        finally:
            try:
                if client.session_bound and client.is_connected:
                    await client.session.end()
            except Exception:
                pass
            finally:
                try:
                    await client.close()
                finally:
                    if client.session_created and client.session_bound:
                        proc = getattr(service, "process", None)
                        pid = getattr(proc, "pid", None)
                        if isinstance(pid, int) and not isinstance(pid, bool):
                            _kill_process_sync(pid)
    finally:
        service.stop()
