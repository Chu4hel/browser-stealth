"""Переносимость профилей: честный manifest, валидация архива и политики импорта."""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path

from pydantic import ValidationError

from browser_stealth.exceptions import BrowserSessionProfileError, StorageError
from browser_stealth.fs import atomic_write, ensure_dir
from browser_stealth.profiles._registry_models import (
    ImportPolicy,
    PortabilityManifest,
    ProfileTransferReport,
)
from browser_stealth.profiles.models import BrowserProfile, CookieData

_MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
_MAX_MEMBER_BYTES = 50 * 1024 * 1024
_MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
_READ_CHUNK_SIZE = 64 * 1024


def build_backend_manifest(
    source_backend: str,
    target_backend: str | None = None,
) -> PortabilityManifest:
    """Формирует честный manifest переносимости по реальным возможностям адаптеров.

    Args:
        source_backend: Имя исходного браузерного бэкенда.
        target_backend: Имя целевого бэкенда или None, если не задан.

    Returns:
        Заполненный экземпляр `PortabilityManifest`.
    """
    return PortabilityManifest(
        source_backend=source_backend,
        target_backend=target_backend,
        full_backup=False,
        cookies="supported",
        local_storage="supported",
        session_storage="unsupported",
        indexeddb="unsupported",
        preferences="partial",
        extensions="excluded",
    )


def export_transfer_archive(
    profile: BrowserProfile,
    path: str | Path,
    *,
    source_backend: str,
    target_backend: str | None = None,
) -> PortabilityManifest:
    """Экспортирует профиль и его честный manifest в ZIP-архив.

    Args:
        profile: Модель браузерного профиля для экспорта.
        path: Путь к создаваемому ZIP-архиву.
        source_backend: Имя исходного браузерного бэкенда.
        target_backend: Имя целевого бэкенда или None.

    Returns:
        Сформированный `PortabilityManifest`, записанный в архив.
    """
    manifest = build_backend_manifest(source_backend, target_backend)
    target_path = Path(path).expanduser().resolve()
    ensure_dir(target_path.parent)
    buf = BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest.model_dump_json(indent=2))
        zf.writestr("profile.json", profile.model_dump_json(indent=2))
    atomic_write(target_path, buf.getvalue(), mode="wb")
    return manifest


def validate_transfer_archive(path: str | Path) -> tuple[PortabilityManifest, BrowserProfile]:
    """Полностью проверяет архив и manifest до любых side effects.

    Args:
        path: Путь к ZIP-архиву переноса профиля.

    Returns:
        Кортеж `(PortabilityManifest, BrowserProfile)` после валидации.

    Raises:
        StorageError: При отсутствии файла, нарушении лимитов или повреждении ZIP.
        BrowserSessionProfileError: При ошибке валидации `manifest.json` или `profile.json`.
    """
    archive_path = Path(path).expanduser().resolve()
    if not archive_path.is_file():
        raise StorageError(f"Архив профиля не найден: {archive_path.name}")
    size = archive_path.stat().st_size
    if size <= 0 or size > _MAX_ARCHIVE_BYTES:
        raise StorageError("Недопустимый размер архива профиля")
    if not zipfile.is_zipfile(archive_path):
        raise StorageError("Файл не является корректным ZIP-архивом профиля")

    try:
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            infos = zf.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise StorageError("Архив профиля содержит дублирующиеся имена файлов")
            if len(names) != 2 or set(names) != {"manifest.json", "profile.json"}:
                raise StorageError("Архив должен содержать ровно manifest.json и profile.json")
            total_size = 0
            for info in infos:
                if info.is_dir():
                    raise StorageError("Архив профиля не должен содержать каталоги")
                if info.file_size > _MAX_MEMBER_BYTES:
                    raise StorageError("Превышен допустимый размер файла в архиве профиля")
                total_size += info.file_size
                if total_size > _MAX_UNCOMPRESSED_BYTES:
                    raise StorageError("Превышен допустимый суммарный размер распакованных данных")
            bad = zf.testzip()
            if bad is not None:
                raise StorageError("Архив профиля повреждён (CRC error)")
            chunks: dict[str, bytearray] = {
                "manifest.json": bytearray(),
                "profile.json": bytearray(),
            }
            for name in ("manifest.json", "profile.json"):
                info = zf.getinfo(name)
                with zf.open(info, mode="r") as member:
                    while chunk := member.read(_READ_CHUNK_SIZE):
                        chunks[name].extend(chunk)
                        if len(chunks[name]) > _MAX_MEMBER_BYTES:
                            raise StorageError("Превышен допустимый размер файла в архиве профиля")
                if len(chunks[name]) != info.file_size:
                    raise StorageError("Размер файла в архиве не соответствует заголовку")
            manifest_raw = bytes(chunks["manifest.json"])
            profile_raw = bytes(chunks["profile.json"])
    except zipfile.BadZipFile as exc:
        raise StorageError("Повреждённый ZIP-архив профиля") from exc

    try:
        manifest = PortabilityManifest.model_validate_json(manifest_raw)
        profile = BrowserProfile.model_validate_json(profile_raw)
    except (ValidationError, ValueError) as exc:
        raise BrowserSessionProfileError("Некорректный manifest или profile.json в архиве") from exc
    return manifest, profile


