"""Регрессионные тесты на замечания CodeRabbit раунда 7 (PR #7)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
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
    get_isolated_clipboard_text,
    set_isolated_clipboard_text,
)
from browser_stealth.launchers import _chromium_manager as cm_mod
from browser_stealth.launchers._chromium_manager import ChromiumProcessManager


def _run_hook_in_node(prelude: str = "") -> dict[str, bool]:
    """Выполняет установку JS-хука в Node дважды и возвращает результат."""
    hook_src = INSTALL_CLIPBOARD_HOOK_JS.replace("__BS_SYSTEM_COPY_GRANT__", "test-grant")
    script = (
        "global.window = {};\n"
        + prelude
        + "\nconst src = "
        + json.dumps(hook_src)
        + ";\n"
        + "const first = eval(src);\n"
        + "const second = eval(src);\n"
        + "console.log(JSON.stringify({"
        + "first: first === true, second: second === true, "
        + "installed: window.__clipboardHookInstalled === true, "
        + "ready: window.__clipboardHookReady === true"
        + "}));\n"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    parsed: dict[str, bool] = json.loads(proc.stdout)
    return parsed


def test_clipboard_hook_retry_after_partial_install_returns_false() -> None:
    """Повторный запуск хука после частичного сбоя не подтверждает готовность."""
    if shutil.which("node") is None:
        pytest.skip("Node.js недоступен")
    prelude = (
        "Object.defineProperty(window, '__bsEnableSystemCopyMenu', "
        "{ value: () => true, configurable: false, writable: false });"
    )
    result = _run_hook_in_node(prelude)
    assert result == {"first": False, "second": False, "installed": False, "ready": False}


def test_clipboard_hook_success_marks_ready_once() -> None:
    """Успешная установка хука выставляет готовность и подтверждается повторно."""
    if shutil.which("node") is None:
        pytest.skip("Node.js недоступен")
    result = _run_hook_in_node()
    assert result == {"first": True, "second": True, "installed": True, "ready": True}


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_refuses_unregistered_target() -> None:
    """Незарегистрированная страница не получает запись в системный буфер."""
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    assert await copy_to_system_clipboard(page, "секрет") is False
    page.evaluate.assert_not_called()


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_refuses_after_failed_isolation() -> None:
    """После неудачной установки изоляции запись в системный буфер запрещена."""
    page = MagicMock()
    del page.send
    del page.execute_cdp_cmd
    del page.execute_script
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=False)

    assert await apply_clipboard_isolation(page) is False
    page.evaluate.reset_mock()
    assert await copy_to_system_clipboard(page, "секрет") is False
    page.evaluate.assert_not_called()


def test_copy_to_system_clipboard_js_requires_isolation_token() -> None:
    """JS-скрипт не вызывает непомеченный Clipboard API без токена изоляции."""
    assert "navigator.clipboard" not in COPY_TO_SYSTEM_CLIPBOARD_JS
    assert "__bsCopyToSystemClipboard" in COPY_TO_SYSTEM_CLIPBOARD_JS
    assert "return false;" in COPY_TO_SYSTEM_CLIPBOARD_JS


def _make_selenium_driver(execute_script_result: object) -> MagicMock:
    driver = MagicMock()
    del driver.send
    del driver.evaluate
    del driver.add_init_script
    driver.execute_cdp_cmd = MagicMock()
    driver.execute_script = MagicMock(return_value=execute_script_result)
    return driver


@pytest.mark.asyncio
async def test_selenium_hook_install_wraps_script_in_return() -> None:
    """Установка хука в Selenium возвращает hookReady через return."""
    driver = _make_selenium_driver(True)

    assert await apply_clipboard_isolation(driver) is True
    script = driver.execute_script.call_args.args[0]
    assert script.startswith("return ")
    assert script.rstrip().endswith(";")


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [False, None])
async def test_selenium_hook_install_failure_does_not_grant_token(result: object) -> None:
    """Без подтверждения hookReady в Selenium токен не выдаётся."""
    driver = _make_selenium_driver(result)

    assert await apply_clipboard_isolation(driver) is False
    assert await copy_to_system_clipboard(driver, "секрет") is False


@pytest.mark.asyncio
async def test_selenium_isolated_clipboard_scripts_wrap_in_return() -> None:
    """Изолированный буфер в Selenium возвращает значения скриптов."""
    driver = MagicMock()
    del driver.evaluate
    driver.execute_script = MagicMock(return_value=True)

    assert await set_isolated_clipboard_text(driver, "секрет") is True
    assert driver.execute_script.call_args.args[0].startswith("return ")

    driver.execute_script = MagicMock(return_value="секрет")
    assert await get_isolated_clipboard_text(driver) == "секрет"
    assert driver.execute_script.call_args.args[0].startswith("return ")


def test_session_restore_failure_rolls_back_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сбой восстановления сессии удаляет частично записанные файлы."""
    profile_dir = tmp_path / "prof_restore_rollback"
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("s1", encoding="utf-8")
    (backup_sessions / "Tabs_1").write_text("t1", encoding="utf-8")

    original_copy = cm_mod._copy_session_entries

    def failing_copy(source_root: Path, target_root: Path, entries: list[Path]) -> None:
        if target_root == profile_dir:
            partial = profile_dir / "Default" / "Sessions" / "Session_1"
            partial.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text("partial", encoding="utf-8")
            raise OSError("disk full")
        original_copy(source_root, target_root, entries)

    monkeypatch.setattr(cm_mod, "_copy_session_entries", failing_copy)

    with pytest.raises(OSError, match="disk full"):
        cm_mod._restore_preserved_sessions_if_needed(profile_dir)

    assert not (profile_dir / "Default" / "Sessions" / "Session_1").exists()
    assert not (profile_dir / ".browser_stealth_preserved_sessions.restore").exists()


