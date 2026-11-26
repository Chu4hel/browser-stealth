"""E2E-проверки ownership BrowserSession на реальном Chromium."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from browser_stealth import BrowserSession, CDPEndpoint, verify_cdp_endpoint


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
async def test_playwright_cdp_attach_keeps_external_chromium_alive(tmp_path: Path) -> None:
    """Закрытие attached BrowserSession отключает, но не завершает Chromium."""
    async_api = pytest.importorskip("playwright.async_api")
    profile = tmp_path / "external"
    async with async_api.async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Chromium для Playwright не установлен")
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            args=["--remote-debugging-port=0"],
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
                assert status.proxy.source == "inherited"

            assert external.pages
            assert verify_cdp_endpoint(endpoint.host, endpoint.port)
        finally:
            await external.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_playwright_auto_discovers_external_cdp(tmp_path: Path) -> None:
    """Auto находит CDP профиля и подключается без завершения Chromium."""
    async_api = pytest.importorskip("playwright.async_api")
    profile = tmp_path / "external-auto"
    async with async_api.async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Chromium для Playwright не установлен")
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            args=["--remote-debugging-port=0"],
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
async def test_nodriver_cdp_attach_keeps_external_chromium_alive(tmp_path: Path) -> None:
    """Nodriver attached close не вызывает stop внешнего Chromium."""
    async_api = pytest.importorskip("playwright.async_api")
    pytest.importorskip("nodriver")
    profile = tmp_path / "external-nodriver"
    async with async_api.async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Chromium для Playwright не установлен")
        external = await playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            args=["--remote-debugging-port=0"],
        )
        try:
            endpoint = await _active_endpoint(profile)
            async with BrowserSession.open(
                provider="nodriver",
                mode="attach",
                endpoint=endpoint,
            ) as session:
                assert (await session.status()).ownership.browser_process is False

            assert external.pages
            assert verify_cdp_endpoint(endpoint.host, endpoint.port)
        finally:
            await external.close()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_owned_playwright_session_closes_its_browser(tmp_path: Path) -> None:
    """Owned persistent session завершает собственный browser process."""
    async_api = pytest.importorskip("playwright.async_api")
    profile = tmp_path / "owned"
    async with async_api.async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Chromium для Playwright не установлен")
        async with BrowserSession.open(
            provider="playwright",
            mode="launch",
            profile_dir=profile,
            headless=True,
        ) as session:
            await session.goto("data:text/html,<title>owned</title>")
            assert (await session.status()).ownership.browser_process is True

        assert (await session.status()).state == "closed"
