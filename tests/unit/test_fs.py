"""Тесты обёрток безопасной работы с файловой системой."""

from __future__ import annotations

from pathlib import Path

import pytest

from browser_stealth.fs import (
    atomic_write,
    cleanup_paths,
    create_temp_dir,
    ensure_dir,
    remove_path,
)


def test_create_temp_dir_creates_unique_directories() -> None:
    """create_temp_dir создаёт два разных каталога и они удаляются пакетно."""
    first = create_temp_dir(prefix="browser-stealth-test-")
    second = create_temp_dir(prefix="browser-stealth-test-")

    try:
        assert first.is_dir()
        assert second.is_dir()
        assert first != second
    finally:
        cleanup_paths(first, second)

    assert not first.exists()
    assert not second.exists()


def test_ensure_dir_creates_nested_directory(tmp_path: Path) -> None:
    """ensure_dir создаёт вложенный каталог и идемпотентна."""
    target = tmp_path / "a" / "b" / "c"

    created = ensure_dir(target)

    assert created == target
    assert target.is_dir()
    assert ensure_dir(target) == target


def test_atomic_write_writes_text(tmp_path: Path) -> None:
    """atomic_write записывает текст в UTF-8 и возвращает управление без ошибок."""
    target = tmp_path / "text.txt"

    atomic_write(target, content="привет, мир")

    assert target.read_text(encoding="utf-8") == "привет, мир"


def test_atomic_write_writes_bytes_via_data_alias(tmp_path: Path) -> None:
    """atomic_write принимает байты через data и переключается в бинарный режим."""
    target = tmp_path / "blob.bin"
    payload = b"\x00\x01\x02\xff"

    atomic_write(target, data=payload, mode="wb")

    assert target.read_bytes() == payload


def test_atomic_write_requires_content_or_data(tmp_path: Path) -> None:
    """Без content и data atomic_write поднимает ValueError."""
    with pytest.raises(ValueError):
        atomic_write(tmp_path / "empty.txt")


def test_remove_path_removes_file(tmp_path: Path) -> None:
    """remove_path удаляет файл и сообщает об успехе."""
    target = tmp_path / "file.txt"
    target.write_text("x", encoding="utf-8")

    removed = remove_path(target)

    assert removed is True
    assert not target.exists()


def test_cleanup_paths_removes_existing_and_tolerates_missing(tmp_path: Path) -> None:
    """cleanup_paths удаляет существующие файлы и не падает на отсутствующих."""
    first = tmp_path / "one.txt"
    second = tmp_path / "two.txt"
    missing = tmp_path / "missing.txt"
    first.write_text("1", encoding="utf-8")
    second.write_text("2", encoding="utf-8")

    cleanup_paths(first, second, missing)

    assert not first.exists()
    assert not second.exists()
    assert not missing.exists()