@pytest.mark.asyncio
async def test_launch_stops_when_session_restore_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка восстановления сессии прерывает launch до старта браузера."""
    profile_dir = tmp_path / "prof_restore_launch"
    profile_dir.mkdir()
    mgr = ChromiumProcessManager()

    def failing_restore(path: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cm_mod, "_restore_preserved_sessions_if_needed", failing_restore)
    with (
        patch("nodriver.start", new=AsyncMock()) as start,
        patch("browser_stealth.launchers.nodriver.ensure_local_no_proxy"),
    ):
        with pytest.raises(OSError, match="disk full"):
            await mgr.launch(
                profile_path=profile_dir,
                headless=True,
                preserve_session_tabs=True,
                browser_executable_path=Path("chrome"),
            )
    start.assert_not_called()


@pytest.mark.asyncio
async def test_launch_marker_write_failure_prevents_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка записи маркера владельца прерывает launch до старта браузера."""
    profile_dir = tmp_path / "prof_marker_fail"
    profile_dir.mkdir()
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
                browser_executable_path=Path("chrome"),
            )
    start.assert_not_called()
    assert profile_dir.resolve() not in mgr._launch_tokens


def test_backup_replace_failure_restores_previous_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сбой замены резервной копии сохраняет прежнюю копию сессии."""
    profile_dir = tmp_path / "prof_backup_replace_fail"
    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "Session_1").write_text("new", encoding="utf-8")
    old_backup = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    old_backup.mkdir(parents=True)
    (old_backup / "Session_1").write_text("old", encoding="utf-8")

    original_replace = Path.replace

    def failing_replace(self: Path, target: Path) -> Path:
        if (
            self.name == ".browser_stealth_preserved_sessions.tmp"
            and Path(target).name == ".browser_stealth_preserved_sessions"
        ):
            raise OSError("locked")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)
    cm_mod._backup_preserved_sessions(profile_dir)

    backup_dir = profile_dir / ".browser_stealth_preserved_sessions"
    restored = backup_dir / "Default" / "Sessions" / "Session_1"
    assert restored.read_text(encoding="utf-8") == "old"
    assert not (profile_dir / ".browser_stealth_preserved_sessions.tmp").exists()
    assert not (profile_dir / ".browser_stealth_preserved_sessions.old").exists()


def test_restore_recovers_previous_backup_after_interrupted_rename(tmp_path: Path) -> None:
    """Прерванная замена копии восстанавливается при следующем запуске."""
    profile_dir = tmp_path / "prof_backup_old_recover"
    old_sessions = profile_dir / ".browser_stealth_preserved_sessions.old" / "Default" / "Sessions"
    old_sessions.mkdir(parents=True)
    (old_sessions / "Session_1").write_text("old", encoding="utf-8")

    cm_mod._restore_preserved_sessions_if_needed(profile_dir)

    restored = profile_dir / "Default" / "Sessions" / "Session_1"
    assert restored.read_text(encoding="utf-8") == "old"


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
async def test_late_stop_of_previous_browser_skips_successor_profile(
    tmp_path: Path,
) -> None:
    """Запоздалый stop предыдущего браузера не сохраняет сессию профиля преемника."""
    profile_dir = tmp_path / "prof_successor_owner"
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
            preserve_session_tabs=True,
            browser_executable_path=Path("chrome"),
        )
        await mgr.launch(
            profile_path=profile_dir,
            headless=True,
            preserve_session_tabs=False,
            browser_executable_path=Path("chrome"),
        )

    sessions = profile_dir / "Default" / "Sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "Session_1").write_text("successor", encoding="utf-8")

    await mgr.stop(browser=browser_a, profile_path=profile_dir)

    assert (sessions / "Session_1").read_text(encoding="utf-8") == "successor"
    assert not (profile_dir / ".browser_stealth_preserved_sessions").exists()


def _extract_grant(script: str) -> str:
    match = re.search(r'__bsSystemCopyGrant = "([^"]+)"', script)
    assert match is not None
    return match.group(1)


@pytest.mark.asyncio
async def test_clipboard_concurrent_apply_without_context_uses_single_token() -> None:
    """Параллельная установка на цель без .context выбирает один токен."""
    context = MagicMock()
    del context.send
    del context.context

    async def slow_init(script: str) -> None:
        await asyncio.sleep(0)

    context.add_init_script = AsyncMock(side_effect=slow_init)
    context.evaluate = AsyncMock(return_value=True)

    results = await asyncio.gather(
        apply_clipboard_isolation(context),
        apply_clipboard_isolation(context),
    )

    assert list(results) == [True, True]
    grants = [_extract_grant(call.args[0]) for call in context.add_init_script.await_args_list]
    assert len(grants) == 2
    assert grants[0] == grants[1]


@pytest.mark.asyncio
async def test_clipboard_failed_install_reuses_registered_token() -> None:
    """Зарегистрированный init-скрипт сохраняет токен для повторной установки."""
    context = MagicMock()
    del context.send
    del context.context
    del context.execute_cdp_cmd
    del context.execute_script
    context.add_init_script = AsyncMock()
    context.evaluate = AsyncMock(return_value=False)

    assert await apply_clipboard_isolation(context) is False
    first_token = _extract_grant(context.add_init_script.await_args.args[0])

    context.evaluate = AsyncMock(return_value=True)
    assert await apply_clipboard_isolation(context) is True
    second_token = _extract_grant(context.add_init_script.await_args.args[0])

    assert first_token == second_token
    assert await copy_to_system_clipboard(context, "секрет") is True
    assert json.dumps(first_token) in context.evaluate.await_args.args[0]


def test_failed_backup_removal_marks_snapshot_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сбой удаления снимка сессии помечает его недействительным и блокирует восстановление."""
    profile_dir = tmp_path / "prof_backup_invalid"
    backup_sessions = profile_dir / ".browser_stealth_preserved_sessions" / "Default" / "Sessions"
    backup_sessions.mkdir(parents=True)
    (backup_sessions / "Session_1").write_text("old", encoding="utf-8")
    backup_dir = profile_dir / ".browser_stealth_preserved_sessions"

    original_rmtree = cm_mod.shutil.rmtree

    def failing_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if Path(path) == backup_dir:
            raise OSError("locked")
        original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(cm_mod.shutil, "rmtree", failing_rmtree)
    cm_mod._remove_preserved_sessions_backup(profile_dir)

    assert (backup_dir / ".invalid").exists()

    cm_mod._restore_preserved_sessions_if_needed(profile_dir)
    assert not (profile_dir / "Default" / "Sessions" / "Session_1").exists()

    sessions_dir = profile_dir / "Default" / "Sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    (sessions_dir / "Session_1").write_text("new", encoding="utf-8")
    cm_mod._backup_preserved_sessions(profile_dir)

    new_backup = backup_dir / "Default" / "Sessions" / "Session_1"
    assert new_backup.read_text(encoding="utf-8") == "new"
    assert not (backup_dir / ".invalid").exists()