def _cookie_key(cookie: CookieData) -> tuple[str, str, str]:
    return (cookie.domain, cookie.path, cookie.name)


def apply_import_policy(
    target: BrowserProfile,
    incoming: BrowserProfile,
    *,
    policy: ImportPolicy,
    source_backend: str = "unknown",
    target_backend: str = "unknown",
) -> tuple[BrowserProfile, ProfileTransferReport]:
    """Применяет политику импорта (replace/merge/fail_on_conflict) и формирует безопасный отчёт.

    Args:
        target: Существующий целевой профиль.
        incoming: Импортируемый профиль.
        policy: Политика разрешения конфликтов (`replace`, `merge`, `fail_on_conflict`).
        source_backend: Имя исходного бэкенда для отчёта.
        target_backend: Имя целевого бэкенда для отчёта.

    Returns:
        Кортеж из обновлённого `BrowserProfile` и отчёта `ProfileTransferReport`.
    """
    target_cookies: dict[tuple[str, str, str], CookieData] = {
        _cookie_key(c): c for c in target.cookies
    }
    incoming_cookies: dict[tuple[str, str, str], CookieData] = {
        _cookie_key(c): c for c in incoming.cookies
    }

    target_ls: dict[str, dict[str, str]] = {
        origin: dict(items) for origin, items in target.storage.local_storage.items()
    }
    incoming_ls = incoming.storage.local_storage

    conflicts: list[str] = []
    for key, inc_cookie in incoming_cookies.items():
        existing_cookie = target_cookies.get(key)
        if existing_cookie is not None and existing_cookie.value != inc_cookie.value:
            conflicts.append(f"cookie:{key[0]}:{key[2]}")

    for origin, kv in incoming_ls.items():
        existing_kv = target_ls.get(origin, {})
        for k, v in kv.items():
            if k in existing_kv and existing_kv[k] != v:
                conflicts.append(f"local_storage:{origin}:{k}")

    if policy == ImportPolicy.FAIL_ON_CONFLICT and conflicts:
        raise BrowserSessionProfileError(
            f"Обнаружены конфликты импорта профиля ({len(conflicts)}) при политике fail_on_conflict"
        )

    transferred_cookies = 0
    transferred_ls = 0

    if policy == ImportPolicy.REPLACE:
        for key, inc_cookie in incoming_cookies.items():
            target_cookies[key] = inc_cookie
            transferred_cookies += 1
        for origin, kv in incoming_ls.items():
            bucket = target_ls.setdefault(origin, {})
            for k, v in kv.items():
                bucket[k] = v
                transferred_ls += 1
    elif policy == ImportPolicy.MERGE:
        for key, inc_cookie in incoming_cookies.items():
            if key not in target_cookies:
                target_cookies[key] = inc_cookie
                transferred_cookies += 1
        for origin, kv in incoming_ls.items():
            bucket = target_ls.setdefault(origin, {})
            for k, v in kv.items():
                if k not in bucket:
                    bucket[k] = v
                    transferred_ls += 1
    else:  # FAIL_ON_CONFLICT без конфликтов
        for key, inc_cookie in incoming_cookies.items():
            if key not in target_cookies:
                target_cookies[key] = inc_cookie
                transferred_cookies += 1
        for origin, kv in incoming_ls.items():
            bucket = target_ls.setdefault(origin, {})
            for k, v in kv.items():
                if k not in bucket:
                    bucket[k] = v
                    transferred_ls += 1

    updated_storage = target.storage.model_copy(update={"local_storage": target_ls})
    updated_profile = target.model_copy(
        update={
            "cookies": list(target_cookies.values()),
            "storage": updated_storage,
        }
    )

    skipped: dict[str, str] = {
        "session_storage": "Не поддерживается при межбраузерном переносе",
        "indexeddb": "Не поддерживается при межбраузерном переносе",
        "extensions": "Исключено политикой переносимости",
    }
    report = ProfileTransferReport(
        import_policy=policy,
        source_backend=source_backend,
        target_backend=target_backend,
        transferred={"cookies": transferred_cookies, "local_storage": transferred_ls},
        skipped=skipped,
        conflicts=tuple(conflicts),
        warnings=("Перенесены только cookies и localStorage; это не полный Chromium backup",),
    )
    return updated_profile, report


__all__ = [
    "apply_import_policy",
    "build_backend_manifest",
    "export_transfer_archive",
    "validate_transfer_archive",
]
