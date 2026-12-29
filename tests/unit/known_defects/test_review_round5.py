"""Регрессионные тесты на замечания CodeRabbit раунда 5 (PR #7)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.antidetect._clipboard_scripts import INSTALL_CLIPBOARD_HOOK_JS
from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
)
from browser_stealth.antidetect.context_menu_extension import (
    get_context_menu_extension_dir,
    get_context_menu_launch_args,
    merge_extension_launch_args,
)
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager
from browser_stealth.testing.assertions import assert_valid_price


def _extract_grant(script: str) -> str:
    match = re.search(r'__bsSystemCopyGrant = "([^"]+)"', script)
    assert match is not None
    return match.group(1)


def test_clipboard_hook_uses_saved_native_listeners_and_no_global_string() -> None:
    """Привилегированные обработчики ставятся через сохранённые нативные методы."""
    assert "nativeAddEventListener" in INSTALL_CLIPBOARD_HOOK_JS
    assert "nativeRemoveEventListener" in INSTALL_CLIPBOARD_HOOK_JS
    assert "addEventListenerSafe(document, 'contextmenu', onContextMenu, true)" in (
        INSTALL_CLIPBOARD_HOOK_JS
    )
    assert "addEventListenerSafe(btn, 'click'" in INSTALL_CLIPBOARD_HOOK_JS
    assert "document.addEventListener('contextmenu'" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "const value = String(" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "typeof text === 'string' ? text" in INSTALL_CLIPBOARD_HOOK_JS


@pytest.mark.asyncio
async def test_clipboard_token_not_authorized_for_other_page() -> None:
    """Изоляция одной страницы не выдаёт её токен другой странице контекста."""
    context = MagicMock()
    del context.send
    context.add_init_script = AsyncMock()
    context.evaluate = AsyncMock(return_value=True)

    page_a = MagicMock()
    del page_a.send
    page_a.context = context
    page_a.add_init_script = AsyncMock()
    page_a.evaluate = AsyncMock(return_value=True)

    page_b = MagicMock()
    del page_b.send
    page_b.context = context
    page_b.evaluate = AsyncMock(return_value=True)

    assert await apply_clipboard_isolation(page_a) is True
    token_a = _extract_grant(page_a.add_init_script.await_args.args[0])

    assert await copy_to_system_clipboard(page_b, "секрет") is False
    assert page_b.evaluate.await_count == 0
    scripts = [call.args[0] for call in page_a.add_init_script.await_args_list]
    assert all(json.dumps(token_a) in script for script in scripts)


@pytest.mark.asyncio
async def test_clipboard_concurrent_apply_uses_single_context_token() -> None:
    """Параллельная установка на две страницы контекста выбирает один токен."""
    context = MagicMock()
    del context.send
    context.add_init_script = AsyncMock()
    context.evaluate = AsyncMock(return_value=True)

    async def slow_init(script: str) -> None:
        await asyncio.sleep(0)

    page1 = MagicMock()
    del page1.send
    page1.context = context
    page1.add_init_script = AsyncMock(side_effect=slow_init)
    page1.evaluate = AsyncMock(return_value=True)

    page2 = MagicMock()
    del page2.send
    page2.context = context
    page2.add_init_script = AsyncMock(side_effect=slow_init)
    page2.evaluate = AsyncMock(return_value=True)

    results = await asyncio.gather(
        apply_clipboard_isolation(page1),
        apply_clipboard_isolation(page2),
    )
    assert list(results) == [True, True]
    assert _extract_grant(page1.add_init_script.await_args.args[0]) == _extract_grant(
        page2.add_init_script.await_args.args[0]
    )


def test_assert_valid_price_multiple_spaces_and_signed_space() -> None:
    """Несколько горизонтальных пробелов и пробел после знака сохраняют смысл цены."""
    with pytest.raises(AssertionError):
        assert_valid_price("1  499,50", max_value=1000.0)
    assert_valid_price("1  499,50", min_value=1000.0)

    with pytest.raises(AssertionError):
        assert_valid_price("- 10 ₽", min_value=0.0)
    with pytest.raises(AssertionError):
        assert_valid_price("-\u00a010 ₽", min_value=0.0)
    assert_valid_price("+ 10 ₽", min_value=0.0)


def test_context_menu_launch_args_merge_proxy_extension(tmp_path: Path) -> None:
    """Подключение меню копирования не теряет прокси-расширение."""
    proxy_dir = tmp_path / "proxy_ext"
    proxy_args = [
        f"--load-extension={proxy_dir}",
        f"--disable-extensions-except={proxy_dir}",
    ]
    menu_dir = get_context_menu_extension_dir().resolve()

    merged = get_context_menu_launch_args(existing_args=proxy_args)
    load_flags = [a for a in merged if a.startswith("--load-extension=")]
    excl_flags = [a for a in merged if a.startswith("--disable-extensions-except=")]
    assert len(load_flags) == 1
    assert len(excl_flags) == 1
    assert str(proxy_dir.resolve()) in load_flags[0]
    assert str(menu_dir) in load_flags[0]
    assert str(proxy_dir.resolve()) in excl_flags[0]
    assert str(menu_dir) in excl_flags[0]

    direct = merge_extension_launch_args(proxy_args, menu_dir)
    assert direct == merged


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
async def test_chromium_manager_backs_up_and_restores_preserved_session(
    tmp_path: Path,
) -> None:
    """Резервная копия сессии восстанавливается после очистки прежней версией."""
    profile_dir = tmp_path / "prof_backup"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("tabs", encoding="utf-8")

    mgr = ChromiumProcessManager()
    browser = _make_browser()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=False,
            profile_name="prof_backup",
            preserve_session_tabs=True,
        )

    await mgr.stop(browser=browser, profile_path=profile_dir)
    backup_file = (
        profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions" / "Session_1"
    )
    assert backup_file.is_file()
    assert id(browser) not in mgr._preserved_browsers

    # Имитируем очистку сессии прежней версией ChromiumProcessManager
    shutil.rmtree(sessions_dir)
    assert not session_file.exists()

    with (
        patch("nodriver.start", new=AsyncMock(return_value=browser)),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        await mgr.launch(
            profile_path=profile_dir,
            headless=False,
            profile_name="prof_backup",
            preserve_session_tabs=True,
        )

    assert session_file.exists()
    assert session_file.read_text(encoding="utf-8") == "tabs"


@pytest.mark.asyncio
async def test_chromium_manager_failed_launch_does_not_mark_preserved(tmp_path: Path) -> None:
    """Неудачный запуск с preserve_session_tabs не меняет политику остановки."""
    profile_dir = tmp_path / "prof_failed"
    mgr = ChromiumProcessManager()

    with (
        patch("nodriver.start", new=AsyncMock(side_effect=RuntimeError("boom"))),
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(RuntimeError):
            await mgr.launch(
                profile_path=profile_dir,
                headless=False,
                preserve_session_tabs=True,
            )

    assert profile_dir.resolve() not in mgr._preserved_profiles
    assert mgr._preserved_browsers == set()


@pytest.mark.asyncio
async def test_chromium_manager_stop_skips_cleanup_when_profile_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Запоздалая остановка не очищает профиль, занятый преемником."""
    profile_dir = tmp_path / "prof_busy"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "Session_1"
    session_file.write_text("tabs", encoding="utf-8")

    monkeypatch.setattr(
        "browser_stealth.launchers._chromium_manager.is_profile_locked",
        lambda path: True,
    )
    mgr = ChromiumProcessManager()
    browser = _make_browser()

    await mgr.stop(browser=browser, profile_path=profile_dir)
    assert session_file.exists()
