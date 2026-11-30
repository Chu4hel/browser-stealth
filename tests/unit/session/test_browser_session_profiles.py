"""Unit-тесты применения переносимых профилей и антидетекта в BrowserSession."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

import pytest

import browser_stealth.session.core as session_core
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.exceptions import (
    BrowserSessionAntidetectError,
    BrowserSessionError,
    BrowserSessionProfileError,
)
from browser_stealth.fingerprint.models import FingerprintProfile
from browser_stealth.launchers._cdp_discovery import CDPEndpoint
from browser_stealth.profiles.models import (
    BrowserProfile,
    CookieData,
    ProfileApplicationItem,
    ProfileApplicationReport,
    _ProfileApplicationError,
)
from browser_stealth.session import BrowserSession
from browser_stealth.session.models import (
    BrowserSessionConfig,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ProxyStatus,
    ResourceOwnership,
)
from browser_stealth.session.protocol import AdapterLease, ProviderSnapshot, SessionOpenRequest


class FakeProfileAdapter:
    """Адаптер с управляемыми отчётами профиля и антидетекта."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.open_calls = 0
        self.prepare_calls = 0
        self.close_calls = 0
        self.requests: list[SessionOpenRequest] = []
        self.plans: list[AntidetectPlan] = []
        self.profile_calls: list[tuple[BrowserProfile, bool]] = []
        self.fail_profile: BaseException | None = None
        self.fail_antidetect: BaseException | None = None
        self.antidetect_report = AntidetectApplyReport(
            state="applied",
            applied=("init_script",),
        )
        self.profile_report = ProfileApplicationReport(
            provider="nodriver",
            items=(
                ProfileApplicationItem(category="cookies", status="applied"),
                ProfileApplicationItem(category="local_storage", status="applied"),
                ProfileApplicationItem(category="session_storage", status="skipped"),
                ProfileApplicationItem(category="indexed_db", status="skipped"),
                ProfileApplicationItem(category="headers", status="skipped"),
            ),
            warnings=("Часть данных профиля не поддерживается",),
        )

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            launch=True,
            attach=True,
            cdp=True,
            persistent_profile=True,
            launch_proxy=True,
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
        return None

    async def prepare(
        self,
        config: BrowserSessionConfig,
        proxy: Any,
    ) -> SessionOpenRequest:
        self.prepare_calls += 1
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

        async def cleanup() -> None:
            self.close_calls += 1
            self.calls.append("provider_close")

        return AdapterLease(
            native=object(),
            context=object(),
            ownership=request.ownership_intent,
            endpoint=request.endpoint,
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: Any) -> None:
        return None

    async def install_observer(self, lease: AdapterLease, observer: Any) -> None:
        return None

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        return NavigationResult(requested_url=request.url, final_url=request.url)

    async def new_page(self, lease: AdapterLease) -> object:
        return object()

    async def pages(self, lease: AdapterLease) -> tuple[object, ...]:
        return ()

    async def apply_profile(
        self,
        lease: AdapterLease,
        profile: BrowserProfile,
        *,
        strict: bool,
    ) -> ProfileApplicationReport:
        self.calls.append("apply_profile")
        self.profile_calls.append((profile, strict))
        if self.fail_profile is not None:
            raise self.fail_profile
        return self.profile_report

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
    ) -> AntidetectApplyReport:
        self.calls.append("apply_antidetect")
        self.plans.append(plan)
        if self.fail_antidetect is not None:
            raise self.fail_antidetect
        return self.antidetect_report

    async def check_connection(self, lease: AdapterLease) -> bool:
        return True

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        self.calls.append("describe")
        return ProviderSnapshot(current_url="about:blank")

    async def close(self, lease: AdapterLease) -> None:
        await lease.cleanup()


def sample_profile() -> BrowserProfile:
    """Создаёт профиль с секретным cookie для проверки безопасных отчётов."""
    return BrowserProfile(
        cookies=[
            CookieData(
                name="session",
                value="profile-cookie-secret",
                domain=".example.com",
            )
        ],
        storage={
            "local_storage": {"https://example.com": {"theme": "dark"}},
            "session_storage": {"https://example.com": {"step": "checkout"}},
            "indexed_db": {"https://example.com": {"cart": "42"}},
        },
        headers={"accept_language": "ru-RU"},
    )


