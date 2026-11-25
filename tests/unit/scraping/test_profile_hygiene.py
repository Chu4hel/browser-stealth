"""Тесты для browser_stealth.profiles.hygiene (sanitize_profile, sanitize_profile_crash_state, is_profile_locked)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from browser_stealth import ProfileManager, nodriver, profiles
from browser_stealth.profiles.hygiene import (
    is_profile_locked,
    sanitize_profile,
    sanitize_profile_crash_state,
)


def _create_symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    """Создаёт symlink либо пропускает тест, если среда его не поддерживает."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except FileExistsError:
        raise
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Создание символической ссылки недоступно: {exc}")


def _create_directory_junction(link: Path, target: Path) -> None:
    """Создаёт Windows junction без требования административных прав."""
    if os.name != "nt":
        pytest.skip("Junction поддерживается только в Windows")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"Создание junction недоступно: {result.stderr.strip()}")


def test_hygiene_exports_and_aliases() -> None:
    """Проверяет корректность экспорта и идентичность алиасов функций санитайзинга."""
    assert sanitize_profile is profiles.sanitize_profile
    assert sanitize_profile is nodriver.sanitize_profile
    assert sanitize_profile_crash_state is profiles.sanitize_profile_crash_state
    assert sanitize_profile_crash_state is nodriver.sanitize_profile_crash_state
    assert is_profile_locked is profiles.is_profile_locked
    assert is_profile_locked is nodriver.is_profile_locked


def test_sanitize_profile_non_existent(tmp_path: Path) -> None:
    """Проверяет обработку несуществующей директории профиля."""
    non_existent = tmp_path / "does_not_exist"
    assert sanitize_profile(non_existent) is False
    assert sanitize_profile_crash_state(non_existent) is False


def test_sanitize_profile_resets_crash_flags_and_sessions(tmp_path: Path) -> None:
    """Проверяет сброс флагов аварии в Preferences, Local State и удаление папок сессий."""
    profile_dir = tmp_path / "chrome_user_data"
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True)

    # Создаем Preferences с флагами аварийного завершения
    prefs_file = default_dir / "Preferences"
    initial_prefs = {
        "profile": {
            "exit_type": "Crashed",
            "exited_cleanly": False,
        },
        "session": {
            "restore_on_startup": 4,
            "restore_after_crash": True,
        },
    }
    with open(prefs_file, "w", encoding="utf-8") as f:
        json.dump(initial_prefs, f)

    # Создаем Local State с флагом падения и перезапуска
    local_state_file = profile_dir / "Local State"
    local_state_data = {
        "profile": {
            "info_cache": {
                "Default": {
                    "exit_type": "Crashed",
                    "exited_cleanly": False,
                }
            }
        },
        "was": {
            "restarted": True,
        },
    }
    local_state_file.write_text(json.dumps(local_state_data), encoding="utf-8")

    # Создаем папки и файлы сессий
    sessions_dir = default_dir / "Sessions"
    sessions_dir.mkdir()
    (sessions_dir / "Session_12345").write_text("session data")
    (sessions_dir / "Tabs_12345").write_text("tabs data")

    (default_dir / "Session_old").write_text("old session")
    (default_dir / "Tabs_old").write_text("old tabs")
    (default_dir / "Current Session").write_text("current session")
    (default_dir / "Current Tabs").write_text("current tabs")
    (default_dir / "Last Session").write_text("last session")
    (default_dir / "Last Tabs").write_text("last tabs")

    # Файл, который НЕ должен быть удален (например, куки или история)
    (default_dir / "History").write_text("history data")

    # Вызываем санитайзинг
    result = sanitize_profile_crash_state(profile_dir)
    assert result is True

    # Проверяем, что Preferences обновлены
    with open(prefs_file, encoding="utf-8") as f:
        updated_prefs = json.load(f)

    assert updated_prefs["profile"]["exit_type"] == "Normal"
    assert updated_prefs["profile"]["exited_cleanly"] is True
    assert updated_prefs["session"]["restore_on_startup"] == 1
    assert updated_prefs["session"]["restore_after_crash"] is False

    # Проверяем, что Local State очищен от маркеров падения
    updated_local_state = json.loads(local_state_file.read_text(encoding="utf-8"))
    assert updated_local_state["profile"]["info_cache"]["Default"]["exit_type"] == "Normal"
    assert updated_local_state["was"]["restarted"] is False

    # Проверяем, что артефакты сессий удалены
    assert not sessions_dir.exists()
    assert not (default_dir / "Session_old").exists()
    assert not (default_dir / "Tabs_old").exists()
    assert not (default_dir / "Current Session").exists()
    assert not (default_dir / "Current Tabs").exists()
    assert not (default_dir / "Last Session").exists()
    assert not (default_dir / "Last Tabs").exists()

    # Обычные файлы остались нетронутыми
    assert (default_dir / "History").exists()


