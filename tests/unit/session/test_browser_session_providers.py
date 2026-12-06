"""Unit-тесты ownership и rollback провайдерных адаптеров."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.exceptions import (
    BrowserSessionConfigurationError,
    BrowserSessionError,
    BrowserSessionTimeoutError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.launchers._cdp_discovery import (
    CDPDiscoveryResult,
    CDPEndpoint,
    discover_cdp_connection,
)
from browser_stealth.profiles.models import BrowserProfile
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session import BrowserSession
from browser_stealth.session._common import (
    configured_proxy_status,
    inherited_proxy_status,
    prepare_cdp_request,
)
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
    NavigationRequest,
    ProviderCapabilities,
    ProxyStatus,
    ResourceOwnership,
)
from browser_stealth.session.protocol import AdapterLease, SessionOpenRequest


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


_COMMON_CAPABILITIES = {
    "new_page": True,
    "pages": True,
    "native": True,
    "refresh": True,
    "rollback": True,
}


@pytest.mark.parametrize(
    ("provider", "adapter", "specific"),
    [
        pytest.param(
            "playwright",
            PlaywrightAdapter(),
            {
                "launch": True,
                "attach": True,
                "cdp": True,
                "persistent_profile": True,
                "launch_proxy": True,
                "route_interception": "request",
                "wait_modes": ("none", "commit", "domcontentloaded", "load", "network_idle"),
                "waits_exact": True,
                "native_context": True,
                "profile_data": True,
                "antidetect": True,
            },
            id="playwright",
        ),
        pytest.param(
            "nodriver",
            NodriverAdapter(),
            {
                "launch": True,
                "attach": True,
                "cdp": True,
                "persistent_profile": True,
                "launch_proxy": True,
                "route_interception": "top_level",
                "wait_modes": ("domcontentloaded", "load"),
                "waits_exact": True,
                "native_context": False,
                "profile_data": True,
                "antidetect": True,
            },
            id="nodriver",
        ),
        pytest.param(
            "selenium",
            SeleniumAdapter(),
            {
                "launch": True,
                "attach": True,
                "persistent_profile": True,
                "launch_proxy": True,
                "route_interception": "top_level",
                "wait_modes": ("none", "load"),
                "waits_exact": False,
                "native_context": False,
                "profile_data": True,
                "antidetect": True,
            },
            id="selenium",
        ),
        pytest.param(
            "camoufox",
            CamoufoxAdapter(),
            {
                "launch": True,
                "persistent_profile": True,
                "launch_proxy": True,
                "route_interception": "top_level",
                "wait_modes": ("none", "commit", "domcontentloaded", "load", "network_idle"),
                "waits_exact": True,
                "native_context": True,
                "profile_data": True,
                "antidetect": True,
            },
            id="camoufox",
        ),
        pytest.param(
            "bidi",
            BiDiAdapter(),
            {
                "attach": True,
                "bidi": True,
                "route_interception": "top_level",
                "wait_modes": ("none", "commit", "domcontentloaded", "load"),
                "waits_exact": False,
                "native_context": False,
                "profile_data": False,
                "antidetect": False,
            },
            id="bidi",
        ),
    ],
)
def test_provider_capability_matrix_is_exact(
    provider: BrowserProvider,
    adapter: PlaywrightAdapter | NodriverAdapter | SeleniumAdapter | CamoufoxAdapter | BiDiAdapter,
    specific: dict[str, object],
) -> None:
    expected = ProviderCapabilities(**_COMMON_CAPABILITIES, **specific)

    assert provider in {"playwright", "nodriver", "selenium", "camoufox", "bidi"}
    assert adapter.capabilities() == expected


@pytest.mark.asyncio
async def test_explicit_endpoint_has_priority_over_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = CDPEndpoint(host="127.0.0.1", port=9333, verified=True, profile_verified=True)
    discover = MagicMock(side_effect=AssertionError("Discovery не должен вызываться"))
    monkeypatch.setattr("browser_stealth.session._common.discover_cdp_connection", discover)

    request = await prepare_cdp_request(
        BrowserSessionConfig(
            provider="playwright",
            mode="auto",
            profile_dir=tmp_path,
            endpoint=endpoint,
        ),
        None,
        PlaywrightAdapter().capabilities(),
    )

    assert request.connection_mode == "attach"
    assert request.endpoint is not None
    assert request.endpoint.host == endpoint.host
    assert request.endpoint.port == endpoint.port
    assert request.endpoint.profile_dir == tmp_path.resolve()
    assert request.ownership_intent == ResourceOwnership(transport=True, driver_runtime=True)
    discover.assert_not_called()


@pytest.mark.asyncio
async def test_auto_without_discovery_launches_without_network_search(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discover = MagicMock(side_effect=AssertionError("Discovery запрещён"))
    monkeypatch.setattr("browser_stealth.session._common.discover_cdp_connection", discover)

    request = await prepare_cdp_request(
        BrowserSessionConfig(
            provider="playwright",
            mode="auto",
            profile_dir=tmp_path,
            allow_discovery=False,
        ),
        None,
        PlaywrightAdapter().capabilities(),
    )

    assert request.connection_mode == "launch"
    assert request.endpoint is None
    discover.assert_not_called()


@pytest.mark.asyncio
async def test_auto_without_profile_is_ephemeral_owned_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discover = MagicMock(side_effect=AssertionError("Без профиля discovery не нужен"))
    monkeypatch.setattr("browser_stealth.session._common.discover_cdp_connection", discover)

    request = await prepare_cdp_request(
        BrowserSessionConfig(provider="playwright", mode="auto"),
        None,
        PlaywrightAdapter().capabilities(),
    )

    assert request.connection_mode == "launch"
    assert request.ownership_intent.browser_process is True
    assert request.ownership_intent.profile_directory is False
    discover.assert_not_called()


@pytest.mark.asyncio
async def test_attach_not_found_never_falls_back_to_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "browser_stealth.session._common.discover_cdp_connection",
        MagicMock(return_value=CDPDiscoveryResult(status="not_found")),
    )

    with pytest.raises(BrowserSessionConfigurationError, match="не найден"):
        await prepare_cdp_request(
            BrowserSessionConfig(provider="playwright", mode="attach", profile_dir=tmp_path),
            None,
            PlaywrightAdapter().capabilities(),
        )


@pytest.mark.asyncio
async def test_auto_uncertain_discovery_is_structured_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "browser_stealth.session._common.discover_cdp_connection",
        MagicMock(
            return_value=CDPDiscoveryResult(
                status="uncertain",
                reason="Порт не подтверждён для профиля",
            )
        ),
    )

    with pytest.raises(BrowserSessionError, match="не подтверждён") as raised:
        await prepare_cdp_request(
            BrowserSessionConfig(provider="playwright", mode="auto", profile_dir=tmp_path),
            None,
            PlaywrightAdapter().capabilities(),
        )

    assert raised.value.code == "cdp_discovery_uncertain"


@pytest.mark.asyncio
async def test_locked_auto_profile_without_endpoint_cannot_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "browser_stealth.session._common.discover_cdp_connection",
        MagicMock(return_value=CDPDiscoveryResult(status="not_found", profile_locked=True)),
    )
    monkeypatch.setattr("browser_stealth.session._common.is_profile_locked", lambda _path: True)

    with pytest.raises(BrowserSessionError, match="заблокирован"):
        await prepare_cdp_request(
            BrowserSessionConfig(provider="playwright", mode="auto", profile_dir=tmp_path),
            None,
            PlaywrightAdapter().capabilities(),
        )


@pytest.mark.asyncio
async def test_locked_attach_profile_with_confirmed_endpoint_is_allowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = CDPEndpoint(host="127.0.0.1", port=9333, verified=True, profile_verified=True)
    monkeypatch.setattr(
        "browser_stealth.session._common.discover_cdp_connection",
        MagicMock(
            return_value=CDPDiscoveryResult(
                status="found",
                endpoint=endpoint,
                profile_locked=True,
            )
        ),
    )
    monkeypatch.setattr("browser_stealth.session._common.is_profile_locked", lambda _path: True)

    request = await prepare_cdp_request(
        BrowserSessionConfig(provider="playwright", mode="attach", profile_dir=tmp_path),
        None,
        PlaywrightAdapter().capabilities(),
    )

    assert request.connection_mode == "attach"
    assert request.endpoint == endpoint


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", [PlaywrightAdapter(), CamoufoxAdapter()])
async def test_playwright_compatible_pages_are_native_objects(adapter: object) -> None:
    first = object()
    created = object()
    context = MagicMock(pages=[first])
    context.new_page = AsyncMock(return_value=created)
    lease = AdapterLease(native=context, context=context, page=first)

    assert await adapter.pages(lease) == (first,)
    assert await adapter.new_page(lease) is created
    context.new_page.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_nodriver_pages_are_native_tabs() -> None:
    first = object()
    created = object()
    browser = MagicMock(tabs=[first])
    browser.get = AsyncMock(return_value=created)
    lease = AdapterLease(native=browser, page=first)

    assert await NodriverAdapter().pages(lease) == (first,)
    assert await NodriverAdapter().new_page(lease) is created
    browser.get.assert_awaited_once_with("about:blank", new_tab=True)


@pytest.mark.asyncio
async def test_selenium_pages_are_window_handles() -> None:
    driver = MagicMock(window_handles=["window-1"])
    driver.current_window_handle = "window-2"
    worker = MagicMock()
    worker.run = AsyncMock(side_effect=lambda function: function())
    lease = AdapterLease(native=driver, provider_state={"worker": worker})
    adapter = SeleniumAdapter()

    assert await adapter.pages(lease) == ("window-1",)
    assert await adapter.new_page(lease) == "window-2"
    driver.switch_to.new_window.assert_called_once_with("tab")


@pytest.mark.asyncio
async def test_bidi_pages_are_context_records_and_new_page_is_identifier() -> None:
    contexts = [{"context": "context-1", "topLevelTraversalId": "traversal-1"}]
    session = MagicMock()
    session.get_contexts = AsyncMock(return_value=contexts)
    session.new_tab = AsyncMock(return_value="context-2")
    lease = AdapterLease(native=session)
    adapter = BiDiAdapter()

    assert await adapter.pages(lease) == tuple(contexts)
    assert await adapter.new_page(lease) == "context-2"
    session.new_tab.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_bidi_profile_is_rejected_before_session_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[object] = []

    def unexpected_session(*_args: object, **_kwargs: object) -> object:
        created.append(object())
        raise AssertionError("BiDiSession не должен создаваться")

    monkeypatch.setattr(
        "browser_stealth.session._providers.bidi.BiDiSession",
        unexpected_session,
    )
    session = BrowserSession.open(
        provider="bidi",
        mode="attach",
        endpoint="ws://127.0.0.1:9222/session/external",
        profile_data=BrowserProfile(),
    )

    with pytest.raises(UnsupportedProviderCapabilityError) as raised:
        await session.start()

    assert raised.value.operation == "profile_data"
    assert created == []
    assert (await session.status()).state == "failed"


def test_authenticated_proxy_status_never_serializes_credentials() -> None:
    proxy = ProxyConfig(
        host="proxy.example",
        port=8080,
        username="proxy-user-sentinel",
        password="proxy-password-sentinel",
    )

    for status in (
        configured_proxy_status(proxy, method="native"),
        inherited_proxy_status(proxy),
    ):
        serialized = status.model_dump_json()
        assert "proxy-user-sentinel" not in serialized
        assert "proxy-password-sentinel" not in serialized
        summary = status.requested
        assert summary is not None
        assert summary.has_auth is True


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
async def test_nodriver_proxy_launch_intent_owns_proxy_resources() -> None:
    adapter = NodriverAdapter()
    proxy = ProxyConfig(host="proxy.example", port=8080)

    request = await adapter.prepare(
        BrowserSessionConfig(provider="nodriver", mode="launch"),
        proxy,
    )

    assert request.connection_mode == "launch"
    assert request.ownership_intent.proxy_resources is True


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
async def test_bidi_borrowed_close_only_disconnects(monkeypatch: pytest.MonkeyPatch) -> None:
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

    borrowed_request = request_for("bidi", mode="attach")
    borrowed_request = replace(
        borrowed_request,
        config=borrowed_request.config.model_copy(
            update={"endpoint": "ws://localhost/session/external"}
        ),
    )
    borrowed_lease = await adapter.open(borrowed_request)
    await adapter.close(borrowed_lease)

    assert len(created) == 1
    assert created[0].auto_create_session is False
    created[0].close.assert_awaited_once()
    assert borrowed_lease.ownership.protocol_session is False


@pytest.mark.asyncio
async def test_bidi_launch_is_rejected_before_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[object] = []

    class FakeBiDiSession:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            created.append(self)

    monkeypatch.setattr("browser_stealth.session._providers.bidi.BiDiSession", FakeBiDiSession)
    request = request_for("bidi")
    request = replace(
        request,
        config=request.config.model_copy(update={"endpoint": "ws://localhost/session"}),
    )

    with pytest.raises(UnsupportedProviderCapabilityError):
        await BiDiAdapter().open(request)

    assert created == []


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


def test_camoufox_attach_is_capability_error_before_side_effects() -> None:
    with pytest.raises(UnsupportedProviderCapabilityError) as exc_info:
        CamoufoxAdapter().validate_config(BrowserSessionConfig(provider="camoufox", mode="attach"))

    assert exc_info.value.operation == "attach"
    assert exc_info.value.capabilities is not None
    assert exc_info.value.capabilities.supported is False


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


@pytest.mark.asyncio
async def test_selenium_worker_cancelled_wait_is_bounded() -> None:
    from browser_stealth.session._providers.selenium import _SyncWorker

    started = threading.Event()
    release = threading.Event()
    worker = _SyncWorker()

    def blocking_call() -> bool:
        started.set()
        return release.wait(timeout=2.0)

    operation = asyncio.create_task(worker.run(blocking_call))
    assert await asyncio.to_thread(started.wait, 1.0)
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation

    loop = asyncio.get_running_loop()
    before = loop.time()
    assert await worker.wait_cancelled(timeout=0.02) == []
    assert loop.time() - before < 0.5
    release.set()
    assert await worker.wait_cancelled(timeout=0.5) == [True]
    await worker.stop()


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


def test_nodriver_rejects_driver_before_prepare() -> None:
    """Чужой driver нельзя молча игнорировать в auto-режиме."""
    with pytest.raises(BrowserSessionConfigurationError, match="driver"):
        NodriverAdapter().validate_config(
            BrowserSessionConfig(provider="nodriver", mode="auto", driver=object())
        )


@pytest.mark.asyncio
async def test_nodriver_connection_check_propagates_ping_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeout пинга не превращается в подтверждённый disconnect."""
    browser = object()
    ping = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver.check_browser_alive",
        lambda _browser: True,
    )
    monkeypatch.setattr("browser_stealth.session._providers.nodriver.ping_browser_tab", ping)

    with pytest.raises(asyncio.TimeoutError):
        await NodriverAdapter().check_connection(AdapterLease(native=browser))

    ping.assert_awaited_once_with(browser, raise_on_timeout=True)


