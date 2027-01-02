"""Регрессионные тесты исправлений код-ревью для профилей браузеров."""

from __future__ import annotations

import os
import sqlite3
import stat
import warnings
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from browser_stealth.exceptions import StorageError
from browser_stealth.profiles import hygiene
from browser_stealth.profiles import portability as portability_module
from browser_stealth.profiles.hygiene import is_profile_locked, sanitize_profile
from browser_stealth.profiles.manager import ProfileManager
from browser_stealth.profiles.models import BrowserProfile, CookieData
from browser_stealth.profiles.portability import (
    export_transfer_archive,
    validate_transfer_archive,
)
from browser_stealth.profiles.registry import ProfileRegistry
from browser_stealth.profiles.rotation import RoundRobinRotation, StickyAffinityRotation
from browser_stealth.profiles.storage import (
    _normalize_save_path,
    load_profile_from_file,
    save_profile_to_file,
)


@dataclass
class _Profile:
    name: str
    success_count: int = 0
    last_used_at: float = 0.0


def _sample_profile() -> BrowserProfile:
    return BrowserProfile(
        engine_origin="playwright",
        cookies=[CookieData(name="auth", value="token123", domain=".test.org")],
    )


def _simulate_singleton_symlink(
    monkeypatch: pytest.MonkeyPatch,
    link: Path,
    target: str,
) -> None:
    """Подменяет lstat/lexists/readlink для POSIX-симлинка без прав ОС."""
    original_lstat = Path.lstat

    def fake_lstat(self: Path) -> Any:
        if self == link:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original_lstat(self)

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    original_lexists = os.path.lexists
    monkeypatch.setattr(
        hygiene.os.path,
        "lexists",
        lambda path: True if Path(path) == link else original_lexists(path),
    )
    monkeypatch.setattr(hygiene.os, "readlink", lambda path: target)


def test_singleton_symlink_uses_lstat_and_parses_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Висячий SingletonLock на мёртвый pid не считается блокировкой."""
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    link = profile_dir / "SingletonLock"
    _simulate_singleton_symlink(monkeypatch, link, "ru-host-424242")

    monkeypatch.setattr(hygiene, "_process_alive", lambda pid: False)
    assert is_profile_locked(profile_dir) is False

    monkeypatch.setattr(hygiene, "_process_alive", lambda pid: pid == 424242)
    assert is_profile_locked(profile_dir) is True
    assert hygiene._parse_singleton_pid("ru-host-424242") == 424242
    assert hygiene._parse_singleton_pid("host-without-pid") is None


def test_read_only_lockfile_does_not_report_locked(tmp_path: Path) -> None:
    """Read-only lockfile не даёт ложное срабатывание из-за r+b."""
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    lock_file = profile_dir / "lockfile"
    lock_file.write_text("1", encoding="utf-8")
    os.chmod(lock_file, stat.S_IREAD)
    try:
        assert is_profile_locked(profile_dir) is False
    finally:
        os.chmod(lock_file, stat.S_IREAD | stat.S_IWRITE)


def test_sanitize_profile_respects_profile_dir_name(tmp_path: Path) -> None:
    """При profile_dir_name='Profile 1' файлы Default не изменяются."""
    root = tmp_path / "user-data"
    default_dir = root / "Default"
    profile_dir = root / "Profile 1"
    default_dir.mkdir(parents=True)
    profile_dir.mkdir()
    default_prefs = default_dir / "Preferences"
    profile_prefs = profile_dir / "Preferences"
    crashed = '{"profile": {"exit_type": "Crashed", "exited_cleanly": false}}'
    default_prefs.write_text(crashed, encoding="utf-8")
    profile_prefs.write_text(crashed, encoding="utf-8")
    default_sessions = default_dir / "Sessions"
    default_sessions.mkdir()
    (default_sessions / "Session_1").write_text("keep", encoding="utf-8")

    assert sanitize_profile(root, profile_dir_name="Profile 1") is True

    assert default_prefs.read_text(encoding="utf-8") == crashed
    assert (default_sessions / "Session_1").exists()
    updated = profile_prefs.read_text(encoding="utf-8")
    assert '"exit_type": "Normal"' in updated


def test_sanitize_profile_skips_locked_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Заблокированный профиль не изменяется и возвращает False."""
    root = tmp_path / "profile"
    default_dir = root / "Default"
    default_dir.mkdir(parents=True)
    prefs = default_dir / "Preferences"
    prefs.write_text('{"profile": {"exit_type": "Crashed"}}', encoding="utf-8")
    monkeypatch.setattr(hygiene, "is_profile_locked", lambda _path: True)

    assert sanitize_profile(root) is False
    assert prefs.read_text(encoding="utf-8") == '{"profile": {"exit_type": "Crashed"}}'