def make_profile_session(
    monkeypatch: pytest.MonkeyPatch,
    adapter: FakeProfileAdapter,
    **kwargs: Any,
) -> BrowserSession:
    monkeypatch.setattr("browser_stealth.session.core.get_adapter", lambda _provider: adapter)
    return BrowserSession.open(**kwargs)


async def record_event(events: list[str], event: Any) -> None:
    """Записывает тип lifecycle-события асинхронным наблюдателем."""
    events.append(event.kind)


@pytest.mark.asyncio
async def test_startup_applies_antidetect_then_profile_and_exposes_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    profile = sample_profile()
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        antidetect=AntidetectConfig(locale="ru-RU"),
        profile_data=profile,
    )
    events: list[str] = []
    await session.add_observer(partial(record_event, events))

    await session.start()

    status = await session.status()
    assert status.state == "ready"
    assert adapter.calls == [
        "prepare",
        "open",
        "apply_antidetect",
        "apply_profile",
        "describe",
    ]
    assert events == ["opening", "ready"]
    assert adapter.profile_calls == [(profile, True)]
    assert adapter.plans[0].config.locale == "ru-RU"
    assert status.antidetect_report is adapter.antidetect_report
    assert status.profile_report is adapter.profile_report
    assert [item.category for item in status.profile_report.applied] == [
        "cookies",
        "local_storage",
    ]
    assert [item.category for item in status.profile_report.skipped] == [
        "session_storage",
        "indexed_db",
        "headers",
    ]
    assert "profile-cookie-secret" not in status.model_dump_json()
    await session.close()
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_fingerprint_plan_is_built_before_prepare_and_passed_to_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    fingerprint = FingerprintProfile(
        locale="ru-RU",
        user_agent="fingerprint-agent-sentinel",
    )
    original_builder = session_core.build_antidetect_plan

    def build_before_prepare(**kwargs: Any) -> AntidetectPlan:
        assert adapter.prepare_calls == 0
        return original_builder(**kwargs)

    monkeypatch.setattr(session_core, "build_antidetect_plan", build_before_prepare)
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        fingerprint=fingerprint,
    )

    await session.start()

    request = adapter.requests[0]
    plan = adapter.plans[0]
    assert adapter.prepare_calls == 1
    assert plan.source == "fingerprint"
    assert plan.config == fingerprint.to_antidetect_config()
    assert request.config.antidetect == plan.config
    assert request.antidetect_plan is plan
    assert adapter.calls == ["prepare", "open", "apply_antidetect", "describe"]
    await session.close()


