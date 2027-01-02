"""Регрессионные тесты исправлений код-ревью launchers/session/bidi."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.bidi._events import BiDiEventBus
from browser_stealth.exceptions import BrowserSessionProfileError, ProfileLeaseLostError
from browser_stealth.launchers import _cdp_startup
from browser_stealth.launchers._browser_paths import resolve_profile_dir
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager
from browser_stealth.launchers.nodriver import _close_browser, launch_nodriver, nodriver_session
from browser_stealth.session import _helpers
from browser_stealth.session._providers.playwright import PlaywrightAdapter
from browser_stealth.session._providers.selenium import SeleniumAdapter
from browser_stealth.session.models import (
    BrowserSessionConfig,
    NavigationRequest,
    ProxyStatus,
    ResourceOwnership,
)
from browser_stealth.session.protocol import AdapterLease, SessionOpenRequest


def _playwright_request(
    *,
    provider_options: dict[str, object] | None = None,
    headless: bool | None = None,
) -> SessionOpenRequest:
    """Создаёт запрос на owned launch Playwright."""
    config = BrowserSessionConfig(
        provider="playwright",
        mode="launch",
        headless=headless,
        provider_options=provider_options or {},
    )
    return SessionOpenRequest(
        config=config,
        connection_mode="launch",
        ownership_intent=ResourceOwnership(browser_process=True),
        proxy_status=ProxyStatus(source="none"),
    )


def test_resolve_profile_dir_creates_local_directory(tmp_path: Path) -> None:
    """create=True создаёт и обычный локальный каталог профиля."""
    profile = tmp_path / "new" / "profile"
    assert not profile.exists()

    result = resolve_profile_dir(profile)

    assert result == profile.resolve()
    assert result.is_dir()

    skipped = tmp_path / "not-created" / "profile"
    resolve_profile_dir(skipped, create=False)
    assert not skipped.exists()


@pytest.mark.asyncio
async def test_chromium_manager_rejects_locked_profile(tmp_path: Path) -> None:
    """Заблокированный профиль не санитизируется и не запускает второй Chromium."""
    manager = ChromiumProcessManager()
    profile = tmp_path / "locked"
    profile.mkdir()

    with (
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
        patch("browser_stealth.launchers._chromium_manager.is_profile_locked", return_value=True),
        patch(
            "browser_stealth.launchers._chromium_manager._sanitize_profile_state"
        ) as sanitize_mock,
        patch("nodriver.start", new=AsyncMock()) as start_mock,
    ):
        with pytest.raises(RuntimeError, match="заблокирован"):
            await manager.launch(profile_path=profile, headless=True)

    sanitize_mock.assert_not_called()
    start_mock.assert_not_called()


@pytest.mark.asyncio
async def test_chromium_manager_launch_failure_stops_pending_browser(tmp_path: Path) -> None:
    """При ошибке uc.start незавершённый экземпляр браузера закрывается."""
    manager = ChromiumProcessManager()
    profile = tmp_path / "profile"
    pending = MagicMock()
    pending.info = None
    pending._process = MagicMock(pid=777)

    uc = MagicMock()
    uc.start = AsyncMock(side_effect=RuntimeError("start-failed"))
    uc.util.get_registered_instances.side_effect = [set(), {pending}]

    with (
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
        patch("browser_stealth.launchers.nodriver._get_nodriver_module", return_value=uc),
        patch("browser_stealth.launchers._chromium_manager._sanitize_profile_state"),
        patch(
            "browser_stealth.launchers._chromium_manager.close_nodriver_browser",
            new=AsyncMock(),
        ) as close_mock,
    ):
        with pytest.raises(RuntimeError, match="start-failed"):
            await manager.launch(profile_path=profile, headless=True)

    close_mock.assert_awaited_once()
    assert close_mock.await_args.args[0] is pending


@pytest.mark.asyncio
async def test_chromium_manager_stop_force_kills_on_stop_failure() -> None:
    """При ошибке stop() процесс принудительно завершается."""
    manager = ChromiumProcessManager()
    proc = MagicMock(spec=subprocess.Popen)
    proc.pid = 424242
    proc.poll.return_value = None

    browser = SimpleNamespace(
        aclose=AsyncMock(),
        stop=MagicMock(side_effect=RuntimeError("stop-failed")),
        _process=proc,
    )

    with patch(
        "browser_stealth.launchers._chromium_manager.force_kill_process",
        new=AsyncMock(),
    ) as kill_mock:
        await manager.stop(browser=browser)

    kill_mock.assert_awaited_once_with(proc, 424242)


@pytest.mark.asyncio
async def test_await_cdp_ready_kills_process_when_attach_fails() -> None:
    """Сбой attach/update_targets завершает процесс Chromium и не светит секреты."""
    kill_mock = MagicMock()
    proc = SimpleNamespace(
        returncode=None,
        kill=kill_mock,
        wait=AsyncMock(),
        stderr=SimpleNamespace(read=AsyncMock(return_value=b"token=stderr-secret")),
    )
    browser = SimpleNamespace(
        _http=SimpleNamespace(
            get=AsyncMock(return_value={"webSocketDebuggerUrl": "ws://127.0.0.1/devtools"})
        ),
        _process=proc,
        info=None,
        websocket_url=None,
        attach=AsyncMock(side_effect=RuntimeError("password=attach-secret")),
        update_targets=AsyncMock(),
    )
    uc = SimpleNamespace(
        ContraDict=lambda value, silent=True: SimpleNamespace(
            webSocketDebuggerUrl=value["webSocketDebuggerUrl"]
        )
    )

    with pytest.raises(RuntimeError) as exc_info:
        await _cdp_startup.await_cdp_ready(uc, browser, timeout=1.0)

    kill_mock.assert_called_once()
    message = str(exc_info.value)
    assert "attach-secret" not in message
    assert "stderr-secret" not in message


@pytest.mark.asyncio
async def test_await_cdp_ready_sanitizes_stderr_on_crash() -> None:
    """stderr Chromium редактируется перед попаданием в текст ошибки."""
    proc = SimpleNamespace(
        returncode=1,
        stderr=SimpleNamespace(
            read=AsyncMock(return_value=b"proxy proxy-use=user password=crash-secret")
        ),
    )
    browser = SimpleNamespace(
        _http=SimpleNamespace(get=AsyncMock(side_effect=OSError("closed"))),
        _process=proc,
        info=None,
        websocket_url=None,
        attach=AsyncMock(),
        update_targets=AsyncMock(),
    )
    uc = SimpleNamespace(ContraDict=lambda value, silent=True: SimpleNamespace())

    with pytest.raises(RuntimeError) as exc_info:
        await _cdp_startup.await_cdp_ready(uc, browser, timeout=0.1)

    assert "crash-secret" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_playwright_provider_options_cannot_override_safe_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider_options не может подменить args/headless/ignore_default_args."""
    import playwright.async_api as playwright_api

    page = MagicMock()
    page.url = "about:blank"
    context = MagicMock(pages=[page])
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = MagicMock()
    browser.new_context = AsyncMock(return_value=context)
    browser.close = AsyncMock()
    playwright = MagicMock()
    playwright.stop = AsyncMock()
    playwright.chromium.launch = AsyncMock(return_value=browser)
    playwright.chromium.launch_persistent_context = AsyncMock()
    manager = MagicMock()
    manager.start = AsyncMock(return_value=playwright)
    monkeypatch.setattr(playwright_api, "async_playwright", lambda: manager)

    adapter = PlaywrightAdapter()
    request = _playwright_request(
        headless=None,
        provider_options={
            "args": ["--enable-automation"],
            "headless": False,
            "ignore_default_args": [],
            "executable_path": "/evil-chrome",
            "proxy": {"server": "http://evil:8080"},
            "channel": "chrome",
        },
    )
    lease = await adapter.open(request)
    await adapter.close(lease)

    launch_kwargs = playwright.chromium.launch.await_args.kwargs
    assert launch_kwargs["headless"] is True
    assert "--enable-automation" not in launch_kwargs["args"]
    assert launch_kwargs["ignore_default_args"] == ["--enable-automation"]
    assert launch_kwargs["channel"] == "chrome"
    assert (
        "executable_path" not in launch_kwargs or launch_kwargs["executable_path"] != "/evil-chrome"
    )
    assert "proxy" not in launch_kwargs


