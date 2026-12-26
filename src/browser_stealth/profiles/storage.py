"""Безопасное хранение профилей браузеров в архивах `.chprofile`."""

from __future__ import annotations

import json
import os
import stat
import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from browser_stealth.crypto import (
    KdfName,
    PortableEnvelopeInfo,
    UnsupportedKdfError,
    decrypt_portable,
    encrypt_portable,
    inspect_portable_envelope,
)
from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.fs import atomic_write
from browser_stealth.logging import get_logger
from browser_stealth.profiles._archive import read_archive_snapshot, validate_zip_directory
from browser_stealth.profiles.models import BrowserProfile

logger = get_logger(__name__)

_MAX_ARCHIVE_SIZE = 64 * 1024 * 1024
_MAX_UNCOMPRESSED_SIZE = 128 * 1024 * 1024
_MAX_PLAINTEXT_SIZE = 64 * 1024 * 1024
_READ_CHUNK_SIZE = 64 * 1024
_PROFILE_SCHEMA_VERSION = "1.0"
_ENVELOPE_VERSION = 1

EncryptionFormat = Literal["none", "legacy_fernet", "versioned", "unknown"]
CompatibilityStatus = Literal[
    "current",
    "migration_required",
    "password_required",
    "wrong_password",
    "password_not_required",
    "unsupported_version",
    "unsupported_schema",
    "unsupported_kdf",
    "dependency_required",
    "invalid",
]


@dataclass(frozen=True, slots=True)
class ProfileCompatibilityReport:
    """Результат проверки формата и совместимости профиля."""

    path: Path
    schema_version: str | None
    encryption: EncryptionFormat
    envelope_version: int | None
    kdf: str | None
    status: CompatibilityStatus
    supported: bool
    readable: bool
    migration_required: bool
    message: str


@dataclass(frozen=True, slots=True)
class ProfileMigrationResult:
    """Результат явной миграции профиля в текущий формат."""

    path: Path
    migrated: bool
    report: ProfileCompatibilityReport


class _UnsupportedSchemaError(ValueError):
    """Внутренняя ошибка неподдерживаемой версии схемы профиля."""

    def __init__(self, version: object) -> None:
        """Сохраняет версию схемы для отчёта о совместимости."""
        self.schema_version = version if isinstance(version, str) else None
        super().__init__(f"Неподдерживаемая версия схемы профиля: {version}")


class _PlaintextSizeError(ValueError):
    """Внутренняя ошибка превышения лимита открытого JSON."""


def _normalize_save_path(filepath: str | Path) -> Path:
    """Дописывает суффикс ``.chprofile``, не заменяя чужое расширение.

    ``with_suffix`` превращал ``backup/profile.old`` в ``backup/profile.chprofile``
    и мог перезаписать посторонний файл. Теперь суффикс только добавляется.
    """
    target_path = Path(filepath)
    if not target_path.name.endswith(".chprofile"):
        target_path = target_path.with_name(target_path.name + ".chprofile")
    return target_path


def _build_archive(payload: bytes) -> bytes:
    if len(payload) > _MAX_UNCOMPRESSED_SIZE:
        raise ValueError("Размер profile.json превышает допустимый лимит .chprofile")

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
        zip_file.writestr("profile.json", payload)

    archive_bytes = buffer.getvalue()
    if len(archive_bytes) > _MAX_ARCHIVE_SIZE:
        raise ValueError("Размер архива .chprofile превышает допустимый лимит")
    return archive_bytes


def _write_archive(target_path: Path, payload: bytes) -> None:
    archive_bytes = _build_archive(payload)
    atomic_write(target_path, archive_bytes, mode="wb")


