"""Регрессионные тесты на замечания CodeRabbit раунда 8 (PR #7)."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
)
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


def _extract_grant(script: str) -> str:
    match = re.search(r'__bsSystemCopyGrant = "([^"]+)"', script)
    assert match is not None
    return match.group(1)


def test_recover_previous_backup_error_aborts_restore_and_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка возврата `.old` прерывает восстановление и не даёт удалить прежнюю копию."""
    profile_dir = tmp_path / "prof_old_recover_fail"
    old_sessions = profile_dir / ".browser_stealth_preserved_sessions.old" / "Default" / "Sessions"
    old_sessions.mkdir(parents=True)
    (old_sessions / "Session_1").write_text("old", encoding="utf-8")
    working_sessions = profile_dir / "Default" / "Sessions"
    working_sessions.mkdir(parents=True)
    (working_sessions / "Session_1").write_text("new", encoding="utf-8")

    original_replace = Path.replace

    def failing_replace(self: Path, target: Path) -> Path:
        if (
            self.name == ".browser_stealth_preserved_sessions.old"
            and Path(target).name == ".browser_stealth_preserved_sessions"
        ):
            raise OSError("locked")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)

    with pytest.raises(OSError, match="locked"):
        cm_mod._restore_preserved_sessions_if_needed(profile_dir)

    cm_mod._backup_preserved_sessions(profile_dir)

    old_after = profile_dir / ".browser_stealth_preserved_sessions.old"
    assert old_after.exists()
    assert (old_after / "Default" / "Sessions" / "Session_1").read_text(encoding="utf-8") == "old"
    assert not (profile_dir / ".browser_stealth_preserved_sessions").exists()
    assert not (profile_dir / ".browser_stealth_preserved_sessions.tmp").exists()


def test_restore_in_progress_marker_blocks_backup_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Незавершённое восстановление блокирует замену бэкапа и повторяется при следующем запуске."""
    profile_dir = tmp_path / "prof_restore_marker"
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("good1", encoding="utf-8")
    (backup_sessions / "Tabs_1").write_text("good2", encoding="utf-8")

    original_copy = cm_mod._copy_session_entries

    def failing_copy(source_root: Path, target_root: Path, entries: list[Path]) -> None:
        if target_root == profile_dir:
            partial = profile_dir / "Default" / "Sessions" / "Session_1"
            partial.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text("partial", encoding="utf-8")
            raise OSError("disk full")
        original_copy(source_root, target_root, entries)

    original_rmtree = cm_mod.shutil.rmtree

    def failing_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if Path(path) == profile_dir / "Default" / "Sessions":
            raise OSError("locked")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(cm_mod, "_copy_session_entries", failing_copy)
    monkeypatch.setattr(cm_mod.shutil, "rmtree", failing_rmtree)

    with pytest.raises(OSError, match="disk full"):
        cm_mod._restore_preserved_sessions_if_needed(profile_dir)

    marker = profile_dir / ".browser_stealth_preserved_sessions.restore_in_progress"
    assert marker.exists()
    assert (profile_dir / "Default" / "Sessions" / "Session_1").exists()

    cm_mod._backup_preserved_sessions(profile_dir)
    backup_session = (
        profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions" / "Session_1"
    )
    assert backup_session.read_text(encoding="utf-8") == "good1"

    monkeypatch.undo()
    cm_mod._restore_preserved_sessions_if_needed(profile_dir)

    working = profile_dir / "Default" / "Sessions"
    assert (working / "Session_1").read_text(encoding="utf-8") == "good1"
    assert (working / "Tabs_1").read_text(encoding="utf-8") == "good2"
    assert not marker.exists()


def test_remove_backup_removes_both_copies(tmp_path: Path) -> None:
    """Очистка без сохранения удаляет и основной снимок, и оставшуюся `.old`."""
    profile_dir = tmp_path / "prof_remove_both"
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("old", encoding="utf-8")
    old_sessions = profile_dir / ".browser_stealth_preserved_sessions.old" / "Default" / "Sessions"
    old_sessions.mkdir(parents=True)
    (old_sessions / "Session_1").write_text("older", encoding="utf-8")

    cm_mod._remove_preserved_sessions_backup(profile_dir)
    cm_mod._restore_preserved_sessions_if_needed(profile_dir)

    assert not (profile_dir / ".browser_stealth_preserved_sessions").exists()
    assert not (profile_dir / ".browser_stealth_preserved_sessions.old").exists()
    assert not (profile_dir / "Default" / "Sessions" / "Session_1").exists()


def test_remove_backup_deletes_old_even_if_rename_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Очистка удаляет `.old` напрямую, даже если переименование недоступно."""
    profile_dir = tmp_path / "prof_remove_old_only"
    old_sessions = profile_dir / ".browser_stealth_preserved_sessions.old" / "Default" / "Sessions"
    old_sessions.mkdir(parents=True)
    (old_sessions / "Session_1").write_text("old", encoding="utf-8")

    original_replace = Path.replace

    def failing_replace(self: Path, target: Path) -> Path:
        if self.name.endswith(".old"):
            raise OSError("locked")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)
    cm_mod._remove_preserved_sessions_backup(profile_dir)

    assert not (profile_dir / ".browser_stealth_preserved_sessions.old").exists()


