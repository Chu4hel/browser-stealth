"""Регрессионные тесты на замечания CodeRabbit раунда 9 (PR #7)."""

from __future__ import annotations

import asyncio
import gc
import weakref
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


def _make_backup(profile_dir: Path, text: str = "old") -> Path:
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text(text, encoding="utf-8")
    return profile_dir / ".browser_stealth_preserved_sessions"


@pytest.mark.asyncio
async def test_failed_launch_without_preserve_keeps_preserved_snapshots(
    tmp_path: Path,
) -> None:
    """Неудачный запуск без сохранения не уничтожает последние снимки вкладок."""
    profile_dir = tmp_path / "prof_failed_launch_keep"
    backup_dir = _make_backup(profile_dir, "old")
    old_sessions = profile_dir / ".browser_stealth_preserved_sessions.old" / "Default" / "Sessions"
    old_sessions.mkdir(parents=True)
    (old_sessions / "Tabs_1").write_text("older", encoding="utf-8")
    old_dir = profile_dir / ".browser_stealth_preserved_sessions.old"
    mgr = ChromiumProcessManager()

    with (
        patch("nodriver.start", new=AsyncMock(side_effect=OSError("start failed"))) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="start failed"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    start.assert_called_once()
    assert (backup_dir / "Default" / "Sessions" / "Session_1").read_text(encoding="utf-8") == "old"
    assert not (backup_dir / ".invalid").exists()
    assert (old_dir / "Default" / "Sessions" / "Tabs_1").read_text(encoding="utf-8") == "older"
    assert not (old_dir / ".invalid").exists()
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
    assert profile_dir.resolve() not in mgr._launch_tokens

    cm_mod._restore_preserved_sessions_if_needed(profile_dir)
    restored = profile_dir / "Default" / "Sessions" / "Session_1"
    assert restored.read_text(encoding="utf-8") == "old"


@pytest.mark.asyncio
async def test_cancelled_launch_restores_snapshot_validity(tmp_path: Path) -> None:
    """Отмена запуска (BaseException) снимает временную инвалидацию снимка."""
    profile_dir = tmp_path / "prof_cancelled_launch"
    backup_dir = _make_backup(profile_dir, "old")
    mgr = ChromiumProcessManager()

    with (
        patch("nodriver.start", new=AsyncMock(side_effect=asyncio.CancelledError())),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(asyncio.CancelledError):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    assert (backup_dir / "Default" / "Sessions" / "Session_1").read_text(encoding="utf-8") == "old"
    assert not (backup_dir / ".invalid").exists()
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
    assert profile_dir.resolve() not in mgr._launch_tokens


@pytest.mark.asyncio
async def test_launch_aborts_if_snapshot_invalidation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка пометки снимка недействительным прерывает запуск до старта браузера."""
    profile_dir = tmp_path / "prof_invalidation_fail"
    backup_dir = _make_backup(profile_dir, "old")
    mgr = ChromiumProcessManager()
    original_atomic_write = cm_mod.atomic_write

    def failing_invalid_marker_write(path: object, *args: object, **kwargs: object) -> None:
        if Path(path).name == ".invalid":
            raise OSError("marker fail")
        original_atomic_write(path, *args, **kwargs)

    monkeypatch.setattr(cm_mod, "atomic_write", failing_invalid_marker_write)
    with (
        patch("nodriver.start", new=AsyncMock()) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="marker fail"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    start.assert_not_called()
    assert (backup_dir / "Default" / "Sessions" / "Session_1").read_text(encoding="utf-8") == "old"
    assert not (backup_dir / ".invalid").exists()
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
    assert profile_dir.resolve() not in mgr._launch_tokens


@pytest.mark.asyncio
async def test_successful_launch_without_preserve_removes_snapshot(tmp_path: Path) -> None:
    """После успешного запуска без сохранения зарезервированные снимки удаляются."""
    profile_dir = tmp_path / "prof_success_cleanup"
    backup_dir = _make_backup(profile_dir, "old")
    mgr = ChromiumProcessManager()
    browser = _make_browser()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        launched, tunnel = await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            browser_executable_path=Path("chrome"),
        )

    assert launched is browser
    assert tunnel is None
    assert not backup_dir.exists()


@pytest.mark.asyncio
async def test_known_browsers_releases_stopped_browser(tmp_path: Path) -> None:
    """Словарь известных браузеров не удерживает объект после его сборки."""
    profile_dir = tmp_path / "prof_known_browsers"
    profile_dir.mkdir()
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
    ref = weakref.ref(browser)
    key = id(browser)
    await mgr.stop(browser=browser, profile_path=profile_dir)
    del launched
    del browser
    gc.collect()

    assert ref() is None
    assert key not in mgr._known_browsers
    assert mgr._known_browsers_strong == {}