def _read_archive_payload(target_path: Path) -> bytes:
    try:
        file_stat = target_path.stat()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Файл профиля не найден: {target_path}") from exc

    if not stat.S_ISREG(file_stat.st_mode):
        raise ValueError(f"Путь профиля не является обычным файлом: {target_path}")
    if file_stat.st_size > _MAX_ARCHIVE_SIZE:
        raise ValueError("Размер архива .chprofile превышает допустимый лимит")

    with target_path.open("rb") as raw_file:
        opened_stat = os.fstat(raw_file.fileno())
        if not stat.S_ISREG(opened_stat.st_mode):
            raise ValueError(f"Путь профиля не является обычным файлом: {target_path}")
        if opened_stat.st_size > _MAX_ARCHIVE_SIZE:
            raise ValueError("Размер архива .chprofile превышает допустимый лимит")

        try:
            archive = read_archive_snapshot(raw_file, opened_stat.st_size, _READ_CHUNK_SIZE)
            validate_zip_directory(archive)
            with zipfile.ZipFile(archive, "r") as zip_file:
                members = zip_file.infolist()
                if len(members) != 1 or members[0].filename != "profile.json":
                    raise ValueError(
                        "Некорректный формат .chprofile: ожидается единственный profile.json"
                    )

                member = members[0]
                if member.is_dir() or member.flag_bits & 0x41:
                    raise ValueError("Некорректный формат .chprofile: profile.json не читается")
                if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError("Неподдерживаемый метод сжатия .chprofile")
                if member.file_size > _MAX_UNCOMPRESSED_SIZE:
                    raise ValueError("Распакованный размер profile.json превышает лимит")
                if member.compress_size > _MAX_ARCHIVE_SIZE:
                    raise ValueError("Сжатый размер profile.json превышает лимит")

                payload = bytearray()
                with zip_file.open(member, "r") as member_file:
                    while chunk := member_file.read(_READ_CHUNK_SIZE):
                        if len(payload) + len(chunk) > _MAX_UNCOMPRESSED_SIZE:
                            raise ValueError("Фактический размер profile.json превышает лимит")
                        payload.extend(chunk)

                if len(payload) != member.file_size:
                    raise ValueError(
                        "Фактический размер profile.json не соответствует заголовку ZIP"
                    )
                return bytes(payload)
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
            raise ValueError("Некорректный или повреждённый архив .chprofile") from exc


def _validate_envelope_info(info: PortableEnvelopeInfo) -> None:
    if info.version != _ENVELOPE_VERSION:
        raise ValueError(f"Неподдерживаемая версия шифрования .chprofile: {info.version}")
    if not info.dependency_available:
        raise OptionalDependencyError(
            "Для чтения этого профиля требуется версия cryptography с поддержкой выбранного KDF",
            dependency="cryptography",
            hint="Обновите пакет cryptography",
        )
    if info.kdf not in ("scrypt", "pbkdf2", "argon2id"):
        raise ValueError(f"Неподдерживаемый KDF .chprofile: {info.kdf}")
    if not info.supported:
        raise ValueError("Неподдерживаемый формат шифрования .chprofile")


def _decode_payload_text(payload: bytes, password: str | None) -> str:
    try:
        content = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("profile.json не является корректным UTF-8") from exc

    if content.startswith("BSENC"):
        info = inspect_portable_envelope(content)
        if info is None:
            raise ValueError("Некорректный заголовок шифрования .chprofile")
        _validate_envelope_info(info)
        if not password:
            raise ValueError("Профиль зашифрован: для загрузки необходим пароль")
        decrypted = decrypt_portable(content, password)
        if decrypted is None:
            raise ValueError("Не удалось расшифровать профиль: неверный пароль или повреждение")
        content = decrypted
    elif content.startswith("gAAAA"):
        if not password:
            raise ValueError("Профиль зашифрован: для загрузки необходим пароль")
        decrypted = decrypt_portable(content, password)
        if decrypted is None:
            raise ValueError("Не удалось расшифровать профиль: неверный пароль или повреждение")
        content = decrypted

    if len(content.encode("utf-8")) > _MAX_PLAINTEXT_SIZE:
        raise _PlaintextSizeError("Открытый размер profile.json превышает допустимый лимит")
    return content


def _parse_profile_object(content: str) -> dict[str, Any]:
    try:
        data = json.loads(content)
    except RecursionError as exc:
        raise ValueError("profile.json содержит слишком глубокую вложенность JSON") from exc
    if not isinstance(data, dict):
        raise TypeError("profile.json должен содержать JSON-объект")
    if data.get("version", _PROFILE_SCHEMA_VERSION) != _PROFILE_SCHEMA_VERSION:
        raise _UnsupportedSchemaError(data.get("version"))
    return data


def _read_schema_version(content: str) -> str:
    data = _parse_profile_object(content)
    BrowserProfile.model_validate(data)
    return str(data.get("version", _PROFILE_SCHEMA_VERSION))


def save_profile_to_file(
    profile: BrowserProfile,
    filepath: str | Path,
    password: str | None = None,
    *,
    kdf: KdfName = "scrypt",
) -> Path:
    """Атомарно сохранить профиль в ZIP-архив `.chprofile`.

    Args:
        profile: Экземпляр модели BrowserProfile.
        filepath: Путь к сохраняемому файлу (.chprofile).
        password: Необязательный пароль; пустая строка оставляет профиль открытым.
        kdf: KDF для нового шифрования: scrypt, pbkdf2 или argon2id.

    Returns:
        Path к сохраненному файлу.

    Raises:
        ValueError: Если размер профиля превышает лимит или выбран неверный KDF.
        OptionalDependencyError: Если выбранный KDF недоступен.
    """
    target_path = _normalize_save_path(filepath)
    json_bytes = profile.model_dump_json(indent=2).encode("utf-8")
    if len(json_bytes) > _MAX_PLAINTEXT_SIZE:
        raise ValueError("Открытый размер profile.json превышает допустимый лимит")

    if password:
        json_bytes = encrypt_portable(json_bytes.decode("utf-8"), password, kdf=kdf).encode("utf-8")

    _write_archive(target_path, json_bytes)
    logger.debug("Профиль браузера успешно сохранён: %s", target_path)
    return target_path


