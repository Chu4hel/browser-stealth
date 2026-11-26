"""Unit-тесты lifecycle core BrowserSession."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from browser_stealth.exceptions import (
    BrowserSessionClosedError,
    BrowserSessionError,
    NavigationDeniedError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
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
        self.close_calls = 0
        self.fail_open: BaseException | None = None
        self.cleanup_started = asyncio.Event()
        self.cleanup_release = asyncio.Event()
        self.delay_cleanup = False

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            launch=True,
            attach=True,
            cdp=True,
            route_interception="top_level",
            wait_modes=("load",),
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        return None

    async def prepare(
        self,
        config: BrowserSessionConfig,
        proxy: Any,
    ) -> SessionOpenRequest:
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
            ),
            endpoint=endpoint,
            proxy_status=ProxyStatus(source="inherited" if mode == "attach" else "none"),
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        self.open_calls += 1
        self.calls.append("open")
        if self.fail_open is not None:
            raise self.fail_open

        async def cleanup() -> None:
            self.close_calls += 1
            self.calls.append("provider_close")
            if self.delay_cleanup:
                self.cleanup_started.set()
                await self.cleanup_release.wait()

        return AdapterLease(
            native=object(),
            ownership=request.ownership_intent,
            endpoint=request.endpoint,
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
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
        return ProviderSnapshot(current_url="about:blank")

    async def close(self, lease: AdapterLease) -> None:
        await lease.cleanup()


def make_session(
    monkeypatch: pytest.MonkeyPatch, adapter: FakeAdapter, **kwargs: Any
) -> BrowserSession:
    monkeypatch.setattr("browser_stealth.session.core.get_adapter", lambda _provider: adapter)
    return BrowserSession.open(**kwargs)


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

    with pytest.raises(RuntimeError, match="startup failed"):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.last_error_type == "RuntimeError"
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
    assert (await session.status()).state == "closed"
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
    assert (await session.status()).cleanup_errors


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
