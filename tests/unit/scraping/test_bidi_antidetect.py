"""Unit-тесты применения антидетекта через WebDriver BiDi."""

from __future__ import annotations

import pytest
from _bidi_server import SESSION_ID, start_mock_bidi_server

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.bidi import (
    BiDiClient,
    BiDiSession,
    apply_antidetect_bidi,
)


@pytest.mark.asyncio
async def test_apply_antidetect_bidi_with_session() -> None:
    """Проверяет apply_antidetect_bidi с borrowed BiDiSession."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.session_url())
        await session.start()
        try:
            script_id = await apply_antidetect_bidi(session)
            assert script_id == "preload-script-uuid-999"

            add_commands = server.commands_for("script.addPreloadScript")
            assert len(add_commands) == 1
            function_declaration = add_commands[0]["params"]["functionDeclaration"]
            assert function_declaration.startswith("() => {")
            assert "navigator" in function_declaration
            assert "webdriver" in function_declaration
            assert "chutils" not in function_declaration
            assert "console.warn" not in function_declaration
        finally:
            await session.close()


@pytest.mark.asyncio
async def test_apply_antidetect_bidi_with_client() -> None:
    """Проверяет apply_antidetect_bidi с pre-associated BiDiClient."""
    async with start_mock_bidi_server() as server:
        client = BiDiClient(server.session_url())
        await client.connect()
        try:
            assert await apply_antidetect_bidi(client) == "preload-script-uuid-999"
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_apply_antidetect_bidi_mobile_preset() -> None:
    """Проверяет мобильный fingerprint и параметры preload script."""
    async with start_mock_bidi_server() as server:
        session = BiDiSession(server.session_url())
        await session.start()
        try:
            config = AntidetectConfig.preset_mobile_android(device="pixel_8")
            script_id = await apply_antidetect_bidi(
                session,
                config=config,
                contexts=["ctx-tab-1"],
                sandbox="antidetect_sandbox",
            )
            assert script_id == "preload-script-uuid-999"

            params = server.commands_for("script.addPreloadScript")[-1]["params"]
            assert params["contexts"] == ["ctx-tab-1"]
            assert params["sandbox"] == "antidetect_sandbox"
            assert "ontouchstart" in params["functionDeclaration"]
            assert "TouchEvent" in params["functionDeclaration"]
            assert "Mali-G715" in params["functionDeclaration"]
            assert "Android" in params["functionDeclaration"]
            assert "Pixel 8" in config.user_agent
        finally:
            await session.close()


@pytest.mark.asyncio
async def test_apply_antidetect_bidi_invalid_type() -> None:
    """Проверяет TypeError при передаче неподдерживаемого типа."""
    with pytest.raises(TypeError, match="Ожидался BiDiSession или BiDiClient"):
        await apply_antidetect_bidi("invalid_session")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_apply_antidetect_bidi_browser_flavors() -> None:
    """Проверяет borrowed-сессии Chromium и Firefox из Selenium capabilities."""
    async with start_mock_bidi_server() as server:
        ws_url = server.session_url()

        class MockChromeDriver:
            def __init__(self) -> None:
                self.capabilities = {
                    "browserName": "chrome",
                    "browserVersion": "128.0",
                    "webSocketUrl": ws_url,
                }
                self.session_id = SESSION_ID

        class MockFirefoxDriver:
            def __init__(self) -> None:
                self.capabilities = {
                    "browserName": "firefox",
                    "browserVersion": "129.0",
                    "webSocketUrl": ws_url,
                }
                self.session_id = SESSION_ID

        for driver, vendor in (
            (MockChromeDriver(), "Google Inc. (NVIDIA)"),
            (MockFirefoxDriver(), "Mozilla"),
        ):
            session = BiDiSession(driver)
            await session.start()
            try:
                config = AntidetectConfig(webgl_vendor=vendor)
                assert await apply_antidetect_bidi(session, config=config) == (
                    "preload-script-uuid-999"
                )
            finally:
                await session.close()

        assert server.commands_for("session.new") == []
        assert server.commands_for("session.end") == []
