"""Ограниченное чтение структуры ZIP-архива профиля."""

from __future__ import annotations

import os
import struct
from io import BytesIO
from typing import BinaryIO

_EOCD_STRUCT = struct.Struct("<4s4H2LH")
_CENTRAL_DIRECTORY_STRUCT = struct.Struct("<4s4B4HL2L5H2L")
_EOCD_SIGNATURE = b"PK\x05\x06"


def read_archive_snapshot(raw_file: BinaryIO, size: int, chunk_size: int) -> BytesIO:
    """Читает ограниченный снимок архива.

    Args:
        raw_file: Открытый бинарный файл архива.
        size: Проверенный размер снимка в байтах.
        chunk_size: Максимальный размер одной порции чтения.

    Returns:
        Снимок архива в памяти, позиционированный в начало.
    """
    snapshot = BytesIO()
    remaining = size
    while remaining:
        chunk = raw_file.read(min(remaining, chunk_size))
        if not chunk:
            raise ValueError("Размер архива .chprofile уменьшился во время чтения")
        if len(chunk) > remaining:
            raise ValueError("Прочитано больше данных архива .chprofile, чем допускает снимок")
        snapshot.write(chunk)
        remaining -= len(chunk)
    snapshot.seek(0)
    return snapshot


def validate_zip_directory(archive: BytesIO) -> None:
    """Проверяет EOCD и central directory до создания объектов ZipInfo.

    Args:
        archive: Ограниченный снимок ZIP-архива в памяти.
    """
    archive.seek(0, os.SEEK_END)
    archive_size = archive.tell()
    if archive_size < _EOCD_STRUCT.size:
        raise ValueError("Некорректный или повреждённый архив .chprofile")

    tail_size = min(archive_size, _EOCD_STRUCT.size + 0xFFFF)
    archive.seek(archive_size - tail_size)
    tail = archive.read(tail_size)
    eocd_index = tail.rfind(_EOCD_SIGNATURE)
    if eocd_index < 0 or len(tail) - eocd_index < _EOCD_STRUCT.size:
        raise ValueError("Некорректный или повреждённый архив .chprofile")

    try:
        (
            signature,
            disk_number,
            directory_disk,
            disk_entries,
            total_entries,
            directory_size,
            directory_offset,
            comment_size,
        ) = _EOCD_STRUCT.unpack_from(tail, eocd_index)
    except struct.error as exc:
        raise ValueError("Некорректный или повреждённый архив .chprofile") from exc

    eocd_offset = archive_size - tail_size + eocd_index
    if (
        signature != _EOCD_SIGNATURE
        or eocd_offset + _EOCD_STRUCT.size + comment_size != archive_size
    ):
        raise ValueError("Некорректный или повреждённый архив .chprofile")
    if disk_number != 0 or directory_disk != 0:
        raise ValueError("Многодисковые архивы .chprofile не поддерживаются")
    if disk_entries == 0xFFFF or total_entries == 0xFFFF:
        raise ValueError("ZIP64-архивы .chprofile не поддерживаются")
    if disk_entries != 1 or total_entries != 1:
        raise ValueError("Некорректный формат .chprofile: ожидается единственный profile.json")
    if directory_size < _CENTRAL_DIRECTORY_STRUCT.size:
        raise ValueError("Некорректный или повреждённый архив .chprofile")
    if directory_size > archive_size or directory_offset > archive_size - directory_size:
        raise ValueError("Некорректный или повреждённый архив .chprofile")
    if directory_offset + directory_size != eocd_offset:
        raise ValueError("Некорректный или повреждённый архив .chprofile")

    archive.seek(directory_offset)
    directory_header = archive.read(_CENTRAL_DIRECTORY_STRUCT.size)
    try:
        fields = _CENTRAL_DIRECTORY_STRUCT.unpack(directory_header)
    except struct.error as exc:
        raise ValueError("Некорректный или повреждённый архив .chprofile") from exc
    if fields[0] != b"PK\x01\x02":
        raise ValueError("Некорректный или повреждённый архив .chprofile")

    filename_size, extra_size, member_comment_size = fields[12:15]
    if (
        _CENTRAL_DIRECTORY_STRUCT.size + filename_size + extra_size + member_comment_size
        != directory_size
    ):
        raise ValueError("Некорректный формат .chprofile: ожидается единственный profile.json")
    filename = archive.read(filename_size)
    if filename != b"profile.json":
        raise ValueError("Некорректный формат .chprofile: ожидается единственный profile.json")
