"""Unit-тесты lifecycle core BrowserSession."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import browser_stealth.session.core as session_core
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.plan import AntidetectApplyReport
from browser_stealth.exceptions import (
    BrowserSessionClosedError,
    BrowserSessionConfigurationError,
    BrowserSessionDisconnectedError,
    BrowserSessionError,
    BrowserSessionTimeoutError,
    NavigationDeniedError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.fingerprint.models import FingerprintProfile
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.profiles.models import BrowserProfile
from browser_stealth.session import BrowserSession, RouteDecision
from browser_stealth.session.models import (
    BrowserSessionConfig,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ProxyStatus,
    ResourceOwnership,
)
from browser_stealth.session.protocol import AdapterLease, ProviderSnapshot, SessionOpenRequest


class FakeAdapter:
    """Scripted adapter для lifecycle-тестов."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.open_calls = 0
        self.prepare_calls = 0
        self.describe_calls = 0
        self.check_connection_calls = 0
        self.close_calls = 0
        self.fail_open: BaseException | None = None
        self.fail_validate_config: BaseException | None = None
        self.cleanup_started = asyncio.Event()
        self.cleanup_release = asyncio.Event()
        self.delay_cleanup = False
        self.connection_check_started = asyncio.Event()
        self.connection_check_release = asyncio.Event()
        self.delay_connection_check = False
        self.connection_result = True
        self.snapshot_connected = True
        self.capabilities_override: ProviderCapabilities | None = None
        self.native: object = object()
        self.context: object = object()
        self.page: object = object()
        self.requests: list[SessionOpenRequest] = []
        self.prepared_configs: list[BrowserSessionConfig] = []
        self.on_provider_close: Callable[[], None] | None = None
        self.ownership_override: Callable[[ResourceOwnership], ResourceOwnership] | None = None

    def capabilities(self) -> ProviderCapabilities:
        if self.capabilities_override is not None:
            return self.capabilities_override
        return ProviderCapabilities(
            launch=True,
            attach=True,
            cdp=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
            wait_modes=("load",),
            new_page=True,
            pages=True,
            native=True,
            native_context=True,
            refresh=True,
            profile_data=True,
            antidetect=True,
            rollback=True,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        self.calls.append("validate_config")
        if self.fail_validate_config is not None:
            raise self.fail_validate_config

    async def prepare(
        self,
        config: BrowserSessionConfig,
        proxy: Any,
    ) -> SessionOpenRequest:
        self.prepare_calls += 1
        self.prepared_configs.append(config)
        self.calls.append("prepare")
        mode = "launch" if config.mode == "launch" else "attach"
        endpoint = (
            CDPEndpoint(host="127.0.0.1", port=9222, verified=True) if mode == "attach" else None
        )
        return SessionOpenRequest(
            config=config,
            connection_mode=mode,
            ownership_intent=ResourceOwnership(
                browser_process=mode == "launch",
                transport=True,
                profile_directory=config.profile_dir is not None,
            ),
            endpoint=endpoint,
            proxy_status=ProxyStatus(source="inherited" if mode == "attach" else "none"),
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        self.open_calls += 1
        self.requests.append(request)
        self.calls.append("open")
        if self.fail_open is not None:
            raise self.fail_open

        async def cleanup() -> None:
            self.close_calls += 1
            self.calls.append("provider_close")
            if self.on_provider_close is not None:
                self.on_provider_close()
            if self.delay_cleanup:
                self.cleanup_started.set()
                await self.cleanup_release.wait()

        ownership = request.ownership_intent
        if self.ownership_override is not None:
            ownership = self.ownership_override(ownership)
        return AdapterLease(
            native=self.native,
            page=self.page,
            context=self.context,
            ownership=ownership,
            endpoint=request.endpoint,
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={"profile_dir": request.config.profile_dir},
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: Any) -> Any:
        async def cleanup() -> None:
            self.calls.append("native_guard_cleanup")

        return cleanup

    async def install_observer(self, lease: AdapterLease, observer: Any) -> Any:
        async def cleanup() -> None:
            self.calls.append("native_observer_cleanup")

        return cleanup

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        self.calls.append("goto")
        return NavigationResult(
            requested_url=request.url,
            final_url=request.url,
            wait_until=request.wait_until,
        )

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        self.describe_calls += 1
        self.calls.append("describe")
        return ProviderSnapshot(
            connected=self.snapshot_connected,
            current_url="about:blank",
            browser_name="FakeBrowser",
            browser_version="1.0",
        )

    async def check_connection(self, lease: AdapterLease) -> bool:
        self.check_connection_calls += 1
        self.calls.append("check_connection")
        if self.delay_connection_check:
            self.connection_check_started.set()
            await self.connection_check_release.wait()
        return self.connection_result

    async def new_page(self, lease: AdapterLease) -> object:
        self.calls.append("new_page")
        self.page = object()
        return self.page

    async def pages(self, lease: AdapterLease) -> tuple[object, ...]:
        self.calls.append("pages")
        return (lease.page,) if lease.page is not None else ()

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: Any,
    ) -> AntidetectApplyReport:
        self.calls.append("apply_antidetect")
        return AntidetectApplyReport(state="applied", applied=("init_script",))

    async def close(self, lease: AdapterLease) -> None:
        await lease.cleanup()


def make_session(
    monkeypatch: pytest.MonkeyPatch, adapter: FakeAdapter, **kwargs: Any
) -> BrowserSession:
    monkeypatch.setattr("browser_stealth.session.core.get_adapter", lambda _provider: adapter)
    return BrowserSession.open(**kwargs)


async def record_event(events: list[str], event: Any) -> None:
    """Записывает тип lifecycle-события асинхронным наблюдателем."""
    events.append(event.kind)


@pytest.mark.asyncio
async def test_public_async_with_api(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()

    async with make_session(monkeypatch, adapter, mode="launch") as session:
        result = await session.goto("https://example.com")
        status = await session.status()
        assert result.final_url == "https://example.com"
        assert status.state == "ready"
        assert status.connection_mode == "launch"

    status = await session.status()
    assert status.state == "closed"
    assert adapter.close_calls == 1
    await session.close()
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_concurrent_start_and_close_are_serialized(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")

    await asyncio.gather(session.start(), session.start(), session.start())
    assert adapter.open_calls == 1

    await asyncio.gather(session.close(), session.close(), session.close())
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_open_failure_preserves_original_error(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    adapter.fail_open = RuntimeError("startup failed")
    session = make_session(monkeypatch, adapter, mode="launch")

    with pytest.raises(BrowserSessionError) as raised:
        await session.start()

    assert isinstance(raised.value.__cause__, RuntimeError)
    status = await session.status()
    assert status.state == "failed"
    assert status.last_error_type == "BrowserSessionError"
    await session.close()
    assert adapter.close_calls == 0


@pytest.mark.asyncio
async def test_cancelled_close_finishes_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    adapter.delay_cleanup = True
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()

    closing = asyncio.create_task(session.close())
    await adapter.cleanup_started.wait()
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done()

    adapter.cleanup_release.set()
    await closing
    status = await session.status()
    assert status.state == "closed"
    assert status.cleanup_complete is True
    assert status.cleanup_issues == ()
    assert status.possible_resource_leak is False
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_route_guard_denies_before_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")

    async def deny(_request: NavigationRequest) -> RouteDecision:
        return RouteDecision.deny("blocked")

    await session.add_route_guard(deny)
    await session.start()
    with pytest.raises(NavigationDeniedError, match="blocked"):
        await session.goto("https://example.com")
    assert "goto" not in adapter.calls
    await session.close()


@pytest.mark.asyncio
async def test_cleanup_hooks_are_lifo_and_do_not_mask_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")

    async def first(_context: Any) -> None:
        adapter.calls.append("hook_1")

    async def second(_context: Any) -> None:
        adapter.calls.append("hook_2")
        raise RuntimeError("cleanup failed")

    await session.add_route_guard(lambda _request: RouteDecision.allow())
    session.add_cleanup_hook(first)
    session.add_cleanup_hook(second)
    await session.start()
    await session.close()

    assert adapter.calls.index("native_guard_cleanup") < adapter.calls.index("hook_2")
    assert adapter.calls.index("hook_2") < adapter.calls.index("hook_1")
    assert adapter.calls.index("hook_1") < adapter.calls.index("provider_close")
    status = await session.status()
    assert status.cleanup_errors
    assert status.cleanup_complete is True
    assert status.possible_resource_leak is False
    assert len(status.cleanup_issues) == 1
    assert status.cleanup_issues[0].label == "cleanup_hook"
    assert status.cleanup_issues[0].code == "cleanup_failed"


@pytest.mark.asyncio
async def test_strict_ready_observer_rolls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch", strict_observers=True)
    events: list[str] = []

    async def observer(event: Any) -> None:
        events.append(event.kind)
        if event.kind == "ready":
            raise RuntimeError("observer failed")

    await session.add_observer(observer)
    with pytest.raises(BrowserSessionError, match="observer failed"):
        await session.start()

    assert events == ["opening", "ready"]
    assert (await session.status()).state == "failed"
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_unsupported_wait_fails_before_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()

    with pytest.raises(UnsupportedProviderCapabilityError):
        await session.goto("https://example.com", wait_until="network_idle")
    await session.close()


@pytest.mark.asyncio
async def test_cancelled_start_after_acquisition_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    describe_started = asyncio.Event()

    class SlowDescribeAdapter(FakeAdapter):
        async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
            describe_started.set()
            await asyncio.Event().wait()
            return await super().describe(lease)

    adapter = SlowDescribeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    starting = asyncio.create_task(session.start())
    await describe_started.wait()
    starting.cancel()

    with pytest.raises(asyncio.CancelledError):
        await starting

    assert (await session.status()).state == "failed"
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_operations_after_close_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()
    await session.close()

    with pytest.raises(BrowserSessionClosedError):
        await session.goto("https://example.com")
    with pytest.raises(BrowserSessionClosedError):
        await session.start()


@pytest.mark.asyncio
async def test_native_context_and_pages_are_ready_only(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")

    with pytest.raises(BrowserSessionClosedError):
        _ = session.native
    with pytest.raises(BrowserSessionClosedError):
        _ = session.context
    with pytest.raises(BrowserSessionClosedError):
        await session.new_page()
    with pytest.raises(BrowserSessionClosedError):
        await session.pages()
    assert adapter.calls == []

    await session.start()
    assert session.native is adapter.native
    assert session.context is adapter.context
    assert await session.pages() == (adapter.page,)
    created = await session.new_page()
    assert await session.pages() == (created,)

    await session.close()
    with pytest.raises(BrowserSessionClosedError):
        _ = session.native
    with pytest.raises(BrowserSessionClosedError):
        _ = session.context
    with pytest.raises(BrowserSessionClosedError):
        await session.new_page()
    with pytest.raises(BrowserSessionClosedError):
        await session.pages()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "accessor"),
    [
        ("native", "native"),
        ("native_context", "context"),
        ("new_page", "new_page"),
        ("pages", "pages"),
        ("refresh", "refresh"),
    ],
)
async def test_ready_accessors_report_unsupported_capabilities(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    accessor: str,
) -> None:
    adapter = FakeAdapter()
    adapter.capabilities_override = adapter.capabilities().model_copy(update={operation: False})
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()
    calls_before = list(adapter.calls)

    async def access() -> Any:
        if accessor in {"native", "context"}:
            return getattr(session, accessor)
        return await getattr(session, accessor)()

    with pytest.raises(UnsupportedProviderCapabilityError) as raised:
        await access()

    assert raised.value.operation == operation
    assert raised.value.capabilities is not None
    assert raised.value.capabilities.operation == operation
    assert raised.value.capabilities.supported is False
    assert raised.value.capabilities.missing == (operation,)
    assert adapter.calls == calls_before
    await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("attribute", "field"), [("native", "native"), ("context", "context")])
async def test_declared_native_capability_requires_lease_object(
    monkeypatch: pytest.MonkeyPatch,
    attribute: str,
    field: str,
) -> None:
    adapter = FakeAdapter()
    setattr(adapter, field, None)
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()

    with pytest.raises(BrowserSessionError, match="не предоставил") as raised:
        getattr(session, attribute)

    assert raised.value.code == "provider_contract_violation"
    await session.close()


@pytest.mark.asyncio
async def test_pages_requires_provider_tuple_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    class InvalidPagesAdapter(FakeAdapter):
        async def pages(self, lease: AdapterLease) -> tuple[object, ...]:
            return [lease.page]

    adapter = InvalidPagesAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()

    with pytest.raises(BrowserSessionError, match="не кортеж") as raised:
        await session.pages()

    assert raised.value.code == "provider_contract_violation"
    await session.close()


@pytest.mark.asyncio
async def test_refresh_checks_connection_without_prepare_or_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()
    cached = await session.status()
    calls_before = list(adapter.calls)
    assert await session.status() is cached
    assert adapter.calls == calls_before

    status = await session.refresh()

    assert status is not cached
    assert status.state == "ready"
    assert status.connected is True
    assert status.health == "connected"
    assert status.current_url == "about:blank"
    assert adapter.check_connection_calls == 1
    assert adapter.prepare_calls == 1
    assert adapter.open_calls == 1
    assert adapter.describe_calls == 2
    assert adapter.calls == [*calls_before, "check_connection", "describe"]
    await session.close()


@pytest.mark.asyncio
async def test_confirmed_disconnect_is_sticky_and_blocks_ready_operations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    adapter.connection_result = False
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()

    disconnected = await session.refresh()
    repeated = await session.refresh()

    assert repeated is disconnected
    assert disconnected.state == "disconnected"
    assert disconnected.connected is False
    assert disconnected.health == "disconnected"
    assert disconnected.last_error_type == "BrowserSessionDisconnectedError"
    assert disconnected.last_error is not None
    assert disconnected.last_error.kind == "disconnected"
    assert adapter.check_connection_calls == 1
    assert adapter.prepare_calls == 1
    assert adapter.open_calls == 1
    with pytest.raises(BrowserSessionClosedError):
        _ = session.native
    with pytest.raises(BrowserSessionClosedError):
        _ = session.context
    with pytest.raises(BrowserSessionClosedError):
        await session.new_page()
    with pytest.raises(BrowserSessionClosedError):
        await session.pages()
    with pytest.raises(BrowserSessionClosedError):
        await session.goto("https://example.com")
    await session.close()
    assert (await session.status()).state == "closed"


@pytest.mark.asyncio
async def test_disconnected_attached_session_can_detach_without_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    adapter.connection_result = False
    session = make_session(monkeypatch, adapter, mode="attach")
    await session.start()
    await session.refresh()

    await session.detach()

    status = await session.status()
    assert status.state == "closed"
    assert status.connected is False
    assert adapter.check_connection_calls == 1
    assert adapter.prepare_calls == 1
    assert adapter.open_calls == 1
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_refresh_disconnect_exception_updates_state_without_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()

    async def disconnected(_lease: AdapterLease) -> bool:
        raise ConnectionError("backend disconnected")

    monkeypatch.setattr(adapter, "check_connection", disconnected)
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()
    prepare_calls = adapter.prepare_calls
    open_calls = adapter.open_calls

    with pytest.raises(BrowserSessionDisconnectedError):
        await session.refresh()

    status = await session.status()
    assert status.state == "disconnected"
    assert status.connected is False
    assert status.last_error_type == "BrowserSessionDisconnectedError"
    assert adapter.prepare_calls == prepare_calls
    assert adapter.open_calls == open_calls
    await session.close()


@pytest.mark.asyncio
async def test_refresh_timeout_keeps_ready_unknown_without_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    adapter.delay_connection_check = True
    session = make_session(monkeypatch, adapter, mode="launch", open_timeout=0.01)
    await session.start()

    with pytest.raises(BrowserSessionTimeoutError):
        await session.refresh()

    status = await session.status()
    assert status.state == "ready"
    assert status.health == "unknown"
    assert status.last_error_type == "BrowserSessionTimeoutError"
    assert status.last_error is not None
    assert status.last_error.operation == "refresh"
    assert adapter.check_connection_calls == 1
    assert adapter.prepare_calls == 1
    assert adapter.open_calls == 1
    assert adapter.describe_calls == 1
    await session.close()


@pytest.mark.asyncio
async def test_disconnected_startup_snapshot_rolls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    adapter.snapshot_connected = False
    session = make_session(monkeypatch, adapter, mode="launch")

    with pytest.raises(BrowserSessionDisconnectedError, match="не подтвердил соединение"):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.last_error_type == "BrowserSessionDisconnectedError"
    assert status.cleanup_complete is True
    assert adapter.close_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_method", ["detach", "close"])
async def test_attached_terminal_operation_uses_borrowed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    terminal_method: str,
) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="attach")
    phases: list[str] = []
    session.add_cleanup_hook(lambda context: phases.append(context.phase))
    await session.start()
    assert session.state == "ready"
    assert (await session.status()).ownership is not None
    assert (await session.status()).ownership.browser_process is False

    await getattr(session, terminal_method)()
    await getattr(session, terminal_method)()

    status = await session.status()
    assert status.state == "closed"
    assert status.connection_mode == "attach"
    assert phases == [terminal_method]
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_owned_detach_is_rejected_without_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    phases: list[str] = []
    session.add_cleanup_hook(lambda context: phases.append(context.phase))
    await session.start()

    with pytest.raises(UnsupportedProviderCapabilityError) as raised:
        await session.detach()

    assert raised.value.operation == "detach"
    assert raised.value.capabilities is not None
    assert raised.value.capabilities.supported is False
    assert session.state == "ready"
    assert phases == []
    assert adapter.close_calls == 0
    await session.close()
    assert phases == ["close"]
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_temporary_profile_is_owned_and_deleted_after_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = tmp_path / "temporary-profile"
    created.mkdir()
    existed_at_provider_close: list[bool] = []
    removals: list[tuple[Path, dict[str, Any]]] = []
    remove_path = session_core.remove_path

    def create_temp(*, prefix: str) -> Path:
        assert prefix == "browser-stealth-session-"
        return created

    def record_remove(path: str | Path, **kwargs: Any) -> bool:
        removals.append((Path(path), kwargs))
        return remove_path(path, **kwargs)

    monkeypatch.setattr("browser_stealth.session.core.create_temp_dir", create_temp)
    monkeypatch.setattr("browser_stealth.session.core.remove_path", record_remove)
    adapter = FakeAdapter()
    adapter.on_provider_close = lambda: existed_at_provider_close.append(created.exists())
    session = make_session(monkeypatch, adapter, mode="launch", temporary_profile=True)
    await session.start()

    request = adapter.requests[0]
    status = await session.status()
    assert request.config.profile_dir == created
    assert request.config.allow_discovery is False
    assert request.ownership_intent.profile_directory is True
    assert status.profile_dir == created
    assert status.ownership is not None
    assert status.ownership.profile_directory is True
    assert created.is_dir()

    await session.close()

    assert existed_at_provider_close == [True]
    assert removals == [(created, {"on_locked": "raise"})]
    assert not created.exists()
    assert (await session.status()).cleanup_complete is True


