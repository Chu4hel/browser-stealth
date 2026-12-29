import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.launchers.nodriver import ChromiumProcessManager


@pytest.mark.asyncio
async def test_chromium_process_manager_launch_and_stop(tmp_path: Path) -> None:
    profile_dir = tmp_path / "test_prof"
    mgr = ChromiumProcessManager()

    mock_browser = MagicMock()
    mock_browser.tabs = [MagicMock()]
    mock_browser.update_targets = AsyncMock()
    mock_browser.aclose = AsyncMock()
    mock_browser.stop = MagicMock()

    mock_proc = MagicMock()
    mock_proc.stdin = MagicMock()
    mock_proc.stdout = MagicMock()
    mock_proc.stderr = MagicMock()
    mock_proc._transport = MagicMock()
    mock_browser._process = mock_proc

    with (
        patch("nodriver.start", new=AsyncMock(return_value=mock_browser)) as mock_start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy") as mock_guard,
    ):
        browser, tunnel = await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            profile_name="test_prof",
        )
        assert browser is mock_browser
        assert tunnel is None
        assert mock_start.called
        call_kwargs = mock_start.call_args.kwargs
        args = call_kwargs.get("browser_args", [])
        assert "--disable-session-crashed-bubble" in args
        assert "--hide-crash-restore-bubble" in args
        mock_guard.assert_called_once_with()

    # Проверяем остановку
    await mgr.stop(browser=mock_browser, profile_path=profile_dir)
    assert mock_browser.aclose.called
    assert mock_browser.stop.called
    assert mock_proc.stdin.close.called


@pytest.mark.asyncio
async def test_chromium_process_manager_preserves_session_tabs(tmp_path: Path) -> None:
    """При preserve_session_tabs=True вкладки и файлы сессии сохраняются."""
    profile_dir = tmp_path / "test_prof_preserve"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("tabs", encoding="utf-8")
    prefs_path = profile_dir / "Default" / "Preferences"
    prefs_path.write_text(json.dumps({"session": {"restore_on_startup": 4}}), encoding="utf-8")

    mgr = ChromiumProcessManager()

    tab1 = MagicMock()
    tab1.close = AsyncMock()
    tab2 = MagicMock()
    tab2.close = AsyncMock()

    mock_browser = MagicMock()
    mock_browser.tabs = [tab1, tab2]
    mock_browser.update_targets = AsyncMock()
    mock_browser.aclose = AsyncMock()
    mock_browser.stop = MagicMock()
    mock_browser._process = None

    with (
        patch("nodriver.start", new=AsyncMock(return_value=mock_browser)) as mock_start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=False,
            profile_name="test_prof_preserve",
            preserve_session_tabs=True,
        )
        args = mock_start.call_args.kwargs.get("browser_args", [])
        assert "--restore-last-session=false" not in args
        assert not tab2.close.called
        assert session_file.exists()
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        assert prefs["session"]["restore_on_startup"] == 1

    await mgr.stop(
        browser=mock_browser,
        profile_path=profile_dir,
        preserve_session_tabs=True,
    )
    assert session_file.exists()
