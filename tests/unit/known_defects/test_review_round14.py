"""Регрессионные тесты на замечания CodeRabbit раунда 14 (PR #7)."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.launchers import _chromium_manager as cm_mod
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager
from browser_stealth.launchers._session_storage import _session_entries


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


def _prepare_preserved_state(profile_dir: Path, browser: MagicMock) -> ChromiumProcessManager:
    marker_path = profile_dir / ".browser_stealth_session_owner"
    marker_path.write_text("owner-token", encoding="utf-8")
    mgr = ChromiumProcessManager()
    resolved = profile_dir.resolve()
    mgr._launch_tokens[resolved] = "owner-token"
    mgr._browser_launch_tokens[id(browser)] = "owner-token"
    mgr._preserved_profiles.add(resolved)
    mgr._preserved_browsers.add(id(browser))
    mgr._remember_known_browser(browser)
    return mgr


def test_session_backup_skips_symlink_outside_profile(tmp_path: Path) -> None:
    """Ссылка из сессионного каталога за пределы профиля не попадает в снимок."""
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "Session_1").write_text("safe", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        os.symlink(outside.resolve(), sessions_dir / "Tabs_1")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    assert _session_entries(profile_dir) == [Path("Default") / "Sessions"]
    cm_mod._backup_preserved_sessions(profile_dir)

    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    assert (backup_sessions / "Session_1").read_text(encoding="utf-8") == "safe"
    assert not (backup_sessions / "Tabs_1").exists()
    assert not (backup_sessions / "Tabs_1").is_symlink()


@pytest.mark.asyncio
async def test_stop_retries_deferred_save_after_profile_unlocks(tmp_path: Path) -> None:
    """Пропущенное из-за блокировки сохранение завершается повторным stop()."""
    profile_dir = tmp_path / "profile_retry_save"
    profile_dir.mkdir()
    browser = _make_browser()
    mgr = _prepare_preserved_state(profile_dir, browser)
    locked = [True]

    with (
        patch.object(cm_mod, "is_profile_locked", side_effect=lambda _p: locked[0]),
        patch.object(cm_mod, "_backup_preserved_sessions") as backup,
    ):
        await mgr.stop(browser=browser, profile_path=profile_dir)
        assert backup.call_count == 0
        assert id(browser) in mgr._preserved_browsers
        assert id(browser) in mgr._browser_launch_tokens
        assert profile_dir.resolve() in mgr._launch_tokens

        locked[0] = False
        await mgr.stop(browser=browser, profile_path=profile_dir)

    backup.assert_called_once_with(profile_dir.resolve())
    assert id(browser) not in mgr._preserved_browsers
    assert id(browser) not in mgr._browser_launch_tokens
    assert profile_dir.resolve() not in mgr._launch_tokens


@pytest.mark.asyncio
async def test_cancelled_stop_retains_deferred_save(tmp_path: Path) -> None:
    """Отмена stop() при занятом профиле сохраняет право на повторное сохранение."""
    profile_dir = tmp_path / "profile_cancelled_stop"
    profile_dir.mkdir()
    browser = _make_browser()
    browser.aclose = AsyncMock(side_effect=asyncio.CancelledError())
    mgr = _prepare_preserved_state(profile_dir, browser)

    with patch.object(cm_mod, "is_profile_locked", return_value=True):
        with pytest.raises(asyncio.CancelledError):
            await mgr.stop(browser=browser, profile_path=profile_dir)

    assert id(browser) in mgr._preserved_browsers
    assert id(browser) in mgr._browser_launch_tokens
    assert profile_dir.resolve() in mgr._launch_tokens


def test_backup_aborts_when_temp_dir_cannot_be_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Грязный .tmp не переименовывается в новый снимок сессии."""
    profile_dir = tmp_path / "profile_dirty_tmp"
    profile_dir.mkdir()
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "Session_1").write_text("new", encoding="utf-8")
    temp_dir = profile_dir / ".browser_stealth_preserved_sessions.tmp"
    stale_dir = temp_dir / "Default" / "Sessions"
    stale_dir.mkdir(parents=True)
    stale_file = stale_dir / "Old_1"
    stale_file.write_text("stale", encoding="utf-8")
    backup_dir = profile_dir / ".browser_stealth_preserved_sessions"
    original_rmtree = shutil.rmtree

    def failing_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if Path(path) == temp_dir:
            raise OSError("locked")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", failing_rmtree)
    cm_mod._backup_preserved_sessions(profile_dir)

    assert not backup_dir.exists()
    assert stale_file.read_text(encoding="utf-8") == "stale"