def test_sanitize_profile_via_profile_manager(tmp_path: Path) -> None:
    """Проверяет сброс флагов через ProfileManager."""
    profile_dir = tmp_path / "pm_profile"
    profile_dir.mkdir()
    prefs_file = profile_dir / "Preferences"
    prefs_file.write_text(json.dumps({"profile": {"exit_type": "Crashed"}}))

    res = ProfileManager.sanitize_profile(profile_dir, profile_dir_name="")
    assert res is True

    updated = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert updated["profile"]["exit_type"] == "Normal"
    assert updated["profile"]["exited_cleanly"] is True


def test_is_profile_locked(tmp_path: Path, mocker: MockerFixture) -> None:
    """Проверяет детекцию блокировок профиля процессами Chromium."""
    profile_dir = tmp_path / "test_locked_profile"
    assert is_profile_locked(profile_dir) is False

    profile_dir.mkdir()
    assert is_profile_locked(profile_dir) is False

    lock_file = profile_dir / "lockfile"
    lock_file.write_text("1")
    # Без удержания блокировки процессом
    assert is_profile_locked(profile_dir) is False

    # При удержании процесса другим инстансом Chromium (PermissionError/OSError)
    mocker.patch("builtins.open", side_effect=PermissionError("Locked by another process"))
    assert is_profile_locked(profile_dir) is True


@pytest.mark.parametrize(
    "profile_dir_name",
    [
        pytest.param(".", id="current-dir"),
        pytest.param("..", id="parent-dir"),
        pytest.param("../Default", id="traversal"),
        pytest.param("Default/../Other", id="nested-traversal"),
        pytest.param("Default/./Nested", id="current-component"),
        pytest.param("Default//Nested", id="empty-component"),
        pytest.param("/absolute/profile", id="absolute"),
        pytest.param(r"C:\outside", id="windows-absolute"),
        pytest.param("C:outside", id="windows-drive-relative"),
        pytest.param("Nested/C:outside", id="nested-windows-drive-relative"),
        pytest.param("Nested/C:/outside", id="nested-windows-absolute"),
        pytest.param(r"\\server\share\profile", id="unc"),
        pytest.param("Default\x00junk", id="nul"),
    ],
)
def test_sanitize_profile_rejects_invalid_profile_dir_before_mutations(
    tmp_path: Path, profile_dir_name: str
) -> None:
    """Абсолютный путь и traversal возвращают False без изменений профиля."""
    profile_dir = tmp_path / "profile"
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True)
    prefs_file = default_dir / "Preferences"
    local_state_file = profile_dir / "Local State"
    sessions_dir = default_dir / "Sessions"
    sessions_dir.mkdir()
    session_file = sessions_dir / "Session_123"
    initial_prefs = '{"profile": {"exit_type": "Crashed", "exited_cleanly": false}}'
    initial_local_state = '{"was": {"restarted": true}}'
    prefs_file.write_text(initial_prefs, encoding="utf-8")
    local_state_file.write_text(initial_local_state, encoding="utf-8")
    session_file.write_text("session", encoding="utf-8")

    result = sanitize_profile(profile_dir, profile_dir_name=profile_dir_name)

    assert result is False
    assert prefs_file.read_text(encoding="utf-8") == initial_prefs
    assert local_state_file.read_text(encoding="utf-8") == initial_local_state
    assert session_file.read_text(encoding="utf-8") == "session"