@pytest.mark.asyncio
async def test_nodriver_urls_fall_back_to_evaluate_when_target_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пустой TargetInfo не превращается в пустую строку URL."""
    tab = MagicMock()
    tab.target.url = ""
    tab.get = AsyncMock()
    tab.evaluate = AsyncMock(
        side_effect=lambda expression: (
            "complete" if expression == "document.readyState" else "https://example.com/final"
        )
    )
    browser = MagicMock()
    browser.update_targets = AsyncMock()
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver.check_browser_alive",
        lambda _browser: True,
    )
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver.ping_browser_tab",
        AsyncMock(return_value=True),
    )
    adapter = NodriverAdapter()
    lease = AdapterLease(
        native=browser,
        page=tab,
        provider_state={"auto_accept_dialogs": False},
    )

    result = await adapter.goto(
        lease,
        NavigationRequest(url="https://example.com", timeout=5.0),
    )
    snapshot = await adapter.describe(lease)

    assert result.final_url == "https://example.com/final"
    assert snapshot.current_url == "https://example.com/final"

    tab.evaluate = AsyncMock(return_value="")
    empty_snapshot = await adapter.describe(lease)

    assert empty_snapshot.current_url is None


@pytest.mark.asyncio
async def test_nodriver_managed_cleanup_propagates_stop_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ошибка stop попадает в CleanupRunner вместо ложного complete."""
    browser = MagicMock()
    browser.stop = AsyncMock(side_effect=RuntimeError("stop-sentinel"))
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver.launch_nodriver",
        AsyncMock(return_value=browser),
    )
    adapter = NodriverAdapter()

    lease = await adapter.open(request_for("nodriver"))
    with pytest.raises(RuntimeError, match="stop-sentinel"):
        await adapter.close(lease)


