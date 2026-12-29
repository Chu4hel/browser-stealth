"""Регрессионные тесты на замечания CodeRabbit раунда 12 (PR #7)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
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
async def test_repeated_cancellation_during_close_still_rolls_back(tmp_path: Path) -> None:
    """Повторная отмена во время закрытия браузера не отменяет откат и снимка, и владельца."""
    profile_dir = tmp_path / "prof_repeated_cancel"
    profile_dir.mkdir()
    backup_dir = _make_backup(profile_dir)
    marker_path = profile_dir / ".browser_stealth_session_owner"
    browser = _make_browser()
    browser.update_targets = AsyncMock(side_effect=asyncio.CancelledError())
    tunnel = MagicMock()
    tunnel.stop = AsyncMock()
    mgr = ChromiumProcessManager()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
        patch(
            "browser_stealth.proxy.tunnel.setup_browser_proxy",
            new=AsyncMock(return_value=tunnel),
        ),
        patch.object(
            cm_mod,
            "close_nodriver_browser",
            new=AsyncMock(side_effect=asyncio.CancelledError()),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                proxy_server="http://proxy.example:8080",
                browser_executable_path=Path("chrome"),
            )

    tunnel.stop.assert_awaited_once()
    assert not (backup_dir / ".invalid").exists()
    assert (backup_dir / "Default" / "Sessions" / "Session_1").read_text(encoding="utf-8") == "old"
    assert not marker_path.exists()
    assert profile_dir.resolve() not in mgr._launch_tokens
    assert id(browser) not in mgr._browser_launch_tokens
    assert id(browser) not in mgr._known_browsers
    cm_mod._restore_preserved_sessions_if_needed(profile_dir)
    restored = profile_dir / "Default" / "Sessions" / "Session_1"
    assert restored.read_text(encoding="utf-8") == "old"


@pytest.mark.asyncio
async def test_repeated_cancellation_keeps_successor_state(tmp_path: Path) -> None:
    """Повторная отмена старого запуска не затрагивает состояние владельца-преемника."""
    profile_dir = tmp_path / "prof_repeated_cancel_successor"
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
        raise asyncio.CancelledError()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
        patch.object(
            cm_mod,
            "close_nodriver_browser",
            new=AsyncMock(side_effect=successor_takes_over),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    assert marker_path.read_text(encoding="utf-8") == "successor-token"
    assert mgr._launch_tokens[profile_dir.resolve()] == "successor-token"
    assert session_file.read_text(encoding="utf-8") == "B"


@pytest.mark.asyncio
async def test_cancelled_launch_after_start_restores_snapshot_validity(tmp_path: Path) -> None:
    """Отмена после старта браузера восстанавливает пригодность прежнего снимка."""
    profile_dir = tmp_path / "prof_cancel_after_start_snapshot"
    profile_dir.mkdir()
    backup_dir = _make_backup(profile_dir)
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

    assert not (backup_dir / ".invalid").exists()
    assert (backup_dir / "Default" / "Sessions" / "Session_1").read_text(encoding="utf-8") == "old"
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
    assert profile_dir.resolve() not in mgr._launch_tokens


@pytest.mark.asyncio
async def test_stop_does_not_sanitize_profile_when_owner_marker_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """При нечитаемом маркере владельца stop() не трогает сессионные файлы."""
    profile_dir = tmp_path / "prof_unreadable_marker_stop"
    profile_dir.mkdir()
    marker_path = profile_dir / ".browser_stealth_session_owner"
    marker_path.write_text("owner-token", encoding="utf-8")
    session_dir = profile_dir / "Default" / "Sessions"
    session_dir.mkdir(parents=True)
    session_file = session_dir / "Session_1"
    session_file.write_text("keep", encoding="utf-8")
    mgr = ChromiumProcessManager()
    mgr._launch_tokens[profile_dir.resolve()] = "owner-token"
    original_read_text = Path.read_text

    def failing_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == marker_path:
            raise PermissionError("marker unreadable")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", failing_read_text)

    await mgr.stop(browser=_make_browser(), profile_path=profile_dir)

    assert session_file.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_launch_rolls_back_owner_token_when_marker_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Нечитаемый маркер не отменяет откат токена запуска в обработчике ошибки."""
    profile_dir = tmp_path / "prof_unreadable_marker_launch"
    profile_dir.mkdir()
    marker_path = profile_dir / ".browser_stealth_session_owner"
    mgr = ChromiumProcessManager()
    original_read_text = Path.read_text

    def failing_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == marker_path:
            raise PermissionError("marker unreadable")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", failing_read_text)
    with (
        patch("nodriver.start", new=AsyncMock(side_effect=OSError("start failed"))),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="start failed"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    assert profile_dir.resolve() not in mgr._launch_tokens
