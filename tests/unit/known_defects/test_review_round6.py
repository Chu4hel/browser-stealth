"""Регрессионные тесты на замечания CodeRabbit раунда 6 (PR #7)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.antidetect._clipboard_scripts import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
)
from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
)
from browser_stealth.antidetect.context_menu_extension import (
    get_context_menu_extension_dir,
    merge_extension_launch_args,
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


def test_clipboard_hook_uses_reflect_apply_without_fallback() -> None:
    """Нативные регистраторы вызываются через Reflect.apply без fallback страницы."""
    assert "reflectApply(nativeAddEventListener" in INSTALL_CLIPBOARD_HOOK_JS
    assert "reflectApply(nativeRemoveEventListener" in INSTALL_CLIPBOARD_HOOK_JS
    assert ".call(target" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "target.addEventListener(type, listener, options)" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "target.removeEventListener(type, listener, options)" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "hookReady = false" in INSTALL_CLIPBOARD_HOOK_JS
    assert "return hookReady;" in INSTALL_CLIPBOARD_HOOK_JS
    assert "if (token && typeof window !== 'undefined'" in COPY_TO_SYSTEM_CLIPBOARD_JS


@pytest.mark.asyncio
async def test_apply_clipboard_isolation_failure_not_authorized() -> None:
    """Провал установки хука не выдаёт странице токен для системного копирования."""
    page = MagicMock()
    del page.send
    del page.execute_cdp_cmd
    del page.execute_script
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=False)

    assert await apply_clipboard_isolation(page) is False

    await copy_to_system_clipboard(page, "секрет")
    script = page.evaluate.await_args.args[0]
    assert "(null, " in script
    assert json.dumps("секрет", ensure_ascii=False) in script


@pytest.mark.asyncio
async def test_clipboard_empty_sessions_dir_allows_restore(tmp_path: Path) -> None:
    """Пустой рабочий каталог Sessions не мешает восстановить сессию из backup."""
    profile_dir = tmp_path / "prof_empty_sessions"
    backup_session = (
        profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions" / "Session_1"
    )
    backup_session.parent.mkdir(parents=True)
    backup_session.write_text("tabs", encoding="utf-8")
    working_dir = profile_dir / "Default" / "Sessions"
    working_dir.mkdir(parents=True)
    assert cm_mod._session_entries(profile_dir) == []

    mgr = ChromiumProcessManager()
    browser = _make_browser()
    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=False,
            profile_name="prof_empty_sessions",
            preserve_session_tabs=True,
        )

    restored = working_dir / "Session_1"
    assert restored.is_file()
    assert restored.read_text(encoding="utf-8") == "tabs"


@pytest.mark.asyncio
async def test_chromium_manager_late_stop_skips_successor_data(tmp_path: Path) -> None:
    """Запоздалый stop не трогает сессию и backup преемника профиля."""
    profile_dir = tmp_path / "prof_successor"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("old", encoding="utf-8")

    mgr = ChromiumProcessManager()
    browser = _make_browser()
    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=False,
            profile_name="prof_successor",
            preserve_session_tabs=True,
        )

    # Преемник перехватил профиль и записал свою сессию
    (profile_dir / ".browser_stealth_session_owner").write_text("successor", encoding="utf-8")
    session_file.write_text("successor", encoding="utf-8")

    await mgr.stop(browser=browser, profile_path=profile_dir)

    assert session_file.read_text(encoding="utf-8") == "successor"
    assert not (profile_dir / ".browser_stealth_preserved_sessions").exists()


@pytest.mark.asyncio
async def test_chromium_manager_stop_resolves_redirected_profile_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stop разрешает путь профиля так же, как launch (например, UNC→локальный)."""
    local_dir = tmp_path / "local_profile"
    sessions_dir = local_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "Session_1").write_text("tabs", encoding="utf-8")

    def fake_resolve(path: object, *, create: bool = True) -> Path:
        return local_dir

    monkeypatch.setattr(
        "browser_stealth.launchers._chromium_manager.resolve_profile_dir",
        fake_resolve,
    )
    mgr = ChromiumProcessManager()
    browser = _make_browser()

    await mgr.stop(
        browser=browser,
        profile_path=r"\\server\share\prof",
        preserve_session_tabs=True,
    )

    backup = (
        local_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions" / "Session_1"
    )
    assert backup.is_file()


def test_chromium_manager_backup_failure_keeps_previous_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сбой копирования не удаляет прежнюю полную резервную копию сессии."""
    profile_dir = tmp_path / "prof_backup_fail"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "Session_1").write_text("new", encoding="utf-8")
    old_backup = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    old_backup.mkdir(parents=True)
    (old_backup / "Session_1").write_text("old", encoding="utf-8")

    def failing_copytree(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cm_mod.shutil, "copytree", failing_copytree)
    cm_mod._backup_preserved_sessions(profile_dir)

    assert (old_backup / "Session_1").read_text(encoding="utf-8") == "old"
    assert not (profile_dir / ".browser_stealth_preserved_sessions.tmp").exists()


def test_merge_extension_launch_args_preserves_independent_lists(tmp_path: Path) -> None:
    """Разрешённые и загружаемые расширения не смешиваются при объединении аргументов."""
    allowed_only = tmp_path / "allowed_only"
    loaded_only = tmp_path / "loaded_only"
    menu_dir = get_context_menu_extension_dir().resolve()
    args = [
        f"--disable-extensions-except={allowed_only}",
        f"--load-extension={loaded_only}",
    ]

    merged = merge_extension_launch_args(args, menu_dir)
    allowed_flag = next(a for a in merged if a.startswith("--disable-extensions-except="))
    load_flag = next(a for a in merged if a.startswith("--load-extension="))
    assert str(allowed_only.resolve()) in allowed_flag
    assert str(menu_dir) in allowed_flag
    assert str(loaded_only.resolve()) in load_flag
    assert str(menu_dir) in load_flag
    assert str(allowed_only.resolve()) not in load_flag
    assert str(loaded_only.resolve()) not in allowed_flag

    merged_load_only = merge_extension_launch_args([f"--load-extension={loaded_only}"], menu_dir)
    assert not any(a.startswith("--disable-extensions-except=") for a in merged_load_only)
    load_only_flag = next(a for a in merged_load_only if a.startswith("--load-extension="))
    assert str(loaded_only.resolve()) in load_only_flag
    assert str(menu_dir) in load_only_flag