@pytest.mark.asyncio
async def test_nodriver_proxy_cleanup_runs_when_browser_stop_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Независимый SOCKS-туннель освобождается даже при ошибке stop браузера."""
    browser = MagicMock()
    browser.stop = AsyncMock(side_effect=RuntimeError("stop-sentinel"))
    resources = MagicMock(args=[], method="socks")
    resources.close = AsyncMock()
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver.launch_nodriver",
        AsyncMock(return_value=browser),
    )
    acquire = AsyncMock(return_value=resources)
    monkeypatch.setattr(
        "browser_stealth.session._providers.nodriver.acquire_nodriver_proxy", acquire
    )
    adapter = NodriverAdapter()

    lease = await adapter.open(
        request_for("nodriver", proxy=ProxyConfig(host="proxy.example", port=1080))
    )
    with pytest.raises(RuntimeError, match="stop-sentinel"):
        await adapter.close(lease)

    acquire.assert_awaited_once()
    resources.close.assert_awaited_once()
    assert lease.ownership.proxy_resources is True


@pytest.mark.asyncio
async def test_selenium_rollback_without_late_driver_does_not_raise_unbound_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена открытия Selenium до возврата драйвера не вызывает UnboundLocalError в rollback."""
    import sys
    import types

    def failing_chrome(*, options: object) -> object:
        raise RuntimeError("chrome-launch-failed")

    fake_webdriver = types.SimpleNamespace(
        Chrome=failing_chrome,
        ChromeOptions=lambda: MagicMock(arguments=[]),
    )
    fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)
    monkeypatch.setitem(sys.modules, "selenium", fake_selenium)
    monkeypatch.setitem(sys.modules, "selenium.webdriver", fake_webdriver)

    adapter = SeleniumAdapter()
    with pytest.raises(RuntimeError, match="chrome-launch-failed"):
        await adapter.open(request_for("selenium", mode="launch"))


