"""Регрессионные тесты на замечания CodeRabbit раунда 10 (PR #7)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.launchers._chromium_manager import ChromiumProcessManager


def _make_browser() -> MagicMock:
    tab = MagicMock()
    tab.close = AsyncMock()
    browser = MagicMock()
    browser.tabs = [tab]
    browser.update_targets = AsyncMock()
    browser.aclose = AsyncMock()
    browser.stop = MagicMock()
    browser._process = None
    return browser


@pytest.mark.asyncio
async def test_failed_launch_does_not_sanitize_successor_sessions(tmp_path: Path) -> None:
    """Отказ прежнего launch() не удаляет сессию уже занявшего профиль преемника."""
    profile_dir = tmp_path / "prof_successor_sessions"
    profile_dir.mkdir()
    marker_path = profile_dir / ".browser_stealth_session_owner"
    session_dir = profile_dir / "Default" / "Sessions"
    session_file = session_dir / "Session_1"
    mgr = ChromiumProcessManager()

    async def failing_start(**_kwargs: object) -> None:
        marker_path.write_text("successor-token", encoding="utf-8")
        mgr._launch_tokens[profile_dir.resolve()] = "successor-token"
        session_dir.mkdir(parents=True, exist_ok=True)
        session_file.write_text("B", encoding="utf-8")
        raise OSError("start failed")

    with (
        patch("nodriver.start", new=AsyncMock(side_effect=failing_start)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="start failed"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    assert session_file.read_text(encoding="utf-8") == "B"
    assert marker_path.read_text(encoding="utf-8") == "successor-token"
    assert mgr._launch_tokens[profile_dir.resolve()] == "successor-token"


@pytest.mark.asyncio
async def test_cancelled_launch_after_start_closes_browser_and_releases_owner(
    tmp_path: Path,
) -> None:
    """Отмена после uc.start() закрывает браузер и снимает подтверждённое владение."""
    profile_dir = tmp_path / "prof_cancel_after_start"
    profile_dir.mkdir()
    browser = _make_browser()
    browser.update_targets = AsyncMock(side_effect=asyncio.CancelledError())
    mgr = ChromiumProcessManager()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(asyncio.CancelledError):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    browser.stop.assert_called_once()
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
    assert profile_dir.resolve() not in mgr._launch_tokens
    assert id(browser) not in mgr._browser_launch_tokens
    assert id(browser) not in mgr._known_browsers
    assert id(browser) not in mgr._known_browsers_strong
    assert id(browser) not in mgr._preserved_browsers


@pytest.mark.asyncio
async def test_successful_launch_without_preserve_cleans_temp_session_copies(
    tmp_path: Path,
) -> None:
    """Успешный запуск без сохранения удаляет оставшиеся .tmp и .restore копии сессии."""
    profile_dir = tmp_path / "prof_temp_cleanup"
    profile_dir.mkdir()
    temp_dirs = [
        profile_dir / ".browser_stealth_preserved_sessions.tmp",
        profile_dir / ".browser_stealth_preserved_sessions.restore",
    ]
    for temp_dir in temp_dirs:
        sessions = temp_dir / "Default" / "Sessions"
        sessions.mkdir(parents=True)
        (sessions / "Session_1").write_text("old", encoding="utf-8")
    mgr = ChromiumProcessManager()
    browser = _make_browser()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        launched, _ = await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            browser_executable_path=Path("chrome"),
        )

    assert launched is browser
    for temp_dir in temp_dirs:
        assert not temp_dir.exists()