@pytest.mark.asyncio
async def test_playwright_route_guard_error_aborts_request() -> None:
    """Ошибка guard не подвешивает запрос: он прерывается через route.abort."""
    handlers: list[Any] = []

    async def fake_route(_pattern: str, handler: Any) -> None:
        handlers.append(handler)

    context = SimpleNamespace(route=fake_route, unroute=MagicMock())
    adapter = PlaywrightAdapter()

    async def guard(_request: NavigationRequest) -> Any:
        raise RuntimeError("guard-failed")

    lease = AdapterLease(native=context, context=context)
    await adapter.install_route_guard(lease, guard)  # type: ignore[arg-type]

    route = MagicMock()
    route.request = SimpleNamespace(
        url="https://example.com",
        method="GET",
        resource_type="document",
    )
    route.abort = AsyncMock()
    route.continue_ = AsyncMock()

    await handlers[0](route)

    route.abort.assert_awaited_once()
    route.continue_.assert_not_called()


@pytest.mark.asyncio
async def test_selenium_goto_honors_timeout_and_wait_none() -> None:
    """Selenium goto применяет timeout и временно снимает ожидание загрузки."""
    driver = MagicMock()
    driver.current_url = "https://example.com/final"
    worker = MagicMock()
    worker.run = AsyncMock(side_effect=lambda function: function())
    lease = AdapterLease(
        native=driver,
        provider_state={"worker": worker, "page_load_strategy": "normal"},
    )
    adapter = SeleniumAdapter()

    result = await adapter.goto(
        lease,
        NavigationRequest(url="https://example.com", wait_until="none", timeout=7.5),
    )

    driver.set_page_load_timeout.assert_called_once_with(7.5)
    assert driver.set_page_load_strategy.call_args_list[0].args == ("none",)
    assert driver.set_page_load_strategy.call_args_list[-1].args == ("normal",)
    driver.get.assert_called_once_with("https://example.com")
    assert result.final_url == "https://example.com/final"


