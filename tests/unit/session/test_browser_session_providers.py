"""Unit-тесты ownership и rollback провайдерных адаптеров."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.launchers._cdp_discovery import CDPEndpoint, discover_cdp_connection
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._providers.bidi import BiDiAdapter
from browser_stealth.session._providers.camoufox import CamoufoxAdapter
from browser_stealth.session._providers.nodriver import NodriverAdapter
from browser_stealth.session._providers.playwright import PlaywrightAdapter
from browser_stealth.session._providers.selenium import SeleniumAdapter
from browser_stealth.session.models import (
    BrowserMode,
    BrowserProvider,
    BrowserSessionConfig,
    ConnectionMode,
    ProxyStatus,
    ResourceOwnership,
)
from browser_stealth.session.protocol import SessionOpenRequest


def request_for(
    provider: BrowserProvider,
    *,
    mode: BrowserMode = "launch",
    endpoint: CDPEndpoint | None = None,
    driver: object | None = None,
    proxy: ProxyConfig | None = None,
) -> SessionOpenRequest:
    """Создаёт подготовленный запрос для прямого теста адаптера."""
    config = BrowserSessionConfig(
        provider=provider,
        mode=mode,
        endpoint=endpoint,
        driver=driver,
        antidetect=AntidetectConfig.preset_minimal(),
    )
    connection_mode: ConnectionMode = "launch" if mode == "launch" else "attach"
    return SessionOpenRequest(
        config=config,
        connection_mode=connection_mode,
        ownership_intent=ResourceOwnership(transport=True),
        endpoint=endpoint,
        proxy=proxy,
        proxy_status=ProxyStatus(source="inherited" if connection_mode == "attach" else "none"),
    )


@pytest.mark.asyncio
async def test_nodriver_attach_disconnects_without_stopping_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = MagicMock()
    browser.aclose = AsyncMock()
    browser.stop = AsyncMock()
    uc = MagicMock()
    uc.start = AsyncMock(return_value=browser)
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver._get_nodriver_module", lambda: uc
    )
    adapter = NodriverAdapter()
    endpoint = CDPEndpoint(host="127.0.0.1", port=9222, verified=True)

    lease = await adapter.open(request_for("nodriver", mode="attach", endpoint=endpoint))
    await adapter.close(lease)

    browser.aclose.assert_awaited_once()
    browser.stop.assert_not_called()
    assert lease.ownership.browser_process is False
    assert lease.ownership.transport is True


@pytest.mark.asyncio
async def test_nodriver_owned_launch_uses_managed_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = MagicMock()
    browser.stop = AsyncMock()
    launch = AsyncMock(return_value=browser)
    monkeypatch.setattr("browser_stealth.session._providers.nodriver.launch_nodriver", launch)
    adapter = NodriverAdapter()

    lease = await adapter.open(request_for("nodriver"))
    await adapter.close(lease)

    assert launch.await_args.kwargs["register_lifecycle_cleanup"] is False
    browser.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_playwright_attach_closes_connection_not_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import playwright.async_api as playwright_api

    context = MagicMock()
    page = MagicMock()
    page.url = "about:blank"
    context.pages = [page]
    context.close = AsyncMock()
    browser = MagicMock()
    browser.contexts = [context]
    browser.close = AsyncMock()
    browser.version = "test"
    playwright = MagicMock()
    playwright.stop = AsyncMock()
    playwright.chromium.connect_over_cdp = AsyncMock(return_value=browser)
    manager = MagicMock()
    manager.start = AsyncMock(return_value=playwright)
    monkeypatch.setattr(playwright_api, "async_playwright", lambda: manager)
    adapter = PlaywrightAdapter()
    endpoint = CDPEndpoint(host="127.0.0.1", port=9222, verified=True)

    lease = await adapter.open(request_for("playwright", mode="attach", endpoint=endpoint))
    await adapter.close(lease)

    browser.close.assert_awaited_once()
    context.close.assert_not_awaited()
    playwright.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_playwright_launch_failure_stops_driver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import playwright.async_api as playwright_api

    playwright = MagicMock()
    playwright.stop = AsyncMock()
    playwright.chromium.launch_persistent_context = AsyncMock(
        side_effect=RuntimeError("launch failed")
    )
    manager = MagicMock()
    manager.start = AsyncMock(return_value=playwright)
    monkeypatch.setattr(playwright_api, "async_playwright", lambda: manager)
    request = request_for("playwright")
    request = replace(
        request,
        config=request.config.model_copy(update={"profile_dir": tmp_path}),
    )
    adapter = PlaywrightAdapter()

    with pytest.raises(RuntimeError, match="launch failed"):
        await adapter.open(request)

    playwright.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_bidi_owned_and_borrowed_close_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[FakeBiDiSession] = []

    class FakeBiDiSession:
        def __init__(self, target: object, *, auto_create_session: bool) -> None:
            self.target = target
            self.auto_create_session = auto_create_session
            self.active_context_id = "ctx"
            self.client = MagicMock(is_connected=True)
            self.start = AsyncMock()
            self.close = AsyncMock()
            created.append(self)

    monkeypatch.setattr("browser_stealth.session._providers.bidi.BiDiSession", FakeBiDiSession)
    adapter = BiDiAdapter()

    owned_request = request_for("bidi")
    owned_request = replace(
        owned_request,
        config=owned_request.config.model_copy(update={"endpoint": "ws://localhost/session"}),
    )
    owned_lease = await adapter.open(owned_request)
    await adapter.close(owned_lease)

    borrowed_request = request_for("bidi", mode="attach")
    borrowed_request = replace(
        borrowed_request,
        config=borrowed_request.config.model_copy(
            update={"endpoint": "ws://localhost/session/external"}
        ),
    )
    borrowed_lease = await adapter.open(borrowed_request)
    await adapter.close(borrowed_lease)

    assert created[0].auto_create_session is True
    assert created[1].auto_create_session is False
    created[0].close.assert_awaited_once()
    created[1].close.assert_awaited_once()


@pytest.mark.asyncio
async def test_selenium_borrowed_driver_is_never_quit() -> None:
    driver = MagicMock()
    driver.current_url = "about:blank"
    driver.quit = MagicMock()
    adapter = SeleniumAdapter()
    request = await adapter.prepare(
        BrowserSessionConfig(provider="selenium", mode="attach", driver=driver),
        None,
    )

    lease = await adapter.open(request)
    snapshot = await adapter.describe(lease)
    await adapter.close(lease)

    driver.quit.assert_not_called()
    assert snapshot.current_url == "about:blank"
    assert lease.ownership.protocol_session is False


@pytest.mark.asyncio
async def test_selenium_cancelled_launch_quits_late_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from selenium import webdriver

    started = threading.Event()
    release = threading.Event()
    driver = MagicMock()
    driver.quit = MagicMock()

    def launch_chrome(**_kwargs: object) -> object:
        started.set()
        release.wait(timeout=2.0)
        return driver

    monkeypatch.setattr(webdriver, "Chrome", launch_chrome)
    monkeypatch.setattr(
        "browser_stealth.session._providers.selenium.apply_antidetect_selenium",
        lambda *_args, **_kwargs: None,
    )
    adapter = SeleniumAdapter()
    request = await adapter.prepare(
        BrowserSessionConfig(provider="selenium", mode="launch"),
        None,
    )
    opening = asyncio.create_task(adapter.open(request))
    assert await asyncio.to_thread(started.wait, 2.0)
    opening.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await opening

    driver.quit.assert_called_once()


@pytest.mark.asyncio
async def test_camoufox_entry_failure_exits_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = MagicMock()
    manager.__aenter__ = AsyncMock(side_effect=RuntimeError("entry failed"))
    manager.__aexit__ = AsyncMock()
    monkeypatch.setattr(
        "browser_stealth.session._providers.camoufox.get_async_camoufox_class",
        lambda: lambda **_kwargs: manager,
    )
    adapter = CamoufoxAdapter()

    with pytest.raises(RuntimeError, match="entry failed"):
        await adapter.open(request_for("camoufox"))

    manager.__aexit__.assert_awaited_once()


def test_managed_discovery_reports_uncertain_for_unverified_live_port(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "DevToolsActivePort").write_text("9222\n", encoding="utf-8")
    endpoint = CDPEndpoint(host="127.0.0.1", port=9222, verified=True)
    monkeypatch.setattr(
        "browser_stealth.launchers._cdp_discovery.inspect_cdp_endpoint",
        lambda *_args, **_kwargs: endpoint,
    )
    monkeypatch.setattr(
        "browser_stealth.launchers._cdp_discovery._iter_process_command_lines",
        list,
    )
    monkeypatch.setattr(
        "browser_stealth.launchers._cdp_discovery.is_profile_locked",
        lambda _path: False,
    )

    result = discover_cdp_connection(tmp_path)

    assert result.status == "uncertain"
    assert result.endpoint is not None
    assert result.endpoint.profile_verified is False