@pytest.mark.asyncio
async def test_temporary_profile_is_deleted_on_startup_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = tmp_path / "temporary-profile"
    created.mkdir()
    removals: list[tuple[Path, dict[str, Any]]] = []
    remove_path = session_core.remove_path

    def record_remove(path: str | Path, **kwargs: Any) -> bool:
        removals.append((Path(path), kwargs))
        return remove_path(path, **kwargs)

    monkeypatch.setattr("browser_stealth.session.core.create_temp_dir", lambda prefix: created)
    monkeypatch.setattr("browser_stealth.session.core.remove_path", record_remove)
    adapter = FakeAdapter()
    adapter.fail_open = RuntimeError("Не удалось открыть браузер")
    session = make_session(monkeypatch, adapter, mode="launch", temporary_profile=True)

    with pytest.raises(BrowserSessionError) as raised:
        await session.start()

    assert isinstance(raised.value.__cause__, RuntimeError)
    assert "Не удалось открыть браузер" not in str(raised.value)

    status = await session.status()
    assert status.state == "failed"
    assert status.cleanup_complete is True
    assert status.possible_resource_leak is False
    assert not created.exists()
    assert removals == [(created, {"on_locked": "raise"})]
    assert adapter.close_calls == 0


@pytest.mark.asyncio
async def test_user_profile_directory_is_retained(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_profile = tmp_path / "user-profile"
    user_profile.mkdir()
    marker = user_profile / "marker.txt"
    marker.write_text("пользовательские данные", encoding="utf-8")
    removals: list[Path] = []
    remove_path = session_core.remove_path

    def record_remove(path: str | Path, **kwargs: Any) -> bool:
        removals.append(Path(path))
        return remove_path(path, **kwargs)

    monkeypatch.setattr("browser_stealth.session.core.remove_path", record_remove)
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch", profile_dir=user_profile)
    await session.start()
    await session.close()

    assert marker.read_text(encoding="utf-8") == "пользовательские данные"
    assert removals == []
    assert adapter.close_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "disabled_capability", "expected_error"),
    [
        pytest.param(
            {"mode": "launch"},
            "launch",
            UnsupportedProviderCapabilityError,
            id="owned-launch-unsupported",
        ),
        pytest.param(
            {"mode": "attach"},
            "attach",
            UnsupportedProviderCapabilityError,
            id="attach-unsupported",
        ),
        pytest.param(
            {"profile_data": BrowserProfile()},
            "profile_data",
            UnsupportedProviderCapabilityError,
            id="profile-data-unsupported",
        ),
        pytest.param(
            {"antidetect": AntidetectConfig()},
            "antidetect",
            UnsupportedProviderCapabilityError,
            id="antidetect-unsupported",
        ),
        pytest.param(
            {"mode": "launch", "proxy": "http://proxy.example:8080"},
            "launch_proxy",
            UnsupportedProviderCapabilityError,
            id="launch-proxy-unsupported",
        ),
        pytest.param(
            {"mode": "attach", "temporary_profile": True},
            None,
            BrowserSessionConfigurationError,
            id="temporary-attach",
        ),
        pytest.param(
            {"profile_dir": "user-profile", "temporary_profile": True},
            None,
            BrowserSessionConfigurationError,
            id="temporary-user-profile",
        ),
        pytest.param(
            {"endpoint": "http://127.0.0.1:9222", "temporary_profile": True},
            None,
            BrowserSessionConfigurationError,
            id="temporary-endpoint",
        ),
        pytest.param(
            {"driver": object(), "temporary_profile": True},
            None,
            BrowserSessionConfigurationError,
            id="temporary-driver",
        ),
        pytest.param(
            {"temporary_profile": True},
            "persistent_profile",
            BrowserSessionConfigurationError,
            id="temporary-nonpersistent",
        ),
        pytest.param(
            {"fingerprint": FingerprintProfile(), "antidetect": AntidetectConfig()},
            None,
            BrowserSessionConfigurationError,
            id="ambiguous-antidetect",
        ),
        pytest.param(
            {
                "profile_data": BrowserProfile(headers={"user_agent": "profile-agent"}),
                "antidetect": AntidetectConfig(user_agent="plan-agent"),
            },
            None,
            BrowserSessionConfigurationError,
            id="profile-user-agent-conflict",
        ),
        pytest.param(
            {"mode": "launch", "endpoint": "http://127.0.0.1:9222"},
            None,
            BrowserSessionConfigurationError,
            id="launch-endpoint",
        ),
        pytest.param(
            {"mode": "launch", "driver": object()},
            None,
            BrowserSessionConfigurationError,
            id="launch-driver",
        ),
        pytest.param(
            {"mode": "auto", "driver": object()},
            None,
            BrowserSessionConfigurationError,
            id="unsupported-provider-driver",
        ),
        pytest.param(
            {
                "provider": "selenium",
                "mode": "launch",
                "temporary_profile": True,
                "proxy": "http://user:password@proxy.example:8080",
            },
            None,
            BrowserSessionConfigurationError,
            id="selenium-authenticated-proxy",
        ),
        pytest.param(
            {"proxy": "not a proxy"},
            None,
            BrowserSessionConfigurationError,
            id="invalid-proxy",
        ),
    ],
)
async def test_preflight_errors_have_no_side_effects(
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, Any],
    disabled_capability: str | None,
    expected_error: type[Exception],
) -> None:
    adapter = FakeAdapter()
    if disabled_capability is not None:
        adapter.capabilities_override = adapter.capabilities().model_copy(
            update={disabled_capability: False}
        )
    temporary_directories: list[str] = []

    def unexpected_temp_dir(prefix: str) -> Path:
        temporary_directories.append(prefix)
        raise AssertionError("Временный профиль не должен создаваться при ошибке preflight")

    monkeypatch.setattr("browser_stealth.session.core.create_temp_dir", unexpected_temp_dir)
    session = make_session(monkeypatch, adapter, **kwargs)
    events: list[str] = []
    await session.add_observer(partial(record_event, events))

    with pytest.raises(expected_error):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.cleanup_complete is True
    assert events == []
    assert temporary_directories == []
    assert adapter.prepare_calls == 0
    assert adapter.open_calls == 0
    assert "prepare" not in adapter.calls
    assert "open" not in adapter.calls


