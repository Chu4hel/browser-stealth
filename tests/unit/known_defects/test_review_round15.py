"""Регрессионные тесты на замечания CodeRabbit раунда 15 (PR #7)."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from browser_stealth.launchers import _chromium_manager as cm_mod
from browser_stealth.launchers import _session_storage as ss_mod
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager
from browser_stealth.launchers._session_storage import _session_entries


def test_backup_aborts_on_unreadable_nested_session_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка чтения вложенного каталога не позволяет заменить исправный backup."""
    profile_dir = tmp_path / "profile_unreadable_sessions"
    profile_dir.mkdir()
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "Session_1").write_text("new", encoding="utf-8")
    nested = sessions_dir / "nested"
    nested.mkdir()
    (nested / "Tabs_1").write_text("nested", encoding="utf-8")
    old_backup = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    old_backup.mkdir(parents=True)
    (old_backup / "Session_1").write_text("old", encoding="utf-8")
    original_scandir = ss_mod.os.scandir

    def failing_scandir(path: object) -> object:
        if Path(path) == nested:
            raise PermissionError("denied")
        return original_scandir(path)

    monkeypatch.setattr(ss_mod.os, "scandir", failing_scandir)
    with pytest.raises(PermissionError):
        _session_entries(profile_dir)

    cm_mod._backup_preserved_sessions(profile_dir)

    assert (old_backup / "Session_1").read_text(encoding="utf-8") == "old"


@pytest.mark.asyncio
async def test_launch_aborts_when_restore_temp_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка очистки .restore прерывает launch и сохраняет прежний backup."""
    profile_dir = tmp_path / "profile_restore_cleanup_fail"
    profile_dir.mkdir()
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("old", encoding="utf-8")
    restore_marker = profile_dir / ".browser_stealth_preserved_sessions.restore_in_progress"
    restore_marker.write_text("1", encoding="utf-8")
    restore_temp = profile_dir / ".browser_stealth_preserved_sessions.restore"
    stale_sessions = restore_temp / "Default" / "Sessions"
    stale_sessions.mkdir(parents=True)
    (stale_sessions / "Stale_1").write_text("stale", encoding="utf-8")
    original_rmtree = shutil.rmtree

    def failing_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if Path(path) == restore_temp:
            raise OSError("locked")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", failing_rmtree)
    mgr = ChromiumProcessManager()
    with (
        patch("nodriver.start", new=AsyncMock()) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="очистить временный каталог"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                preserve_session_tabs=True,
                browser_executable_path=Path("chrome"),
            )

    start.assert_not_called()
    assert (backup_sessions / "Session_1").read_text(encoding="utf-8") == "old"
    assert restore_marker.exists()
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
