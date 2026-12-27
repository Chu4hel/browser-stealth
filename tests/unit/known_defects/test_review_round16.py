"""Регрессионные тесты на замечания CodeRabbit раунда 16 (PR #7)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.launchers import _session_storage as ss_mod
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
@pytest.mark.parametrize("error_cls", [FileNotFoundError, PermissionError])
async def test_launch_skips_restore_when_working_sessions_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_cls: type[OSError]
) -> None:
    """Ошибка чтения рабочих сессий не блокирует запуск и сохраняет прежний снимок."""
    profile_dir = tmp_path / "profile_restore_scan_error"
    profile_dir.mkdir()
    working_sessions = profile_dir / "Default" / "Sessions"
    working_sessions.mkdir(parents=True)
    (working_sessions / "Session_1").write_text("working", encoding="utf-8")
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("old", encoding="utf-8")
    original_scandir = ss_mod.os.scandir

    def failing_scandir(path: object) -> object:
        if Path(path) == working_sessions:
            raise error_cls("unavailable")
        return original_scandir(path)

    monkeypatch.setattr(ss_mod.os, "scandir", failing_scandir)
    browser = _make_browser()
    mgr = ChromiumProcessManager()
    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        launched, _ = await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            preserve_session_tabs=True,
            browser_executable_path=Path("chrome"),
        )

    assert launched is browser
    start.assert_awaited_once()
    assert (working_sessions / "Session_1").read_text(encoding="utf-8") == "working"
    assert (backup_sessions / "Session_1").read_text(encoding="utf-8") == "old"
