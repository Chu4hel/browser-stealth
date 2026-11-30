from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from browser_stealth.profiles.hygiene import clean_profile_cache


def _create_directory_symlink(link: Path, target: Path) -> None:
    """Создаёт symlink либо пропускает тест, если среда его не поддерживает."""
    try:
        link.symlink_to(target, target_is_directory=True)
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


def test_clean_profile_cache(tmp_path: Path) -> None:
    profile_dir = tmp_path / "test_user_profile"
    profile_dir.mkdir(parents=True)

    # Создаем критические данные (не должны удаляться)
    cookies_file = profile_dir / "Default" / "Cookies"
    cookies_file.parent.mkdir(parents=True, exist_ok=True)
    cookies_file.write_text("critical_cookie_data", encoding="utf-8")

    prefs_file = profile_dir / "Default" / "Preferences"
    prefs_file.write_text("{}", encoding="utf-8")

    # Создаем кэш-файлы (должны удалиться)
    cache_dir = profile_dir / "Default" / "Cache" / "Cache_Data"
    cache_dir.mkdir(parents=True, exist_ok=True)
    file1 = cache_dir / "data_0"
    file1.write_bytes(b"x" * 1024)

    gpu_cache_dir = profile_dir / "Default" / "GPUCache"
    gpu_cache_dir.mkdir(parents=True, exist_ok=True)
    file2 = gpu_cache_dir / "data_gpu"
    file2.write_bytes(b"y" * 2048)

    freed = clean_profile_cache(profile_dir)
    assert freed == 3072

    # Проверяем, что кэш удален
    assert not file1.exists()
    assert not file2.exists()

    # Проверяем, что куки и настройки сохранены!
    assert cookies_file.exists()
    assert cookies_file.read_text(encoding="utf-8") == "critical_cookie_data"
    assert prefs_file.exists()


def test_clean_profile_cache_accepts_valid_extra_subdirs(tmp_path: Path) -> None:
    """Проверяет очистку дополнительных вложенных относительных каталогов."""
    profile_dir = tmp_path / "profile"
    built_in_file = profile_dir / "Cache" / "built_in"
    custom_file = profile_dir / "Custom" / "Nested Cache" / "data"
    service_file = profile_dir / "Default" / "Service Worker" / "Custom Cache" / "data"
    critical_file = profile_dir / "Default" / "Cookies"
    for file_path, data in (
        (built_in_file, b"cache"),
        (custom_file, b"123"),
        (service_file, b"12345"),
        (critical_file, b"cookie"),
    ):
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(data)

    freed = clean_profile_cache(
        profile_dir,
        extra_subdirs=["Custom/Nested Cache", r"Default\Service Worker\Custom Cache"],
    )

    assert freed == len(b"cache") + len(b"123") + len(b"12345")
    assert not built_in_file.parent.exists()
    assert not custom_file.parent.exists()
    assert not service_file.parent.exists()
    assert critical_file.read_bytes() == b"cookie"


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param("", id="empty"),
        pytest.param(".", id="current-dir"),
        pytest.param("..", id="parent-dir"),
        pytest.param("../outside", id="traversal"),
        pytest.param("Custom/../Cache", id="nested-traversal"),
        pytest.param("Custom/./Cache", id="current-component"),
        pytest.param("Custom//Cache", id="empty-component"),
        pytest.param("Custom/", id="trailing-separator"),
        pytest.param("/absolute/cache", id="absolute"),
        pytest.param(r"\absolute\cache", id="rooted-windows"),
        pytest.param(r"C:\outside", id="windows-absolute"),
        pytest.param("C:outside", id="windows-drive-relative"),
        pytest.param("Custom/C:outside", id="nested-windows-drive-relative"),
        pytest.param("Custom/C:/outside", id="nested-windows-absolute"),
        pytest.param(r"\\server\share\outside", id="unc"),
        pytest.param("Cache\x00junk", id="nul"),
    ],
)
def test_clean_profile_cache_rejects_invalid_extras_before_deletion(
    tmp_path: Path, invalid: str
) -> None:
    """Все дополнительные пути валидируются до удаления встроенного кэша."""
    profile_dir = tmp_path / "profile"
    built_in_file = profile_dir / "Cache" / "data"
    valid_extra_file = profile_dir / "ValidExtra" / "data"
    for file_path in (built_in_file, valid_extra_file):
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(b"preserve")

    with pytest.raises(ValueError):
        clean_profile_cache(profile_dir, extra_subdirs=["ValidExtra", invalid])

    assert built_in_file.read_bytes() == b"preserve"
    assert valid_extra_file.read_bytes() == b"preserve"


def test_clean_profile_cache_rejects_sibling_prefix(tmp_path: Path) -> None:
    """Путь с общим префиксом, но вне корня, отклоняется."""
    profile_dir = tmp_path / "profile"
    sibling = tmp_path / "profile_outside"
    built_in_file = profile_dir / "Cache" / "data"
    outside_file = sibling / "data"
    built_in_file.parent.mkdir(parents=True)
    outside_file.parent.mkdir(parents=True)
    built_in_file.write_bytes(b"cache")
    outside_file.write_bytes(b"outside")

    with pytest.raises(ValueError):
        clean_profile_cache(profile_dir, extra_subdirs=["../profile_outside"])

    assert built_in_file.read_bytes() == b"cache"
    assert outside_file.read_bytes() == b"outside"


