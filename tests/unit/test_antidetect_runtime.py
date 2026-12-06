"""Unit-проверки runtime-строк antidetect и мостов браузерных cookies в TLS-клиенты."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chutils.http.tls_client import TLSAsyncClient, TLSSession

from browser_stealth.antidetect import _get_antidetect_js
from browser_stealth.testing.server import LocalTestServer


def test_antidetect_worker_and_stack_cloaking_script() -> None:
    """Сгенерированный JS содержит защиту воркеров, V8-стеков и runtime-поверхности."""
    js = _get_antidetect_js(
        webgl_vendor="CustomVendor",
        webgl_renderer="CustomRenderer",
        hardware_concurrency=12,
        device_memory=16,
    )

    # 1. Проверяем перехват Worker и SharedWorker
    assert "OriginalWorker = window.Worker" in js
    assert "OriginalSharedWorker = window.SharedWorker" in js
    assert "workerPreamble" in js
    assert "navigator.webdriver" in js

    # 2. Проверяем изоляцию V8 Error stack traces в makeNative
    assert "Error.captureStackTrace" in js
    assert "makeNative" in js

    # 3. Проверяем подмену параметров "на лету"
    assert "CustomVendor" in js
    assert "CustomRenderer" in js
    assert "12" in js
    assert "16" in js

    # 4. Проверяем новые слои антидетекта
    assert "window.chrome" in js
    assert "RTCPeerConnection" in js
    assert "getChannelData" in js
    assert "outerHeight" in js
    assert "connection" in js
    assert "getBattery" in js


@pytest.mark.asyncio
async def test_tls_async_client_browser_session_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Мост Playwright-подобной сессии сохраняет cookies и User-Agent в TLSAsyncClient."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    with LocalTestServer() as server:
        protected_url = server.serve_html(
            "/api/data",
            '{"status": "ok", "message": "Access granted with clearance token"}',
            content_type="application/json",
        )

        # 1. Моделируем браузерную сессию (Playwright Page), прошедшую проверку Cloudflare
        mock_context = MagicMock()
        mock_context.cookies = AsyncMock(
            return_value=[
                {
                    "name": "cf_clearance",
                    "value": "e2e_valid_clearance_token_xyz",
                    "domain": "127.0.0.1",
                },
                {
                    "name": "session_id",
                    "value": "e2e_session_999",
                    "domain": "127.0.0.1",
                },
            ]
        )
        mock_page = MagicMock()
        mock_page.context = mock_context
        mock_page.evaluate = AsyncMock(return_value="Mozilla/5.0 E2E-Antidetect-Browser")

        # 2. Инициализируем TLSAsyncClient из браузерной сессии
        client = await TLSAsyncClient.from_browser_session(
            mock_page,
            impersonate="chrome120",
            fallback_to_standard=True,
        )

        assert client.impersonate == "chrome120"
        assert client.default_headers.get("User-Agent") == "Mozilla/5.0 E2E-Antidetect-Browser"
        assert "cf_clearance=e2e_valid_clearance_token_xyz" in client.default_headers.get(
            "Cookie", ""
        )

        # 3. Выполняем асинхронный HTTP-запрос к защищенному эндпоинту сервера
        async with client:
            resp = await client.get(protected_url)
            assert resp.status_code == 200
            data = resp.json()
            assert isinstance(data, dict)
            assert data.get("status") == "ok"

        # 4. Проверяем журнал запросов сервера
        assert len(server.requests_log) >= 1
        last_req = server.requests_log[-1]
        assert last_req.path == "/api/data"
        assert last_req.headers.get("User-Agent") == "Mozilla/5.0 E2E-Antidetect-Browser"
        cookie_header = last_req.headers.get("Cookie", "")
        assert "cf_clearance=e2e_valid_clearance_token_xyz" in cookie_header


def test_tls_session_browser_session_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Мост Selenium-подобной сессии сохраняет cookies и User-Agent в TLSSession."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    with LocalTestServer() as server:
        protected_url = server.serve_html(
            "/sync/data",
            '{"status": "ok", "source": "selenium_bridge"}',
            content_type="application/json",
        )

        # 1. Моделируем синхронный Selenium WebDriver
        mock_driver = MagicMock()
        del mock_driver.context
        mock_driver.get_cookies.return_value = [
            {"name": "cf_clearance", "value": "sync_e2e_cf_token_123"},
            {"name": "user_auth", "value": "auth_token_456"},
        ]
        mock_driver.execute_script.return_value = "Mozilla/5.0 E2E-SeleniumSync"

        # 2. Инициализируем синхронный TLSSession
        session = TLSSession.from_browser_session(
            mock_driver,
            impersonate="chrome120",
            fallback_to_standard=True,
        )

        assert session.impersonate == "chrome120"
        assert session.default_headers.get("User-Agent") == "Mozilla/5.0 E2E-SeleniumSync"
        assert "cf_clearance=sync_e2e_cf_token_123" in session.default_headers.get("Cookie", "")

        # 3. Выполняем синхронный запрос к серверу
        resp = session.get(protected_url)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, dict)
        assert data.get("source") == "selenium_bridge"

        # 4. Проверяем заголовок на сервере
        last_req = server.requests_log[-1]
        assert last_req.path == "/sync/data"
        assert last_req.headers.get("User-Agent") == "Mozilla/5.0 E2E-SeleniumSync"
        assert "cf_clearance=sync_e2e_cf_token_123" in last_req.headers.get("Cookie", "")


@pytest.mark.asyncio
async def test_apply_antidetect_nodriver_sets_user_agent_metadata() -> None:
    """Регрессия: setUserAgentOverride в nodriver обязан передавать userAgentMetadata, иначе Chromium режет Sec-Ch-Ua*."""
    from browser_stealth.antidetect import apply_antidetect_nodriver

    sent_commands: list[dict[str, object]] = []

    async def fake_send(cmd: object) -> None:
        sent_commands.append(next(cmd))  # type: ignore[arg-type]

    mock_tab = MagicMock()
    mock_tab.send = AsyncMock(side_effect=fake_send)
    mock_tab.evaluate = AsyncMock(return_value=None)

    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/136.0.7103.92 Safari/537.36"
    )
    await apply_antidetect_nodriver(mock_tab, user_agent=ua)

    ua_cmds = [c for c in sent_commands if c.get("method") == "Emulation.setUserAgentOverride"]
    assert len(ua_cmds) == 1
    params = ua_cmds[0]["params"]
    assert isinstance(params, dict)
    assert params["userAgent"] == ua
    assert params["platform"] == "Win32"
    metadata = params.get("userAgentMetadata")
    assert isinstance(metadata, dict), (
        "userAgentMetadata должен передаваться в setUserAgentOverride"
    )
    assert metadata["platform"] == "Windows"
    assert metadata["mobile"] is False
    assert metadata["fullVersion"] == "136.0.7103.92"
    brands = metadata.get("brands") or []
    assert any(b.get("brand") == "Chromium" and b.get("version") == "136" for b in brands)
    full_list = metadata.get("fullVersionList") or []
    assert any(
        b.get("brand") == "Google Chrome" and b.get("version") == "136.0.7103.92" for b in full_list
    )


def test_apply_antidetect_selenium_sets_user_agent_metadata() -> None:
    """Регрессия: setUserAgentOverride в Selenium обязан передавать userAgentMetadata."""
    from browser_stealth.antidetect import apply_antidetect_selenium

    mock_driver = MagicMock()
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/136.0.7103.92 Safari/537.36"
    )
    apply_antidetect_selenium(mock_driver, user_agent=ua)

    cdp_calls = [
        call.args
        for call in mock_driver.execute_cdp_cmd.call_args_list
        if call.args and call.args[0] == "Emulation.setUserAgentOverride"
    ]
    assert len(cdp_calls) == 1
    payload = cdp_calls[0][1]
    assert payload["userAgent"] == ua
    assert payload["platform"] == "Win32"
    metadata = payload.get("userAgentMetadata")
    assert isinstance(metadata, dict)
    assert metadata["platform"] == "Windows"
    assert metadata["fullVersion"] == "136.0.7103.92"
    assert any(b["brand"] == "Chromium" and b["version"] == "136" for b in metadata["brands"])


def test_antidetect_stealth_minimal_skips_core_hooks() -> None:
    """В stealth_minimal=True отключаются агрессивные core-хуки (toString Proxy, Worker, iframe)."""
    js = _get_antidetect_js(
        hardware_concurrency=10,
        device_memory=16,
        stealth_minimal=True,
        session_seed="minimal-check",
    )
    assert "patchedToString" not in js
    assert "PatchedWorker" not in js
    assert "HTMLIFrameElement" not in js
    assert "hardwareConcurrency" in js
    assert "deviceMemory" in js
    assert "10" in js
    assert "16" in js


@pytest.mark.asyncio
async def test_profile_adapters_set_user_agent_metadata() -> None:
    """Регрессия: адаптеры профилей nodriver и selenium передают userAgentMetadata."""
    from browser_stealth.profiles.adapters.nodriver import import_nodriver_profile
    from browser_stealth.profiles.adapters.selenium import import_selenium_profile
    from browser_stealth.profiles.models import BrowserProfile, HeaderData

    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    )
    profile = BrowserProfile(headers=HeaderData(user_agent=ua))

    mock_tab = MagicMock()
    mock_tab.send = AsyncMock()
    await import_nodriver_profile(mock_tab, profile)
    ua_calls_nd = [
        c.args
        for c in mock_tab.send.call_args_list
        if c.args and c.args[0] == "Network.setUserAgentOverride"
    ]
    assert len(ua_calls_nd) == 1
    assert ua_calls_nd[0][1]["userAgent"] == ua
    assert ua_calls_nd[0][1]["platform"] == "Win32"
    assert isinstance(ua_calls_nd[0][1].get("userAgentMetadata"), dict)

    mock_driver = MagicMock()
    import_selenium_profile(mock_driver, profile)
    ua_calls_sel = [
        c.args
        for c in mock_driver.execute_cdp_cmd.call_args_list
        if c.args and c.args[0] == "Network.setUserAgentOverride"
    ]
    assert len(ua_calls_sel) == 1
    assert ua_calls_sel[0][1]["userAgent"] == ua
    assert isinstance(ua_calls_sel[0][1].get("userAgentMetadata"), dict)