@pytest.mark.asyncio
async def test_failed_antidetect_report_rolls_back_and_is_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    report = AntidetectApplyReport(
        state="failed",
        failed=("init_script",),
        reason="Не удалось установить init script",
    )
    adapter.antidetect_report = report
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        antidetect=AntidetectConfig(),
        profile_data=sample_profile(),
    )
    events: list[str] = []
    await session.add_observer(partial(record_event, events))

    with pytest.raises(BrowserSessionAntidetectError, match="init script"):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.last_error_type == "BrowserSessionAntidetectError"
    assert status.antidetect_report == report
    assert status.profile_report is None
    assert status.cleanup_complete is True
    assert events == ["opening"]
    assert adapter.profile_calls == []
    assert "apply_profile" not in adapter.calls
    assert "describe" not in adapter.calls
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_failed_profile_report_rolls_back_and_is_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    report = ProfileApplicationReport(
        provider="nodriver",
        items=(
            ProfileApplicationItem(category="cookies", status="applied"),
            ProfileApplicationItem(
                category="local_storage",
                status="failed",
                reason="Хранилище недоступно",
            ),
        ),
    )
    adapter.profile_report = report
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        profile_data=sample_profile(),
    )
    events: list[str] = []
    await session.add_observer(partial(record_event, events))

    with pytest.raises(BrowserSessionProfileError, match="данные профиля"):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.last_error_type == "BrowserSessionProfileError"
    assert status.antidetect_report is adapter.antidetect_report
    assert status.profile_report == report
    assert status.cleanup_complete is True
    assert events == ["opening"]
    assert "describe" not in adapter.calls
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_profile_backend_error_is_safe_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    original = RuntimeError("password=profile-secret value=profile-cookie-secret")
    adapter.fail_profile = original
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        profile_data=sample_profile(),
    )

    with pytest.raises(BrowserSessionProfileError) as raised:
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.last_error_type == "BrowserSessionProfileError"
    assert status.last_error is not None
    assert status.last_error.operation == "profile_data"
    assert status.profile_report is None
    assert status.cleanup_complete is True
    assert raised.value.cause is not None
    assert raised.value.cause.operation == "profile_data"
    assert "profile-secret" not in str(raised.value)
    assert "profile-cookie-secret" not in status.model_dump_json()
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_antidetect_backend_error_rolls_back_without_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    adapter.fail_antidetect = RuntimeError("token=antidetect-secret")
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        antidetect=AntidetectConfig(),
    )

    with pytest.raises(BrowserSessionError) as raised:
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.last_error is not None
    assert status.last_error.operation == "antidetect"
    assert status.antidetect_report is None
    assert "antidetect-secret" not in str(raised.value)
    assert adapter.open_calls == 1
    assert adapter.prepare_calls == 1
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_attached_session_skips_profile_and_antidetect_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="attach",
        antidetect=AntidetectConfig(locale="ru-RU"),
        profile_data=sample_profile(),
    )

    await session.start()

    status = await session.status()
    assert status.state == "ready"
    assert status.connection_mode == "attach"
    assert status.antidetect_report is not None
    assert status.antidetect_report.state == "skipped"
    assert status.antidetect_report.skipped == ("antidetect",)
    assert status.profile_report is not None
    assert status.profile_report.items
    assert all(item.status == "skipped" for item in status.profile_report.items)
    assert {item.category for item in status.profile_report.items} == {
        "cookies",
        "local_storage",
        "session_storage",
        "indexed_db",
        "headers",
        "user_agent",
    }
    assert adapter.plans == []
    assert adapter.profile_calls == []
    assert "apply_antidetect" not in adapter.calls
    assert "apply_profile" not in adapter.calls
    await session.detach()
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_attached_session_applies_profile_and_antidetect_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeProfileAdapter()
    profile = sample_profile()
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="attach",
        configure_attached=True,
        antidetect=AntidetectConfig(locale="ru-RU"),
        profile_data=profile,
    )

    await session.start()

    status = await session.status()
    assert status.state == "ready"
    assert status.antidetect_report is adapter.antidetect_report
    assert status.profile_report is adapter.profile_report
    assert len(adapter.plans) == 1
    assert adapter.profile_calls == [(profile, True)]
    assert adapter.calls.index("apply_antidetect") < adapter.calls.index("apply_profile")
    await session.close()
    assert adapter.close_calls == 1


@pytest.mark.asyncio
async def test_profile_failure_deletes_temporary_profile_during_rollback(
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

    monkeypatch.setattr(session_core, "create_temp_dir", lambda prefix: created)
    monkeypatch.setattr(session_core, "remove_path", record_remove)
    adapter = FakeProfileAdapter()
    adapter.profile_report = ProfileApplicationReport(
        provider="nodriver",
        items=(
            ProfileApplicationItem(
                category="cookies",
                status="failed",
                reason="Cookie недоступны",
            ),
        ),
    )
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        temporary_profile=True,
        profile_data=sample_profile(),
    )

    with pytest.raises(BrowserSessionProfileError):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert adapter.requests[0].ownership_intent.profile_directory is True
    assert adapter.close_calls == 1
    assert removals == [(created, {"on_locked": "raise"})]
    assert not created.exists()


@pytest.mark.asyncio
async def test_strict_profile_exception_retains_failed_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Strict-ошибка адаптера сохраняет applied/skipped/failed в terminal status."""
    report = ProfileApplicationReport(
        provider="nodriver",
        items=(
            ProfileApplicationItem(category="cookies", status="applied"),
            ProfileApplicationItem(
                category="user_agent",
                status="failed",
                reason="User-Agent недоступен",
            ),
            ProfileApplicationItem(
                category="local_storage",
                status="skipped",
                reason="Применение прервано после ошибки",
            ),
        ),
    )
    adapter = FakeProfileAdapter()
    adapter.fail_profile = _ProfileApplicationError(
        "Не удалось применить User-Agent",
        report=report,
    )
    session = make_profile_session(
        monkeypatch,
        adapter,
        mode="launch",
        profile_data=sample_profile(),
    )

    with pytest.raises(BrowserSessionProfileError):
        await session.start()

    status = await session.status()
    assert status.state == "failed"
    assert status.profile_report is report
    assert [item.category for item in status.profile_report.failed] == ["user_agent"]
    assert status.cleanup_complete is True
    assert adapter.close_calls == 1