def test_clean_profile_cache_rejects_extra_resolving_to_root(tmp_path: Path) -> None:
    """Символическая ссылка дополнительного каталога на корень отклоняется."""
    profile_dir = tmp_path / "profile"
    built_in_file = profile_dir / "Cache" / "data"
    built_in_file.parent.mkdir(parents=True)
    built_in_file.write_bytes(b"cache")
    _create_directory_symlink(profile_dir / "root_link", profile_dir)

    with pytest.raises(ValueError):
        clean_profile_cache(profile_dir, extra_subdirs=["root_link"])

    assert built_in_file.read_bytes() == b"cache"


def test_clean_profile_cache_rejects_outside_extra_before_deletion(tmp_path: Path) -> None:
    """Небезопасный extra path отклоняется до очистки Cache."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "outside"
    built_in_file = profile_dir / "Cache" / "data"
    outside_file = outside / "sentinel"
    built_in_file.parent.mkdir(parents=True)
    outside_file.parent.mkdir(parents=True)
    built_in_file.write_bytes(b"cache")
    outside_file.write_bytes(b"outside")
    _create_directory_symlink(profile_dir / "Extra", outside)

    with pytest.raises(ValueError):
        clean_profile_cache(profile_dir, extra_subdirs=["Extra"])

    assert built_in_file.read_bytes() == b"cache"
    assert outside_file.read_bytes() == b"outside"


def test_clean_profile_cache_skips_outside_symlink_with_sibling_prefix(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Встроенный Cache-symlink не приводит к удалению sibling-каталога."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "profile_outside"
    outside_file = outside / "sentinel"
    safe_file = profile_dir / "GPUCache" / "data"
    profile_dir.mkdir()
    outside_file.parent.mkdir()
    safe_file.parent.mkdir()
    outside_file.write_bytes(b"outside")
    safe_file.write_bytes(b"gpu")
    cache_link = profile_dir / "Cache"
    _create_directory_symlink(cache_link, outside)
    caplog.set_level("WARNING", logger="browser_stealth.profiles.hygiene")

    freed = clean_profile_cache(profile_dir)

    assert freed == len(b"gpu")
    assert cache_link.is_symlink()
    assert outside_file.read_bytes() == b"outside"
    assert "Пропущен небезопасный путь" in caplog.text


def test_clean_profile_cache_skips_windows_junction(tmp_path: Path) -> None:
    """Junction вне корня сохраняется вместе с целевым sentinel-файлом."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "outside"
    outside_file = outside / "sentinel"
    profile_dir.mkdir()
    outside_file.parent.mkdir()
    outside_file.write_bytes(b"outside")
    cache_junction = profile_dir / "Cache"
    _create_directory_junction(cache_junction, outside)

    freed = clean_profile_cache(profile_dir)

    assert freed == 0
    assert os.path.lexists(cache_junction)
    assert outside_file.read_bytes() == b"outside"


def test_clean_profile_cache_skips_linked_parent(tmp_path: Path) -> None:
    """Ссылка в промежуточном компоненте Default также блокирует обход."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "outside"
    outside_file = outside / "Cache" / "sentinel"
    safe_file = profile_dir / "Cache" / "data"
    profile_dir.mkdir()
    outside_file.parent.mkdir(parents=True)
    safe_file.parent.mkdir()
    outside_file.write_bytes(b"outside")
    safe_file.write_bytes(b"safe")
    default_link = profile_dir / "Default"
    _create_directory_symlink(default_link, outside)

    freed = clean_profile_cache(profile_dir)

    assert freed == len(b"safe")
    assert default_link.is_symlink()
    assert outside_file.read_bytes() == b"outside"


def test_clean_profile_cache_preserves_nested_link_sentinel(tmp_path: Path) -> None:
    """Вложенная ссылка не обходится и не удаляется во время очистки Cache."""
    profile_dir = tmp_path / "profile"
    outside = tmp_path / "outside"
    outside_file = outside / "sentinel"
    cache_dir = profile_dir / "Cache"
    regular_file = cache_dir / "data"
    nested_link = cache_dir / "nested" / "outside"
    outside_file.parent.mkdir(parents=True)
    regular_file.parent.mkdir(parents=True)
    nested_link.parent.mkdir()
    outside_file.write_bytes(b"outside")
    regular_file.write_bytes(b"regular")
    _create_directory_symlink(nested_link, outside)

    freed = clean_profile_cache(profile_dir)

    assert freed == len(b"regular")
    assert not regular_file.exists()
    assert nested_link.is_symlink()
    assert outside_file.read_bytes() == b"outside"
    assert cache_dir.exists()


def test_clean_profile_cache_counts_only_successful_deletions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Размер занятого файла не добавляется при ошибке удаления."""
    profile_dir = tmp_path / "profile"
    cache_dir = profile_dir / "Cache"
    cache_dir.mkdir(parents=True)
    removable_file = cache_dir / "removable"
    locked_file = cache_dir / "locked"
    removable_file.write_bytes(b"ok")
    locked_file.write_bytes(b"locked")
    original_unlink = Path.unlink

    def unlink_without_locked(path: Path, *, missing_ok: bool = False) -> None:
        if path == locked_file:
            raise PermissionError("Файл занят")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink_without_locked)

    freed = clean_profile_cache(profile_dir)

    assert freed == len(b"ok")
    assert not removable_file.exists()
    assert locked_file.read_bytes() == b"locked"