def load_profile_from_file(
    filepath: str | Path,
    password: str | None = None,
) -> BrowserProfile:
    """Загрузить профиль из ограниченного ZIP-архива `.chprofile`.

    Args:
        filepath: Путь к файлу .chprofile.
        password: Необязательный пароль расшифровки.

    Returns:
        Экземпляр BrowserProfile.

    Raises:
        FileNotFoundError: Если файл профиля не найден.
        ValueError: Если архив повреждён, превышены лимиты или пароль неверен.
    """
    target_path = Path(filepath)
    if not target_path.exists():
        target_path = _normalize_save_path(target_path)
    payload = _read_archive_payload(target_path)
    content = _decode_payload_text(payload, password)
    return BrowserProfile.model_validate(_parse_profile_object(content))


def _invalid_report(target_path: Path, message: str) -> ProfileCompatibilityReport:
    return ProfileCompatibilityReport(
        path=target_path,
        schema_version=None,
        encryption="unknown",
        envelope_version=None,
        kdf=None,
        status="invalid",
        supported=False,
        readable=False,
        migration_required=False,
        message=message,
    )


def _content_report(
    target_path: Path,
    content: str,
    *,
    encryption: EncryptionFormat,
    status: CompatibilityStatus,
    envelope_version: int | None = None,
    kdf: str | None = None,
) -> ProfileCompatibilityReport:
    try:
        schema_version = _read_schema_version(content)
    except _UnsupportedSchemaError as exc:
        return ProfileCompatibilityReport(
            path=target_path,
            schema_version=exc.schema_version,
            encryption=encryption,
            envelope_version=envelope_version,
            kdf=kdf,
            status="unsupported_schema",
            supported=False,
            readable=False,
            migration_required=encryption == "legacy_fernet",
            message=str(exc),
        )
    except (ValueError, TypeError) as exc:
        return ProfileCompatibilityReport(
            path=target_path,
            schema_version=None,
            encryption=encryption,
            envelope_version=envelope_version,
            kdf=kdf,
            status="invalid",
            supported=False,
            readable=False,
            migration_required=encryption == "legacy_fernet",
            message=f"Некорректные данные профиля: {exc}",
        )

    return ProfileCompatibilityReport(
        path=target_path,
        schema_version=schema_version,
        encryption=encryption,
        envelope_version=envelope_version,
        kdf=kdf,
        status=status,
        supported=True,
        readable=True,
        migration_required=encryption == "legacy_fernet",
        message="Профиль совместим с текущей версией",
    )


def _inspect_payload(
    target_path: Path,
    payload: bytes,
    password: str | None,
) -> ProfileCompatibilityReport:
    try:
        content = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        return _invalid_report(target_path, f"profile.json не является корректным UTF-8: {exc}")

    if content.startswith("BSENC"):
        info: PortableEnvelopeInfo | None = None
        try:
            info = inspect_portable_envelope(content)
            if info is None:
                return _invalid_report(target_path, "Некорректный заголовок шифрования .chprofile")
            _validate_envelope_info(info)
        except UnsupportedKdfError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=_ENVELOPE_VERSION,
                kdf=exc.kdf,
                status="unsupported_kdf",
                supported=False,
                readable=False,
                migration_required=False,
                message=str(exc),
            )
        except OptionalDependencyError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=info.version if info is not None else None,
                kdf=info.kdf if info is not None else None,
                status="dependency_required",
                supported=False,
                readable=False,
                migration_required=False,
                message=str(exc),
            )
        except ValueError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=info.version if info is not None else None,
                kdf=info.kdf if info is not None else None,
                status=(
                    "unsupported_version"
                    if info is not None and info.version != _ENVELOPE_VERSION
                    else "unsupported_kdf"
                    if info is not None and info.kdf not in ("scrypt", "pbkdf2", "argon2id")
                    else "invalid"
                ),
                supported=False,
                readable=False,
                migration_required=False,
                message=str(exc),
            )

        if not password:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=info.version,
                kdf=info.kdf,
                status="password_required",
                supported=True,
                readable=False,
                migration_required=False,
                message="Профиль зашифрован: для проверки необходим пароль",
            )

        try:
            content = _decode_payload_text(payload, password)
        except OptionalDependencyError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=info.version,
                kdf=info.kdf,
                status="dependency_required",
                supported=False,
                readable=False,
                migration_required=False,
                message=str(exc),
            )
        except _PlaintextSizeError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=info.version,
                kdf=info.kdf,
                status="invalid",
                supported=False,
                readable=False,
                migration_required=False,
                message=str(exc),
            )
        except ValueError:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="versioned",
                envelope_version=info.version,
                kdf=info.kdf,
                status="wrong_password",
                supported=True,
                readable=False,
                migration_required=False,
                message="Неверный пароль или повреждённые зашифрованные данные",
            )

        return _content_report(
            target_path,
            content,
            encryption="versioned",
            status="current",
            envelope_version=info.version,
            kdf=info.kdf,
        )

    if content.startswith("gAAAA"):
        if not password:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="legacy_fernet",
                envelope_version=None,
                kdf="legacy_sha256",
                status="password_required",
                supported=True,
                readable=False,
                migration_required=True,
                message="Legacy-профиль зашифрован: для проверки необходим пароль",
            )
        try:
            content = _decode_payload_text(payload, password)
        except OptionalDependencyError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="legacy_fernet",
                envelope_version=None,
                kdf="legacy_sha256",
                status="dependency_required",
                supported=False,
                readable=False,
                migration_required=True,
                message=str(exc),
            )
        except _PlaintextSizeError as exc:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="legacy_fernet",
                envelope_version=None,
                kdf="legacy_sha256",
                status="invalid",
                supported=False,
                readable=False,
                migration_required=True,
                message=str(exc),
            )
        except ValueError:
            return ProfileCompatibilityReport(
                path=target_path,
                schema_version=None,
                encryption="legacy_fernet",
                envelope_version=None,
                kdf="legacy_sha256",
                status="wrong_password",
                supported=True,
                readable=False,
                migration_required=True,
                message="Неверный пароль или повреждённые legacy-данные",
            )
        return _content_report(
            target_path,
            content,
            encryption="legacy_fernet",
            status="migration_required",
            kdf="legacy_sha256",
        )

    if len(payload) > _MAX_PLAINTEXT_SIZE:
        return _invalid_report(
            target_path, "Открытый размер profile.json превышает допустимый лимит"
        )
    return _content_report(
        target_path,
        content,
        encryption="none",
        status="password_not_required" if password else "current",
    )