@pytest.mark.asyncio
async def test_validate_config_failure_has_no_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    original = RuntimeError("password=preflight-secret")
    adapter.fail_validate_config = original
    session = make_session(monkeypatch, adapter, mode="launch", temporary_profile=True)
    events: list[str] = []
    await session.add_observer(partial(record_event, events))

    with pytest.raises(BrowserSessionError) as raised:
        await session.start()

    assert raised.value.__cause__ is original
    assert "preflight-secret" not in str(raised.value)
    assert events == []
    assert adapter.prepare_calls == 0
    assert adapter.open_calls == 0
    assert session.config.profile_dir is None


@pytest.mark.asyncio
async def test_close_timeout_marks_incomplete_cleanup_and_possible_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    adapter.delay_cleanup = True
    session = make_session(monkeypatch, adapter, mode="launch", close_timeout=0.5)
    await session.start()
    closing = asyncio.create_task(session.close())
    await asyncio.wait_for(adapter.cleanup_started.wait(), timeout=1.0)
    await asyncio.wait_for(closing, timeout=2.0)

    status = await session.status()
    assert status.state == "closed"
    assert status.cleanup_complete is False
    assert status.possible_resource_leak is True
    assert status.cleanup_errors
    assert len(status.cleanup_issues) == 1
    issue = status.cleanup_issues[0]
    assert issue.label == "provider"
    assert issue.code == "cleanup_timeout"
    assert issue.error_type == "TimeoutError"
    assert any("возможна утечка" in warning for warning in status.warnings)
    assert adapter.cleanup_started.is_set()
    assert adapter.close_calls == 1
    await session.close()
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_cancelled_close_still_obeys_cleanup_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    adapter.delay_cleanup = True
    session = make_session(monkeypatch, adapter, mode="launch", close_timeout=0.5)
    await session.start()
    closing = asyncio.create_task(session.close())
    await asyncio.wait_for(adapter.cleanup_started.wait(), timeout=1.0)

    closing.cancel()
    await asyncio.wait_for(closing, timeout=2.0)

    status = await session.status()
    assert status.state == "closed"
    assert status.cleanup_complete is False
    assert status.possible_resource_leak is True
    assert status.cleanup_issues[0].code == "cleanup_timeout"
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_cancelled_closing_observer_still_cleans_up_and_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена closing-наблюдателя не пропускает cleanup и terminal state."""
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    events: list[str] = []

    async def observer(event: Any) -> None:
        events.append(event.kind)
        if event.kind == "closing":
            raise asyncio.CancelledError()

    await session.add_observer(observer)
    await session.start()

    with pytest.raises(asyncio.CancelledError):
        await session.close()

    status = await session.status()
    assert status.state == "closed"
    assert status.cleanup_complete is True
    assert status.cleanup_issues == ()
    assert adapter.close_calls == 1
    assert events[-2:] == ["closing", "closed"]


@pytest.mark.asyncio
async def test_locked_launch_profile_is_rejected_before_opening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Locked profile не создаёт временных ресурсов и не эмитит opening."""
    profile = tmp_path / "locked-profile"
    profile.mkdir()
    monkeypatch.setattr(session_core, "is_profile_locked", lambda _path: True)
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch", profile_dir=profile)
    events: list[str] = []
    await session.add_observer(partial(record_event, events))

    with pytest.raises(BrowserSessionConfigurationError, match="заблокирован"):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert events == []
    assert adapter.prepare_calls == 0
    assert adapter.open_calls == 0
    assert profile.is_dir()