@pytest.mark.asyncio
async def test_selenium_close_stops_service_when_quit_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """При ошибке driver.quit() адаптер Selenium принудительно останавливает service."""
    import sys
    import types

    service = MagicMock()
    service.stop = MagicMock()
    driver = MagicMock()
    driver.quit = MagicMock(side_effect=RuntimeError("quit-failed"))
    driver.service = service

    fake_webdriver = types.SimpleNamespace(
        Chrome=lambda *, options: driver,
        ChromeOptions=lambda: MagicMock(arguments=[]),
    )
    fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)
    monkeypatch.setitem(sys.modules, "selenium", fake_selenium)
    monkeypatch.setitem(sys.modules, "selenium.webdriver", fake_webdriver)

    adapter = SeleniumAdapter()
    lease = await adapter.open(request_for("selenium", mode="launch"))
    with pytest.raises(RuntimeError, match="quit-failed"):
        await adapter.close(lease)

    driver.quit.assert_called_once()
    service.stop.assert_called_once()


@pytest.mark.asyncio
async def test_nodriver_goto_waits_for_document_ready_state() -> None:
    """goto ждёт load через поллинг readyState, раз tab.get возвращается сразу."""
    tab = MagicMock()
    tab.target.url = "https://example.com"
    tab.get = AsyncMock()
    tab.evaluate = AsyncMock(side_effect=["loading", "complete"])
    browser = MagicMock()
    browser.update_targets = AsyncMock()
    adapter = NodriverAdapter()
    lease = AdapterLease(
        native=browser,
        page=tab,
        provider_state={"auto_accept_dialogs": False},
    )

    result = await adapter.goto(lease, NavigationRequest(url="https://example.com"))

    assert result.wait_exact is True
    assert result.wait_until == "load"
    assert tab.evaluate.await_count == 2