def check_profile_compatibility(
    filepath: str | Path,
    password: str | None = None,
) -> ProfileCompatibilityReport:
    """Проверить совместимость `.chprofile` без изменения файла.

    Args:
        filepath: Путь к файлу .chprofile.
        password: Необязательный пароль для проверки зашифрованного профиля.

    Returns:
        Отчёт о формате, читаемости и необходимости миграции.
    """
    target_path = Path(filepath)
    try:
        payload = _read_archive_payload(target_path)
    except (OSError, ValueError) as exc:
        return _invalid_report(target_path, str(exc))
    return _inspect_payload(target_path, payload, password)


def migrate_profile_file(
    filepath: str | Path,
    password: str | None = None,
    *,
    kdf: KdfName = "scrypt",
) -> ProfileMigrationResult:
    """Явно мигрировать legacy-Fernet профиль в versioned KDF envelope.

    Открытые и уже текущие профили не перезаписываются. Миграция не добавляет
    шифрование открытому профилю и не меняет пароль.

    Args:
        filepath: Путь к файлу .chprofile.
        password: Пароль legacy-профиля.
        kdf: KDF для нового шифрования.

    Returns:
        Результат миграции и итоговый отчёт совместимости.

    Raises:
        FileNotFoundError: Если файл профиля не найден.
        ValueError: Если миграция невозможна или профиль несовместим.
    """
    target_path = Path(filepath)
    payload = _read_archive_payload(target_path)
    report = _inspect_payload(target_path, payload, password)
    if report.status in ("current", "password_not_required") or (
        report.status == "password_required"
        and report.encryption == "versioned"
        and report.supported
    ):
        return ProfileMigrationResult(path=target_path, migrated=False, report=report)
    if report.status != "migration_required" or not report.readable or not password:
        raise ValueError(f"Миграция профиля невозможна: {report.message}")

    content = _decode_payload_text(payload, password)
    data = _parse_profile_object(content)
    BrowserProfile.model_validate(data)
    encrypted = encrypt_portable(content, password, kdf=kdf).encode("utf-8")
    _write_archive(target_path, encrypted)

    current_report = ProfileCompatibilityReport(
        path=target_path,
        schema_version=report.schema_version,
        encryption="versioned",
        envelope_version=_ENVELOPE_VERSION,
        kdf=kdf,
        status="current",
        supported=True,
        readable=True,
        migration_required=False,
        message="Профиль мигрирован в текущий формат",
    )
    logger.debug("Профиль браузера успешно мигрирован: %s", target_path)
    return ProfileMigrationResult(path=target_path, migrated=True, report=current_report)


__all__ = [
    "ProfileCompatibilityReport",
    "ProfileMigrationResult",
    "check_profile_compatibility",
    "load_profile_from_file",
    "migrate_profile_file",
    "save_profile_to_file",
]