def test_remove_backup_raises_when_cannot_delete_or_mark_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Если снимок нельзя ни удалить, ни пометить недействительным, ошибка не подавляется."""
    profile_dir = tmp_path / "prof_cleanup_hard_fail"
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("old", encoding="utf-8")
    backup_dir = profile_dir / ".browser_stealth_preserved_sessions"

    def failing_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if Path(path) == backup_dir:
            raise OSError("locked")

    def failing_atomic_write(*args: object, **kwargs: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(cm_mod.shutil, "rmtree", failing_rmtree)
    monkeypatch.setattr(cm_mod, "atomic_write", failing_atomic_write)

    with pytest.raises(OSError):
        cm_mod._remove_preserved_sessions_backup(profile_dir)

    assert backup_dir.exists()


@pytest.mark.asyncio
async def test_launch_aborts_when_backup_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка инвалидации снимка прерывает launch до старта браузера и откатывает владельца."""
    profile_dir = tmp_path / "prof_cleanup_launch_fail"
    profile_dir.mkdir()
    mgr = ChromiumProcessManager()

    def failing_cleanup(path: Path) -> list[Path]:
        raise OSError("cleanup failed")

    monkeypatch.setattr(cm_mod, "_invalidate_preserved_sessions_for_launch", failing_cleanup)
    with (
        patch("nodriver.start", new=AsyncMock()) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="cleanup failed"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                browser_executable_path=Path("chrome"),
            )

    start.assert_not_called()
    assert not (profile_dir / ".browser_stealth_session_owner").exists()
    assert profile_dir.resolve() not in mgr._launch_tokens


@pytest.mark.asyncio
async def test_launch_marker_write_failure_keeps_profile_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка записи маркера не очищает сессии профиля до старта браузера."""
    profile_dir = tmp_path / "prof_marker_keeps_sessions"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("keep", encoding="utf-8")
    mgr = ChromiumProcessManager()

    def failing_atomic_write(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cm_mod, "atomic_write", failing_atomic_write)
    with (
        patch("nodriver.start", new=AsyncMock()) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="disk full"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                preserve_session_tabs=False,
                browser_executable_path=Path("chrome"),
            )

    start.assert_not_called()
    assert session_file.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_launch_rolls_back_owner_marker_on_start_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Неудачный uc.start() возвращает прежнего владельца профиля."""
    profile_dir = tmp_path / "prof_owner_rollback"
    profile_dir.mkdir()
    mgr = ChromiumProcessManager()
    browser_a = _make_browser()

    with (
        patch(
            "nodriver.start",
            new=AsyncMock(side_effect=[browser_a, OSError("start failed")]),
        ),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            preserve_session_tabs=True,
            browser_executable_path=Path("chrome"),
        )
        marker_path = profile_dir / ".browser_stealth_session_owner"
        old_marker = marker_path.read_text(encoding="utf-8")
        old_token = mgr._launch_tokens[profile_dir.resolve()]

        with pytest.raises(OSError, match="start failed"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                preserve_session_tabs=True,
                browser_executable_path=Path("chrome"),
            )

    assert marker_path.read_text(encoding="utf-8") == old_marker
    assert mgr._launch_tokens[profile_dir.resolve()] == old_token


@pytest.mark.asyncio
async def test_repeated_stop_does_not_clear_successor_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повторный stop(A) после запуска B не очищает сессию профиля B."""
    profile_dir = tmp_path / "prof_repeat_stop"
    profile_dir.mkdir()
    mgr = ChromiumProcessManager()
    browser_a = _make_browser()
    browser_b = _make_browser()

    with (
        patch("nodriver.start", new=AsyncMock(side_effect=[browser_a, browser_b])),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            browser_executable_path=Path("chrome"),
        )
        await mgr.stop(browser=browser_a, profile_path=profile_dir)
        await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            browser_executable_path=Path("chrome"),
        )

    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("B", encoding="utf-8")

    await mgr.stop(browser=browser_a, profile_path=profile_dir)

    assert session_file.read_text(encoding="utf-8") == "B"


@pytest.mark.asyncio
async def test_clipboard_failed_install_without_registration_clears_pending_token() -> None:
    """Без регистрации init-скрипта неудачная установка очищает ожидающий токен."""
    context = MagicMock()
    del context.send
    del context.context
    del context.execute_cdp_cmd
    del context.execute_script
    context.add_init_script = AsyncMock(side_effect=OSError("fail"))
    context.evaluate = AsyncMock(return_value=False)

    assert await apply_clipboard_isolation(context) is False
    first_token = _extract_grant(context.evaluate.call_args.args[0])

    context.add_init_script = AsyncMock()
    context.evaluate = AsyncMock(return_value=True)
    assert await apply_clipboard_isolation(context) is True
    second_token = _extract_grant(context.add_init_script.await_args.args[0])
    assert first_token != second_token

    assert await copy_to_system_clipboard(context, "секрет") is True
