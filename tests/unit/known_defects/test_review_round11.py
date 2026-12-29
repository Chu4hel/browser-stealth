"""Регрессионные тесты на замечания CodeRabbit раунда 11 (PR #7)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.launchers import _chromium_manager as cm_mod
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
async def test_cancelled_launch_rechecks_owner_after_browser_close(tmp_path: Path) -> None:
    """После закрытия браузера повторно проверяется владелец перед санитизацией."""
    profile_dir = tmp_path / "prof_owner_changed_during_close"
    profile_dir.mkdir()
    marker_path = profile_dir / ".browser_stealth_session_owner"
    session_dir = profile_dir / "Default" / "Sessions"
    session_file = session_dir / "Session_1"
    browser = _make_browser()
    browser.update_targets = AsyncMock(side_effect=asyncio.CancelledError())
    mgr = ChromiumProcessManager()

    async def successor_takes_over(_browser: object, **_kwargs: object) -> None:
        marker_path.write_text("successor-token", encoding="utf-8")
        mgr._launch_tokens[profile_dir.resolve()] = "successor-token"
        session_dir.mkdir(parents=True, exist_ok=True)
        session_file.write_text("B", encoding="utf-8")

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
        patch.object(
            cm_mod, "close_nodriver_browser", new=AsyncMock(side_effect=successor_takes_over)
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    assert session_file.read_text(encoding="utf-8") == "B"
    assert marker_path.read_text(encoding="utf-8") == "successor-token"
    assert mgr._launch_tokens[profile_dir.resolve()] == "successor-token"


@pytest.mark.asyncio
async def test_successful_launch_does_not_remove_successor_snapshot(tmp_path: Path) -> None:
    """Успешный запуск без сохранения не удаляет снимок занявшего профиль преемника."""
    profile_dir = tmp_path / "prof_successor_snapshot"
    profile_dir.mkdir()
    marker_path = profile_dir / ".browser_stealth_session_owner"
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_file = backup_sessions / "Session_1"
    browser = _make_browser()
    mgr = ChromiumProcessManager()

    async def successor_takes_over() -> None:
        marker_path.write_text("successor-token", encoding="utf-8")
        mgr._launch_tokens[profile_dir.resolve()] = "successor-token"
        mgr._preserved_profiles.add(profile_dir.resolve())
        backup_sessions.mkdir(parents=True, exist_ok=True)
        backup_file.write_text("B", encoding="utf-8")

    browser.update_targets = AsyncMock(side_effect=successor_takes_over)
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
    assert backup_file.read_text(encoding="utf-8") == "B"
    assert marker_path.read_text(encoding="utf-8") == "successor-token"
    assert mgr._launch_tokens[profile_dir.resolve()] == "successor-token"
    assert profile_dir.resolve() in mgr._preserved_profiles