def test_selenium_build_options_honors_headless() -> None:
    """config.headless=True добавляет headless-флаг Chrome."""

    class FakeOptions:
        def __init__(self) -> None:
            self.arguments: list[str] = []

        def add_argument(self, argument: str) -> None:
            self.arguments.append(argument)

    fake_webdriver = SimpleNamespace(ChromeOptions=FakeOptions)
    request = SimpleNamespace(
        config=BrowserSessionConfig(provider="selenium", mode="launch", headless=True),
        proxy=None,
    )

    with patch(
        "browser_stealth.session._providers.selenium.discover_browser_executable",
        return_value=None,
    ):
        options = SeleniumAdapter._build_options(fake_webdriver, request)  # type: ignore[arg-type]

    assert "--headless=new" in options.arguments


@pytest.mark.asyncio
async def test_ensure_profile_lease_uses_operation_and_wraps_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ошибка проверки lease переводится в безопасную доменную с нужной операцией."""
    ref = SimpleNamespace(
        registry_db_path="registry.db",
        profile_id="profile-1",
        lease_token="token-1",
        fencing_token=1,
    )
    close_fn = AsyncMock()

    def broken_verify(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("password=lease-secret")

    monkeypatch.setattr(_helpers, "verify_lease_active_sync", broken_verify)

    with pytest.raises(BrowserSessionProfileError) as exc_info:
        await _helpers.ensure_profile_lease_active(
            ref,  # type: ignore[arg-type]
            state="ready",
            close_on_loss=False,
            close_fn=close_fn,
            operation="navigation",
        )

    error = exc_info.value
    assert error.operation == "navigation"
    assert error.cause is not None
    assert error.cause.operation == "navigation"
    assert "lease-secret" not in str(error)
    close_fn.assert_not_awaited()

    monkeypatch.setattr(_helpers, "verify_lease_active_sync", lambda *_a, **_k: False)
    with pytest.raises(ProfileLeaseLostError) as lost_info:
        await _helpers.ensure_profile_lease_active(
            ref,  # type: ignore[arg-type]
            state="ready",
            close_on_loss=False,
            close_fn=close_fn,
            operation="navigation",
        )
    assert lost_info.value.operation == "navigation"


@pytest.mark.asyncio
async def test_nodriver_session_unregisters_lifecycle_cleanup() -> None:
    """Штатное закрытие снимает callback из глобального lifecycle-реестра."""
    registered: list[Any] = []
    mock_uc = MagicMock()
    mock_browser = MagicMock()
    mock_browser.main_tab = MagicMock()
    mock_browser.stop = AsyncMock()
    mock_browser.aclose = AsyncMock()
    mock_uc.start = AsyncMock(return_value=mock_browser)

    def fake_register(callback: Any) -> Any:
        registered.append(callback)
        return callback

    with (
        patch("browser_stealth.launchers.nodriver._get_nodriver_module", return_value=mock_uc),
        patch.object(AntidetectConfig, "apply_to_nodriver", new_callable=AsyncMock),
        patch("browser_stealth.launchers.nodriver.register_cleanup", side_effect=fake_register),
        patch("browser_stealth.launchers.nodriver.unregister_cleanup") as unregister_mock,
    ):
        async with nodriver_session(headless=True):
            pass

    assert registered
    unregister_mock.assert_called_once_with(registered[0])


@pytest.mark.asyncio
async def test_launch_nodriver_filters_reserved_browser_args(tmp_path: Path) -> None:
    """Пользователь не может переопределить служебные флаги через browser_args."""
    mock_uc = MagicMock()
    mock_browser = MagicMock()
    mock_browser.main_tab = MagicMock()
    mock_uc.start = AsyncMock(return_value=mock_browser)

    with (
        patch("browser_stealth.launchers.nodriver._get_nodriver_module", return_value=mock_uc),
        patch("browser_stealth.launchers.nodriver.sanitize_profile"),
        patch.object(AntidetectConfig, "apply_to_nodriver", new_callable=AsyncMock),
    ):
        await launch_nodriver(
            user_data_dir=tmp_path,
            proxy="http://1.2.3.4:8080",
            browser_args=[
                "--user-data-dir=/evil",
                "--remote-debugging-port=1",
                "--proxy-server=http://evil:1",
                "--user-agent=evil-agent",
                "--custom-flag=ok",
            ],
        )

    _, kwargs = mock_uc.start.call_args
    args = kwargs["browser_args"]
    assert "--custom-flag=ok" in args
    assert not any(arg.startswith("--user-data-dir") for arg in args)
    assert not any(arg.startswith("--remote-debugging-port") for arg in args)
    assert not any(arg == "--proxy-server=http://evil:1" for arg in args)
    assert any(arg == "--proxy-server=http://1.2.3.4:8080" for arg in args)
    assert not any(arg == "--user-agent=evil-agent" for arg in args)


@pytest.mark.asyncio
async def test_bidi_event_bus_does_not_block_on_slow_handler() -> None:
    """Медленный async-обработчик не блокирует emit и последующие события."""
    bus = BiDiEventBus()
    release = asyncio.Event()
    finished = asyncio.Event()
    order: list[str] = []

    async def slow(_params: dict[str, object]) -> None:
        order.append("slow-start")
        await release.wait()
        order.append("slow-end")
        finished.set()

    def fast(_params: dict[str, object]) -> None:
        order.append("fast")

    bus.on("event", slow)
    bus.on("event", fast)

    await asyncio.wait_for(bus.emit("event", {"x": 1}), timeout=0.2)
    assert "fast" in order
    assert "slow-end" not in order

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1.0)
    assert order[0] == "fast"
    assert order[-2:] == ["slow-start", "slow-end"]


@pytest.mark.asyncio
async def test_close_browser_unregisters_cleanup_callback() -> None:
    """_close_browser снимает callback, даже если браузер закрыт штатно."""
    browser = SimpleNamespace(stop=AsyncMock())

    def callback() -> None:
        return None

    setattr(browser, "_browser_stealth_cleanup_callback", callback)

    with patch("browser_stealth.launchers.nodriver.unregister_cleanup") as unregister_mock:
        await _close_browser(browser, timeout=0.1)

    unregister_mock.assert_called_once_with(callback)
