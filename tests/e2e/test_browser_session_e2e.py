"""E2E-проверки ownership BrowserSession на реальном Chromium."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from browser_stealth import BrowserSession, CDPEndpoint, verify_cdp_endpoint
from browser_stealth.connection import check_browser_alive
from browser_stealth.launchers._browser_paths import discover_browser_executable
from browser_stealth.session import BrowserProvider, ResourceOwnership

_OWNED_PROVIDERS: tuple[BrowserProvider, ...] = (
    "playwright",
    "nodriver",
    "selenium",
    "camoufox",
)
_OWNED_PAGE_URL = "data:text/html,<title>owned lifecycle</title>"


async def _chromium_executable(playwright: Any | None = None) -> str:
    """Находит Chromium без запуска браузера или пропускает тест."""
    executable = discover_browser_executable()
    if executable is not None and Path(executable).is_file():
        return executable
    if playwright is None:
        async_api = pytest.importorskip(
            "playwright.async_api",
            reason="Для поиска Chromium требуется Playwright",
        )
        async with async_api.async_playwright() as manager:
            executable = manager.chromium.executable_path
    else:
        executable = playwright.chromium.executable_path
    if not isinstance(executable, str) or not Path(executable).is_file():
        pytest.skip("Chromium для E2E не установлен")
    return executable


async def _owned_launch_options(
    provider: BrowserProvider,
    browser_args: list[str],
) -> dict[str, object]:
    """Проверяет зависимости и браузер до запуска owned-сессии."""
    if provider == "camoufox":
        pytest.importorskip("camoufox", reason="Camoufox не установлен")
        pkgman = pytest.importorskip("camoufox.pkgman", reason="Camoufox не установлен")
        try:
            pkgman.camoufox_path(download_if_missing=False)
            executable = pkgman.launch_path()
        except (FileNotFoundError, pkgman.CamoufoxNotInstalled, pkgman.UnsupportedVersion) as exc:
            pytest.skip(f"Браузер Camoufox не установлен: {exc}")
        if not Path(executable).is_file():
            pytest.skip("Браузер Camoufox не установлен")
        return {}

    pytest.importorskip(provider, reason=f"Опциональный провайдер {provider} не установлен")
    executable = await _chromium_executable()
    args = list(browser_args)
    if provider == "selenium":
        args.insert(0, "--headless=new")
    return {"browser_executable": executable, "browser_args": tuple(args)}


async def _assert_owned_session_pages(
    session: BrowserSession,
    provider: BrowserProvider,
) -> None:
    """Проверяет native, new_page и pages на настоящем браузере."""
    native = session.native
    assert native is not None
    created = await session.new_page()
    pages = await session.pages()
    assert isinstance(pages, tuple)
    assert created in pages

    if provider in {"playwright", "camoufox"}:
        async_api = pytest.importorskip("playwright.async_api")
        assert isinstance(created, async_api.Page)
        context = session.context
        assert isinstance(context, async_api.BrowserContext)
        native_pages = tuple(context.pages)
        if provider == "playwright":
            assert isinstance(native, async_api.Browser)
        else:
            assert isinstance(native, (async_api.Browser, async_api.BrowserContext))
    elif provider == "nodriver":
        nodriver = pytest.importorskip("nodriver")
        assert isinstance(native, nodriver.Browser)
        assert isinstance(created, nodriver.Tab)
        native_pages = tuple(native.tabs)
    else:
        webdriver = pytest.importorskip("selenium.webdriver.remote.webdriver")
        assert isinstance(native, webdriver.WebDriver)
        assert isinstance(created, str)
        assert native.current_window_handle == created
        native_pages = tuple(native.window_handles)
    assert pages == native_pages

    await session.goto(_OWNED_PAGE_URL)
    if provider in {"playwright", "camoufox"}:
        assert await created.title() == "owned lifecycle"
    elif provider == "nodriver":
        await created.get(_OWNED_PAGE_URL)
        assert await created.evaluate("document.title", return_by_value=True) == "owned lifecycle"
    else:
        assert native.title == "owned lifecycle"


def _assert_owned_native_stopped(
    native: Any,
    provider: BrowserProvider,
    *,
    context: Any | None = None,
) -> None:
    """Проверяет удержанный native-объект после завершения owned-сессии."""
    if provider == "playwright":
        async_api = pytest.importorskip("playwright.async_api")
        assert isinstance(native, async_api.Browser)
        assert native.is_connected() is False
    elif provider == "nodriver":
        assert check_browser_alive(native) is False
    elif provider == "selenium":
        webdriver = pytest.importorskip("selenium.webdriver.remote.webdriver")
        assert isinstance(native, webdriver.WebDriver)
        assert native.service.process is not None
        assert native.service.process.poll() is not None
    else:
        async_api = pytest.importorskip("playwright.async_api")
        assert isinstance(native, (async_api.Browser, async_api.BrowserContext))
        assert context is not None
        assert isinstance(context, async_api.BrowserContext)
        assert context.is_closed() is True
        if isinstance(native, async_api.Browser):
            browser = native
        else:
            assert context is native
            browser = context.browser
        assert isinstance(browser, async_api.Browser)
        assert browser.is_connected() is False


def _external_selenium_driver(executable: str, browser_args: list[str]) -> Any:
    """Создаёт внешний headless Chrome с общими E2E-флагами без поиска CDP-порта."""
    webdriver = pytest.importorskip("selenium.webdriver")
    options = webdriver.ChromeOptions()
    options.binary_location = executable
    options.add_argument("--headless=new")
    options.add_argument("--disable-dev-shm-usage")
    for argument in browser_args:
        options.add_argument(argument)
    return webdriver.Chrome(options=options)


async def _active_endpoint(profile: Path) -> CDPEndpoint:
    """Дожидается записи CDP-порта внешним Chromium."""
    for _ in range(100):
        port_file = profile / "DevToolsActivePort"
        if port_file.exists():
            lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
            if lines:
                return CDPEndpoint(host="127.0.0.1", port=int(lines[0]), verified=True)
        await asyncio.sleep(0.05)
    raise AssertionError("Chromium не записал DevToolsActivePort")


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_operation", ["detach", "close"])
async def test_playwright_cdp_attach_keeps_external_chromium_alive(
    tmp_path: Path,
    e2e_browser_args: list[str],
    terminal_operation: str,
) -> None:
    """Detach и close attached-сессии не завершают внешний Chromium."""
    async_api = pytest.importorskip("playwright.async_api")
    profile = tmp_path / "external"
    async with async_api.async_playwright() as playwright:
        executable = await _chromium_executable(playwright)
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            executable_path=executable,
            args=["--remote-debugging-port=0", *e2e_browser_args],
        )
        try:
            endpoint = await _active_endpoint(profile)
            async with BrowserSession.open(
                provider="playwright",
                mode="attach",
                endpoint=endpoint,
            ) as session:
                status = await session.status()
                assert status.connection_mode == "attach"
                assert status.ownership is not None
                assert status.ownership.browser_process is False
                assert status.ownership.browser_context is False
                assert status.ownership.transport is True
                assert status.ownership.driver_runtime is True
                assert status.proxy.source == "inherited"

                if terminal_operation == "detach":
                    await session.detach()
                else:
                    await session.close()

            status = await session.status()
            assert status.state == "closed"
            assert status.cleanup_complete is True
            assert status.cleanup_issues == ()
            assert external.pages
            assert not external.pages[0].is_closed()
            await external.pages[0].goto("data:text/html,<title>external alive</title>")
            assert await external.pages[0].title() == "external alive"
            assert verify_cdp_endpoint(endpoint.host, endpoint.port)
        finally:
            await external.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_playwright_attached_refresh_detects_external_close(
    tmp_path: Path,
    e2e_browser_args: list[str],
) -> None:
    """Refresh обнаруживает остановку внешнего Chromium без reconnect."""
    async_api = pytest.importorskip("playwright.async_api")
    profile = tmp_path / "external-refresh"
    async with async_api.async_playwright() as playwright:
        executable = await _chromium_executable(playwright)
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            executable_path=executable,
            args=["--remote-debugging-port=0", *e2e_browser_args],
        )
        external_closed = False
        try:
            endpoint = await _active_endpoint(profile)
            async with BrowserSession.open(
                provider="playwright",
                mode="attach",
                endpoint=endpoint,
            ) as session:
                connected = await session.refresh()
                assert connected.state == "ready"
                assert connected.connected is True

                await external.close()
                external_closed = True
                disconnected = await session.refresh()
                assert disconnected.state == "disconnected"
                assert disconnected.connected is False
                assert disconnected.health == "disconnected"
                assert disconnected.last_error_type == "BrowserSessionDisconnectedError"
                assert disconnected.endpoint is not None
                assert disconnected.endpoint.port == endpoint.port
                assert await session.refresh() == disconnected
                assert not verify_cdp_endpoint(endpoint.host, endpoint.port)

            assert (await session.status()).state == "closed"
        finally:
            if not external_closed:
                await external.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_playwright_auto_discovers_external_cdp(
    tmp_path: Path,
    e2e_browser_args: list[str],
) -> None:
    """Auto находит CDP профиля и подключается без завершения Chromium."""
    async_api = pytest.importorskip("playwright.async_api")
    profile = tmp_path / "external-auto"
    async with async_api.async_playwright() as playwright:
        executable = await _chromium_executable(playwright)
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            executable_path=executable,
            args=["--remote-debugging-port=0", *e2e_browser_args],
        )
        try:
            endpoint = await _active_endpoint(profile)
            async with BrowserSession.open(
                provider="playwright",
                mode="auto",
                profile_dir=profile,
            ) as session:
                status = await session.status()
                assert status.connection_mode == "attach"
                assert status.endpoint is not None
                assert status.endpoint.port == endpoint.port

            assert verify_cdp_endpoint(endpoint.host, endpoint.port)
        finally:
            await external.close()


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_operation", ["detach", "close"])
async def test_nodriver_cdp_attach_keeps_external_chromium_alive(
    tmp_path: Path,
    e2e_browser_args: list[str],
    terminal_operation: str,
) -> None:
    """Detach и close nodriver attached-сессии не завершают внешний Chromium."""
    async_api = pytest.importorskip("playwright.async_api")
    pytest.importorskip("nodriver")
    profile = tmp_path / "external-nodriver"
    async with async_api.async_playwright() as playwright:
        executable = await _chromium_executable(playwright)
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            executable_path=executable,
            args=["--remote-debugging-port=0", *e2e_browser_args],
        )
        try:
            endpoint = await _active_endpoint(profile)
            async with BrowserSession.open(
                provider="nodriver",
                mode="attach",
                endpoint=endpoint,
            ) as session:
                status = await session.status()
                assert status.ownership is not None
                assert status.ownership.browser_process is False

                if terminal_operation == "detach":
                    await session.detach()
                else:
                    await session.close()

            status = await session.status()
            assert status.state == "closed"
            assert status.cleanup_complete is True
            assert status.cleanup_issues == ()
            assert external.pages
            page = external.pages[0]
            assert not page.is_closed()
            await page.goto("data:text/html,<title>external alive</title>")
            assert await page.title() == "external alive"
            assert verify_cdp_endpoint(endpoint.host, endpoint.port)
        finally:
            await external.close()


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_operation", ["detach", "close"])
async def test_selenium_borrowed_session_keeps_external_driver_alive(
    e2e_browser_args: list[str],
    terminal_operation: str,
) -> None:
    """Borrowed Selenium auto сохраняет внешний driver после detach и close."""
    executable = await _chromium_executable()
    driver = _external_selenium_driver(executable, e2e_browser_args)
    original_session_id = driver.session_id
    original_handles = set(driver.window_handles)
    try:
        async with BrowserSession.open(
            provider="selenium",
            mode="auto",
            driver=driver,
        ) as session:
            status = await session.status()
            assert status.state == "ready"
            assert status.requested_mode == "auto"
            assert status.connection_mode == "attach"
            assert status.ownership == ResourceOwnership(driver_runtime=True)
            assert status.proxy.source == "inherited"
            assert session.native is driver
            assert await session.pages() == tuple(driver.window_handles)
            await _assert_owned_session_pages(session, "selenium")

            if terminal_operation == "detach":
                await session.detach()
            else:
                await session.close()

        status = await session.status()
        assert status.state == "closed"
        assert status.connected is False
        assert status.cleanup_complete is True
        assert status.cleanup_errors == ()
        assert status.cleanup_issues == ()
        assert status.possible_resource_leak is False
        assert driver.session_id == original_session_id
        assert original_handles <= set(driver.window_handles)
        assert driver.service.process is not None
        assert driver.service.process.poll() is None
        driver.get("data:text/html,<title>external selenium alive</title>")
        assert driver.title == "external selenium alive"
        assert driver.execute_script("return 6 * 7") == 42
    finally:
        try:
            driver.quit()
        except Exception:
            driver.service.stop()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_owned_playwright_session_closes_its_browser(
    tmp_path: Path,
    e2e_browser_args: list[str],
) -> None:
    """Owned persistent session завершает собственный browser process."""
    pytest.importorskip("playwright.async_api")
    options = await _owned_launch_options("playwright", e2e_browser_args)
    profile = tmp_path / "owned"
    async with BrowserSession.open(
        provider="playwright",
        mode="launch",
        profile_dir=profile,
        headless=True,
        **options,
    ) as session:
        await session.goto("data:text/html,<title>owned</title>")
        assert (await session.status()).ownership.browser_process is True

    assert (await session.status()).state == "closed"


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", _OWNED_PROVIDERS)
async def test_owned_session_lifecycle_removes_temporary_profile(
    provider: BrowserProvider,
    e2e_browser_args: list[str],
) -> None:
    """Owned auto завершает native-браузер и удаляет свой временный профиль."""
    options = await _owned_launch_options(provider, e2e_browser_args)
    session = BrowserSession.open(
        provider=provider,
        mode="auto",
        headless=True,
        temporary_profile=True,
        **options,
    )
    profile_dir: Path | None = None
    native: Any | None = None
    native_context: Any | None = None
    async with session:
        native = session.native
        if provider == "camoufox":
            native_context = session.context
        status = await session.status()
        assert status.state == "ready"
        assert status.connected is True
        assert status.connection_mode == "launch"
        assert status.ownership is not None
        assert status.ownership.browser_process is True
        assert status.ownership.browser_context is True
        assert status.ownership.driver_runtime is True
        assert status.ownership.profile_directory is True
        profile_dir = status.profile_dir
        assert profile_dir is not None and profile_dir.is_dir()
        await _assert_owned_session_pages(session, provider)

    assert native is not None
    _assert_owned_native_stopped(native, provider, context=native_context)
    assert profile_dir is not None and not profile_dir.exists()
    status = await session.status()
    assert status.state == "closed"
    assert status.connected is False
    assert status.cleanup_complete is True
    assert status.cleanup_errors == ()
    assert status.cleanup_issues == ()
    assert status.possible_resource_leak is False


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", _OWNED_PROVIDERS)
async def test_owned_session_preserves_user_profile(
    provider: BrowserProvider,
    tmp_path: Path,
    e2e_browser_args: list[str],
) -> None:
    """Owned auto сохраняет пользовательский profile_dir после закрытия."""
    options = await _owned_launch_options(provider, e2e_browser_args)
    profile = tmp_path / f"{provider}-profile"
    profile.mkdir()
    marker = profile / "user-marker.txt"
    marker.write_text("keep me", encoding="utf-8")

    async with BrowserSession.open(
        provider=provider,
        mode="auto",
        profile_dir=profile,
        headless=True,
        **options,
    ) as session:
        status = await session.status()
        assert status.connection_mode == "launch"
        assert status.profile_dir == profile.resolve()
        assert status.ownership is not None
        assert status.ownership.browser_process is True
        assert status.ownership.profile_directory is False
        await _assert_owned_session_pages(session, provider)

    assert profile.is_dir()
    assert marker.read_text(encoding="utf-8") == "keep me"
    status = await session.status()
    assert status.state == "closed"
    assert status.cleanup_complete is True
    assert status.cleanup_issues == ()
    assert status.possible_resource_leak is False