def test_normalize_save_path_appends_suffix_and_load_matches(tmp_path: Path) -> None:
    """Чужое расширение не подменяется; load ищет дописанный .chprofile."""
    assert _normalize_save_path(Path("backup/profile.old")) == Path("backup/profile.old.chprofile")
    backup = tmp_path / "backup"
    backup.mkdir()
    requested = backup / "profile.old"
    saved = save_profile_to_file(_sample_profile(), requested)

    assert saved == backup / "profile.old.chprofile"
    assert not requested.exists()
    assert load_profile_from_file(requested) == _sample_profile()


@pytest.mark.asyncio
async def test_registry_rejects_broad_secret_metadata_keys(tmp_path: Path) -> None:
    """Секретные ключи метаданных отсекаются шире, чем только password."""
    registry = ProfileRegistry(tmp_path / "profiles.db")
    for index, key in enumerate(("api_key", "access_token", "client_secret", "session_cookie")):
        profile_dir = tmp_path / f"profile-{index}"
        profile_dir.mkdir()
        with pytest.raises(ValidationError):
            await registry.create_profile(
                f"id-{index}",
                profile_dir=profile_dir,
                fingerprint_metadata={key: "value"},
            )


@pytest.mark.asyncio
async def test_registry_checks_lock_outside_write_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Проверка блокировки профиля выполняется вне BEGIN IMMEDIATE."""
    registry = ProfileRegistry(tmp_path / "profiles.db")
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    await registry.create_profile("p1", profile_dir=profile_dir)

    def probe_lock(_path: Path) -> bool:
        conn = sqlite3.connect(str(registry.db_path), timeout=1.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
        finally:
            conn.close()
        return True

    monkeypatch.setattr("browser_stealth.profiles.registry.is_profile_locked", probe_lock)

    loaded = await registry.get_profile("p1")
    assert loaded.chromium_locked is True
    listed = await registry.list_profiles()
    assert listed[0].chromium_locked is True


def test_portability_rejects_duplicates_total_size_and_limits_before_crc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Дубликаты, суммарный размер и лимиты проверяются до чтения/CRC."""
    duplicate = tmp_path / "duplicate.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(duplicate, "w") as zf:
            zf.writestr("manifest.json", "{}")
            zf.writestr("manifest.json", "{}")
            zf.writestr("profile.json", "{}")
    with pytest.raises(StorageError, match="дублирующиеся"):
        validate_transfer_archive(duplicate)

    valid = tmp_path / "valid.zip"
    export_transfer_archive(_sample_profile(), valid, source_backend="playwright")
    monkeypatch.setattr(portability_module, "_MAX_UNCOMPRESSED_BYTES", 10)
    with pytest.raises(StorageError, match="суммарный"):
        validate_transfer_archive(valid)

    monkeypatch.setattr(portability_module, "_MAX_MEMBER_BYTES", 1)
    with pytest.raises(StorageError, match="размер файла"):
        validate_transfer_archive(valid)


def test_round_robin_skips_excluded_without_shifted_repeats() -> None:
    """Индекс не сдвигается из-за исключённого элемента в начале списка."""
    strategy = RoundRobinRotation[_Profile]()
    profiles = [_Profile("p1"), _Profile("p2"), _Profile("p3")]
    key_fn = lambda profile: profile.name

    assert strategy.select(profiles, key_fn=key_fn).name == "p1"
    assert strategy.select(profiles, exclude={"p1"}, key_fn=key_fn).name == "p2"
    assert strategy.select(profiles, key_fn=key_fn).name == "p3"


def test_sticky_affinity_prunes_expired_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Просроченные привязки удаляются из _affinity_map."""
    now = 1000.0
    monkeypatch.setattr("browser_stealth.profiles.rotation.time.time", lambda: now)
    strategy = StickyAffinityRotation[_Profile](ttl_seconds=10.0)
    profiles = [_Profile("p1"), _Profile("p2")]
    strategy.bind("old-session", "p1")

    now = 2000.0
    chosen = strategy.select(profiles, key_fn=lambda profile: profile.name)
    assert chosen is not None
    assert "old-session" not in strategy._affinity_map


@pytest.mark.asyncio
async def test_manager_rejects_unknown_driver_type(tmp_path: Path) -> None:
    """driver_type проверяется до определения типа сессии."""
    with pytest.raises(ValueError, match="driver_type"):
        await ProfileManager.save_profile_after_warmup(
            object(),
            tmp_path / "profile.chprofile",
            driver_type="unknown-backend",
        )