@pytest.mark.asyncio
async def test_nodriver_goto_accepts_domcontentloaded_state() -> None:
    """Для wait_until=domcontentloaded достаточно readyState=interactive."""
    tab = MagicMock()
    tab.target.url = "https://example.com"
    tab.get = AsyncMock()
    tab.evaluate = AsyncMock(return_value="interactive")
    browser = MagicMock()
    browser.update_targets = AsyncMock()
    adapter = NodriverAdapter()
    lease = AdapterLease(
        native=browser,
        page=tab,
        provider_state={"auto_accept_dialogs": False},
    )

    result = await adapter.goto(
        lease,
        NavigationRequest(url="https://example.com", wait_until="domcontentloaded"),
    )

    assert result.wait_exact is True
    assert tab.evaluate.await_count == 1


@pytest.mark.asyncio
async def test_nodriver_goto_times_out_when_document_never_becomes_ready() -> None:
    """Если документ не достигает нужного readyState, goto падает по таймауту."""
    tab = MagicMock()
    tab.target.url = "https://example.com"
    tab.get = AsyncMock()
    tab.evaluate = AsyncMock(return_value="loading")
    browser = MagicMock()
    browser.update_targets = AsyncMock()
    adapter = NodriverAdapter()
    lease = AdapterLease(
        native=browser,
        page=tab,
        provider_state={"auto_accept_dialogs": False},
    )

    with pytest.raises(BrowserSessionTimeoutError):
        await adapter.goto(lease, NavigationRequest(url="https://example.com", timeout=0.2))