def test_sanitize_profile_accepts_empty_profile_dir_name(tmp_path: Path) -> None:
    """Пустое имя профиля сохраняет режим очистки корня user-data-dir."""
    profile_dir = tmp_path / "profile"
    sessions_dir = profile_dir / "Sessions"
    sessions_dir.mkdir(parents=True)
    prefs_file = profile_dir / "Preferences"
    prefs_file.write_text('{"profile": {"exit_type": "Crashed"}}', encoding="utf-8")
    (sessions_dir / "Session_123").write_text("session", encoding="utf-8")
    root_session = profile_dir / "Session_old"
    root_session.write_text("old", encoding="utf-8")

    result = sanitize_profile(profile_dir, profile_dir_name="")

    assert result is True
    updated = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert updated["profile"]["exit_type"] == "Normal"
    assert updated["profile"]["exited_cleanly"] is True
    assert not sessions_dir.exists()
    assert not root_session.exists()


def test_sanitize_profile_skips_outside_preferences_and_local_state_links(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Ссылки Preferences и Local State не читаются и не перезаписываются."""
    profile_dir = tmp_path / "profile"
    default_dir = profile_dir / "Default"
    outside = tmp_path / "outside"
    default_dir.mkdir(parents=True)
    outside.mkdir()
    outside_prefs = outside / "Preferences"
    outside_local_state = outside / "Local State"
    initial_prefs = '{"profile": {"exit_type": "Crashed", "exited_cleanly": false}}'
    initial_local_state = '{"was": {"restarted": true}}'
    outside_prefs.write_text(initial_prefs, encoding="utf-8")
    outside_local_state.write_text(initial_local_state, encoding="utf-8")
    prefs_link = default_dir / "Preferences"
    local_state_link = profile_dir / "Local State"
    _create_symlink(prefs_link, outside_prefs)
    _create_symlink(local_state_link, outside_local_state)
    caplog.set_level("WARNING", logger="browser_stealth.profiles.hygiene")

    result = sanitize_profile(profile_dir)

    assert result is True
    assert prefs_link.is_symlink()
    assert local_state_link.is_symlink()
    assert outside_prefs.read_text(encoding="utf-8") == initial_prefs
    assert outside_local_state.read_text(encoding="utf-8") == initial_local_state
    assert "небезопасный" in caplog.text


def test_sanitize_profile_skips_linked_profile_directory(tmp_path: Path) -> None:
    """Ссылка в родительском компоненте профиля блокирует все дочерние пути."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "outside"
    outside_prefs = outside / "Preferences"
    outside_session = outside / "Sessions" / "Session_123"
    outside_glob = outside / "Session_old"
    profile_dir.mkdir()
    for file_path, data in (
        (outside_prefs, '{"profile": {"exit_type": "Crashed"}}'),
        (outside_session, "session"),
        (outside_glob, "old"),
    ):
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(data, encoding="utf-8")
    profile_link = profile_dir / "Profile"
    _create_symlink(profile_link, outside, target_is_directory=True)

    result = sanitize_profile(profile_dir, profile_dir_name="Profile")

    assert result is True
    assert profile_link.is_symlink()
    assert outside_prefs.exists()
    assert outside_session.read_text(encoding="utf-8") == "session"
    assert outside_glob.read_text(encoding="utf-8") == "old"


def test_sanitize_profile_skips_outside_sessions_link(tmp_path: Path) -> None:
    """Каталог Sessions-symlink не обходится и не удаляется."""
    profile_dir = tmp_path / "profile"
    default_dir = profile_dir / "Default"
    outside = tmp_path / "outside_sessions"
    default_dir.mkdir(parents=True)
    outside.mkdir()
    outside_file = outside / "Session_123"
    outside_file.write_text("outside", encoding="utf-8")
    sessions_link = default_dir / "Sessions"
    _create_symlink(sessions_link, outside, target_is_directory=True)

    result = sanitize_profile(profile_dir)

    assert result is True
    assert sessions_link.is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "outside"


def test_sanitize_profile_preserves_nested_sessions_link(tmp_path: Path) -> None:
    """Безопасный файл сессии удаляется, а вложенная ссылка сохраняется."""
    profile_dir = tmp_path / "profile"
    sessions_dir = profile_dir / "Default" / "Sessions"
    outside = tmp_path / "outside"
    sessions_dir.mkdir(parents=True)
    outside.mkdir()
    outside_file = outside / "sentinel"
    outside_file.write_text("outside", encoding="utf-8")
    regular_file = sessions_dir / "Session_regular"
    regular_file.write_text("regular", encoding="utf-8")
    session_link = sessions_dir / "Session_link"
    _create_symlink(session_link, outside_file)

    result = sanitize_profile(profile_dir)

    assert result is True
    assert not regular_file.exists()
    assert session_link.is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "outside"
    assert sessions_dir.exists()


def test_sanitize_profile_skips_outside_glob_links(tmp_path: Path) -> None:
    """Ссылочные файлы и каталоги среди Session_*/Tabs_* сохраняются."""
    profile_dir = tmp_path / "profile"
    default_dir = profile_dir / "Default"
    outside = tmp_path / "outside"
    default_dir.mkdir(parents=True)
    outside.mkdir()
    outside_file = outside / "sentinel"
    outside_file.write_text("outside", encoding="utf-8")
    outside_dir = outside / "directory"
    outside_dir.mkdir()
    nested_file = outside_dir / "nested"
    nested_file.write_text("nested", encoding="utf-8")
    file_link = default_dir / "Session_link"
    dir_link = default_dir / "Tabs_link"
    _create_symlink(file_link, outside_file)
    _create_symlink(dir_link, outside_dir, target_is_directory=True)

    result = sanitize_profile(profile_dir)

    assert result is True
    assert file_link.is_symlink()
    assert dir_link.is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "outside"
    assert nested_file.read_text(encoding="utf-8") == "nested"


def test_sanitize_profile_preserves_link_inside_glob_directory(tmp_path: Path) -> None:
    """Рекурсивное удаление артефакта не проходит через вложенную ссылку."""
    profile_dir = tmp_path / "profile"
    session_dir = profile_dir / "Default" / "Session_directory"
    outside = tmp_path / "outside"
    session_dir.mkdir(parents=True)
    outside.mkdir()
    outside_file = outside / "sentinel"
    outside_file.write_text("outside", encoding="utf-8")
    regular_file = session_dir / "data"
    regular_file.write_text("regular", encoding="utf-8")
    nested_link = session_dir / "outside"
    _create_symlink(nested_link, outside, target_is_directory=True)

    result = sanitize_profile(profile_dir)

    assert result is True
    assert not regular_file.exists()
    assert nested_link.is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "outside"
    assert session_dir.exists()


def test_sanitize_profile_skips_windows_junction(tmp_path: Path) -> None:
    """Junction каталога Default не даёт доступ к внешним данным профиля."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "outside"
    outside_prefs = outside / "Preferences"
    outside_session = outside / "Sessions" / "Session_123"
    outside_glob = outside / "Session_old"
    profile_dir.mkdir()
    for file_path, data in (
        (outside_prefs, '{"profile": {"exit_type": "Crashed"}}'),
        (outside_session, "session"),
        (outside_glob, "old"),
    ):
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(data, encoding="utf-8")
    default_junction = profile_dir / "Default"
    _create_directory_junction(default_junction, outside)

    result = sanitize_profile(profile_dir)

    assert result is True
    assert os.path.lexists(default_junction)
    assert outside_prefs.exists()
    assert outside_session.read_text(encoding="utf-8") == "session"
    assert outside_glob.read_text(encoding="utf-8") == "old"


def test_sanitize_profile_rechecks_preferences_before_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повторная проверка перед записью не меняет файл, заменённый ссылкой."""
    profile_dir = tmp_path / "profile"
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True)
    prefs_file = default_dir / "Preferences"
    prefs_file.write_text('{"profile": {"exit_type": "Crashed"}}', encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_prefs = outside / "Preferences"
    initial_outside = '{"sentinel": true}'
    outside_prefs.write_text(initial_outside, encoding="utf-8")
    original_read_text = Path.read_text
    replaced = False

    def read_text_and_replace(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        nonlocal replaced
        content = original_read_text(path, encoding=encoding, errors=errors)
        if path == prefs_file and not replaced:
            replaced = True
            prefs_file.unlink()
            _create_symlink(prefs_file, outside_prefs)
        return content

    monkeypatch.setattr(Path, "read_text", read_text_and_replace)

    result = sanitize_profile(profile_dir, clear_sessions=False)

    assert result is True
    assert prefs_file.is_symlink()
    assert outside_prefs.read_text(encoding="utf-8") == initial_outside