@pytest.mark.asyncio
async def test_session_url_diagnostics_drop_all_query_strings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """URL в событиях, результате и status не содержит query даже safe=yes."""
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    events: list[Any] = []

    async def observer(event: Any) -> None:
        events.append(event)

    await session.add_observer(observer)
    await session.start()
    url = "https://example.com/path?safe=yes&token=query-sentinel#fragment"

    result = await session.goto(url)

    assert result.requested_url == "https://example.com/path"
    assert result.final_url == "https://example.com/path"
    assert (await session.status()).current_url == "https://example.com/path"
    assert [event.url for event in events if event.kind == "navigation_succeeded"] == [
        "https://example.com/path"
    ]
    endpoint = CDPEndpoint(
        host="127.0.0.1",
        port=9222,
        websocket_url="wss://example.com/devtools?token=endpoint-sentinel",
    )
    safe_endpoint = BrowserSession._safe_endpoint(endpoint)
    assert safe_endpoint is not None
    assert safe_endpoint.websocket_url == "wss://example.com/devtools"
    await session.close()


@pytest.mark.asyncio
async def test_refresh_updates_safe_url_and_browser_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Успешный refresh обновляет snapshot, а не только health."""

    async def describe(_lease: AdapterLease) -> ProviderSnapshot:
        return ProviderSnapshot(
            connected=True,
            current_url="https://example.com/current?safe=yes&token=refresh-sentinel",
            browser_name="UpdatedBrowser",
            browser_version="2.0",
        )

    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch")
    await session.start()
    monkeypatch.setattr(adapter, "describe", describe)

    status = await session.refresh()

    assert status.current_url == "https://example.com/current"
    assert status.browser_name == "UpdatedBrowser"
    assert status.browser_version == "2.0"
    assert status.health == "connected"
    assert adapter.open_calls == 1
    await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "field", "invalid_value"),
    [
        ("launch", "browser_process", False),
        ("attach", "browser_process", True),
        ("launch", "transport", False),
    ],
)
async def test_lease_ownership_mismatch_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    field: str,
    invalid_value: bool,
) -> None:
    adapter = FakeAdapter()
    adapter.ownership_override = lambda ownership: ownership.model_copy(
        update={field: invalid_value}
    )
    session = make_session(monkeypatch, adapter, mode=mode)

    with pytest.raises(BrowserSessionError, match=field) as raised:
        await session.start()

    assert raised.value.code == "provider_contract_violation"
    status = await session.status()
    assert status.state == "failed"
    assert status.cleanup_complete is True
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_failed_session_cannot_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = FakeAdapter()
    adapter.fail_open = RuntimeError("startup-secret")
    session = make_session(monkeypatch, adapter, mode="launch")

    with pytest.raises(BrowserSessionError):
        await session.start()
    with pytest.raises(BrowserSessionClosedError):
        await session.start()

    assert adapter.open_calls == 1
    assert adapter.prepare_calls == 1
    assert (await session.status()).state == "failed"


@pytest.mark.asyncio
async def test_startup_rollback_obeys_cleanup_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeAdapter()
    adapter.delay_cleanup = True

    async def fail_describe(_lease: AdapterLease) -> ProviderSnapshot:
        raise RuntimeError("describe-secret")

    monkeypatch.setattr(adapter, "describe", fail_describe)
    session = make_session(monkeypatch, adapter, mode="launch", close_timeout=0.02)

    with pytest.raises(BrowserSessionError):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.cleanup_complete is False
    assert status.possible_resource_leak is True
    assert status.cleanup_issues[0].label == "provider"
    assert status.cleanup_issues[0].code == "cleanup_timeout"
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_temporary_profile_removal_failure_is_cleanup_issue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = tmp_path / "temporary-profile"
    created.mkdir()

    def fail_remove(_path: str | Path, **_kwargs: Any) -> bool:
        raise OSError("locked-profile-secret")

    monkeypatch.setattr(session_core, "create_temp_dir", lambda prefix: created)
    monkeypatch.setattr(session_core, "remove_path", fail_remove)
    adapter = FakeAdapter()
    session = make_session(monkeypatch, adapter, mode="launch", temporary_profile=True)
    await session.start()

    await session.close()

    status = await session.status()
    assert status.state == "closed"
    assert status.cleanup_complete is True
    assert status.possible_resource_leak is False
    assert len(status.cleanup_issues) == 1
    issue = status.cleanup_issues[0]
    assert issue.label == "temporary_profile"
    assert issue.code == "cleanup_failed"
    assert created.is_dir()
    assert "locked-profile-secret" not in status.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "expected_operation"),
    [
        ("prepare", "launch"),
        ("describe", "refresh"),
        ("goto", "navigation"),
        ("new_page", "new_page"),
        ("pages", "pages"),
    ],
)
async def test_backend_errors_are_translated_once_at_adapter_boundary(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    expected_operation: str,
) -> None:
    adapter = FakeAdapter()
    original = RuntimeError(f"token={operation}-backend-secret")

    async def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise original

    monkeypatch.setattr(adapter, operation, fail)
    session = make_session(monkeypatch, adapter, mode="launch")

    with pytest.raises(BrowserSessionError) as raised:
        if operation in {"prepare", "describe"}:
            await session.start()
        else:
            await session.start()
            operation_call = getattr(session, operation)
            if operation == "goto":
                await operation_call("https://example.com")
            else:
                await operation_call()

    assert raised.value.__cause__ is original
    assert raised.value.operation == expected_operation
    assert raised.value.cause is not None
    assert raised.value.cause.error_type == "RuntimeError"
    assert f"{operation}-backend-secret" not in str(raised.value)
    assert f"{operation}-backend-secret" not in (await session.status()).model_dump_json()
    await session.close()
