"""Тесты безопасного хранения, совместимости и миграции профилей."""

from __future__ import annotations

import base64
import json
import zipfile
import zlib
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pytest_mock import MockerFixture

import browser_stealth.crypto as crypto_module
import browser_stealth.profiles.storage as storage_module
from browser_stealth.profiles.models import BrowserProfile, CookieData
from browser_stealth.profiles.storage import (
    check_profile_compatibility,
    load_profile_from_file,
    migrate_profile_file,
    save_profile_to_file,
)


def _profile() -> BrowserProfile:
    return BrowserProfile(
        engine_origin="playwright",
        cookies=[CookieData(name="auth", value="token123", domain=".test.org")],
    )


def test_load_profile_from_exact_uppercase_extension_path(tmp_path: Path) -> None:
    """Существующий файл с именем .CHPROFILE загружается по точному пути."""
    saved_path = save_profile_to_file(_profile(), tmp_path / "session.chprofile")
    exact_path = saved_path.with_name("session.CHPROFILE")
    saved_path.rename(exact_path)

    loaded = load_profile_from_file(exact_path)

    assert loaded == _profile()


def _write_raw_profile(path: Path, payload: bytes) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
        zip_file.writestr("profile.json", payload)


def _write_legacy_profile(path: Path, password: str) -> None:
    token = Fernet(crypto_module._get_fernet_key(password)).encrypt(
        _profile().model_dump_json().encode("utf-8")
    )
    _write_raw_profile(path, token)


def _encode_base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _envelope_payload(header: dict[str, object], *, version: int = 1) -> bytes:
    encoded_header = _encode_base64url(
        json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    token = f"BSENC{version}:{encoded_header}.{_encode_base64url(b'x' * 16)}"
    return token.encode("utf-8")


def _header(kdf: object) -> dict[str, object]:
    if kdf == "argon2id":
        params: dict[str, object] = {
            "memory_cost": 65536,
            "time_cost": 3,
            "parallelism": 1,
        }
    elif kdf == "pbkdf2":
        params = {"iterations": 600000, "hash": "sha256"}
    else:
        params = {"N": 32768, "r": 8, "p": 1}
    return {
        "cipher": "AES-256-GCM",
        "kdf": kdf,
        "salt": _encode_base64url(b"s" * 16),
        "nonce": _encode_base64url(b"n" * 12),
        "kdf_params": params,
    }


def test_save_and_load_chprofile(tmp_path: Path) -> None:
    file_path = tmp_path / "my_session.chprofile"
    saved_path = save_profile_to_file(_profile(), file_path)

    assert saved_path == file_path
    with zipfile.ZipFile(saved_path) as zip_file:
        assert zip_file.namelist() == ["profile.json"]

    loaded = load_profile_from_file(saved_path)
    assert loaded.engine_origin == "playwright"
    assert loaded.cookies[0].value == "token123"


def test_save_successfully_replaces_previous_profile(tmp_path: Path) -> None:
    file_path = tmp_path / "replace.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    changed = _profile()
    changed.cookies[0].value = "new-value"

    assert save_profile_to_file(changed, file_path) == file_path

    assert file_path.read_bytes() != previous_bytes
    assert load_profile_from_file(file_path) == changed
    assert list(tmp_path.iterdir()) == [file_path]


def test_legacy_plain_profile_without_version_loads(tmp_path: Path) -> None:
    file_path = tmp_path / "legacy-plain.chprofile"
    data = json.loads(_profile().model_dump_json())
    data.pop("version")
    _write_raw_profile(file_path, json.dumps(data).encode("utf-8"))

    loaded = load_profile_from_file(file_path)
    report = check_profile_compatibility(file_path)

    assert loaded.version == "1.0"
    assert loaded.cookies[0].value == "token123"
    assert report.status == "current"
    assert report.schema_version == "1.0"


def test_save_normalizes_suffix_and_empty_password_stays_plain(tmp_path: Path) -> None:
    saved_path = save_profile_to_file(_profile(), tmp_path / "profile.zip", password="")

    assert saved_path.suffix == ".chprofile"
    with zipfile.ZipFile(saved_path) as zip_file:
        payload = zip_file.read("profile.json")
    assert json.loads(payload)["version"] == "1.0"


def test_save_and_load_encrypted_chprofile(tmp_path: Path) -> None:
    file_path = tmp_path / "secret.chprofile"
    save_profile_to_file(_profile(), file_path, password="strong-password")

    with pytest.raises(ValueError, match="необходим пароль"):
        load_profile_from_file(file_path)
    with pytest.raises(ValueError, match="неверный пароль"):
        load_profile_from_file(file_path, password="wrong")

    loaded = load_profile_from_file(file_path, password="strong-password")
    assert loaded.cookies[0].value == "token123"


def test_atomic_replace_failure_preserves_previous_profile(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "atomic.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    previous_mtime = file_path.stat().st_mtime_ns

    mocker.patch("chutils.fs.os.replace", side_effect=OSError("replace failed"))
    changed = _profile()
    changed.cookies[0].value = "new-value"

    with pytest.raises(OSError, match="replace failed"):
        save_profile_to_file(changed, file_path)

    assert file_path.read_bytes() == previous_bytes
    assert file_path.stat().st_mtime_ns == previous_mtime
    assert list(tmp_path.iterdir()) == [file_path]


def test_temp_file_write_failure_preserves_previous_profile(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "temp-write.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    temp_file = mocker.MagicMock()
    temp_file.__enter__.return_value.write.side_effect = OSError("temp write failed")
    mocker.patch("chutils.fs.os.fdopen", return_value=temp_file)

    with pytest.raises(OSError, match="temp write failed"):
        save_profile_to_file(_profile(), file_path)

    assert file_path.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [file_path]


def test_serialization_failure_preserves_previous_profile(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "serialization.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    mocker.patch.object(
        BrowserProfile, "model_dump_json", side_effect=RuntimeError("serialization failed")
    )

    with pytest.raises(RuntimeError, match="serialization failed"):
        save_profile_to_file(_profile(), file_path)

    assert file_path.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [file_path]


def test_archive_size_limit_checked_before_open(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "large.chprofile"
    file_path.write_bytes(b"x" * 128)
    mocker.patch.object(storage_module, "_MAX_ARCHIVE_SIZE", 64)
    zip_open = mocker.patch.object(storage_module.zipfile, "ZipFile")

    with pytest.raises(ValueError, match="Размер архива"):
        load_profile_from_file(file_path)

    zip_open.assert_not_called()


def test_save_size_limit_preserves_previous_profile(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "limited.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    mocker.patch.object(storage_module, "_MAX_PLAINTEXT_SIZE", 8)

    with pytest.raises(ValueError, match="Открытый размер"):
        save_profile_to_file(_profile(), file_path)

    assert file_path.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [file_path]


@pytest.mark.parametrize(
    ("limit_name", "message"),
    [
        pytest.param("_MAX_UNCOMPRESSED_SIZE", "Размер profile.json", id="payload"),
        pytest.param("_MAX_ARCHIVE_SIZE", "Размер архива", id="archive"),
    ],
)
def test_archive_build_limits_preserve_previous_profile(
    tmp_path: Path, mocker: MockerFixture, limit_name: str, message: str
) -> None:
    file_path = tmp_path / "build-limit.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    mocker.patch.object(storage_module, limit_name, 8)

    with pytest.raises(ValueError, match=message):
        save_profile_to_file(_profile(), file_path)

    assert file_path.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [file_path]


def test_fstat_size_limit_is_checked_before_zip_open(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "fstat-limit.chprofile"
    file_path.write_bytes(b"x")
    mocker.patch.object(storage_module, "_MAX_ARCHIVE_SIZE", 64)
    mocker.patch.object(
        storage_module.os,
        "fstat",
        return_value=mocker.Mock(st_mode=0o100644, st_size=65),
    )
    zip_open = mocker.patch.object(storage_module.zipfile, "ZipFile")

    with pytest.raises(ValueError, match="Размер архива"):
        load_profile_from_file(file_path)

    zip_open.assert_not_called()


def test_archive_growth_after_fstat_is_ignored_by_snapshot(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "growing.chprofile"
    save_profile_to_file(_profile(), file_path)
    snapshot_size = file_path.stat().st_size
    mocker.patch.object(storage_module, "_MAX_ARCHIVE_SIZE", snapshot_size)
    real_fstat = storage_module.os.fstat

    def grow_after_fstat(fd: int) -> object:
        result = real_fstat(fd)
        with file_path.open("ab") as grown_file:
            grown_file.write(b"x")
        return result

    mocker.patch.object(storage_module.os, "fstat", side_effect=grow_after_fstat)

    assert load_profile_from_file(file_path) == _profile()
    assert file_path.stat().st_size > storage_module._MAX_ARCHIVE_SIZE


def test_zip_entry_count_is_checked_before_zip_open(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "many-members.chprofile"
    with zipfile.ZipFile(file_path, "w") as zip_file:
        for index in range(100):
            zip_file.writestr(f"member-{index}.json", b"{}")
    zip_open = mocker.patch.object(storage_module.zipfile, "ZipFile")

    with pytest.raises(ValueError, match="единственный profile.json"):
        load_profile_from_file(file_path)

    zip_open.assert_not_called()


def test_uncompressed_size_limit_rejects_member_before_read(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "bomb.chprofile"
    _write_raw_profile(file_path, b"x" * 128)
    mocker.patch.object(storage_module, "_MAX_UNCOMPRESSED_SIZE", 64)
    member_open = mocker.patch.object(storage_module.zipfile.ZipFile, "open")

    with pytest.raises(ValueError, match="Распакованный размер"):
        load_profile_from_file(file_path)

    member_open.assert_not_called()


@pytest.mark.parametrize("payload", [b"[]", b'{"version": "2.0"}', b"not-json"])
def test_invalid_profile_payload_is_rejected(tmp_path: Path, payload: bytes) -> None:
    file_path = tmp_path / "invalid.chprofile"
    _write_raw_profile(file_path, payload)

    with pytest.raises((ValueError, TypeError)):
        load_profile_from_file(file_path)
    assert check_profile_compatibility(file_path).status in ("invalid", "unsupported_schema")


def test_duplicate_and_extra_zip_members_are_rejected(tmp_path: Path) -> None:
    duplicate_path = tmp_path / "duplicate.chprofile"
    with zipfile.ZipFile(duplicate_path, "w") as zip_file:
        zip_file.writestr("profile.json", _profile().model_dump_json())
        with pytest.warns(UserWarning, match="Duplicate name"):
            zip_file.writestr("profile.json", _profile().model_dump_json())
    with pytest.raises(ValueError, match="единственный profile.json"):
        load_profile_from_file(duplicate_path)

    extra_path = tmp_path / "extra.chprofile"
    with zipfile.ZipFile(extra_path, "w") as zip_file:
        zip_file.writestr("profile.json", _profile().model_dump_json())
        zip_file.writestr("../outside", b"unsafe")
    with pytest.raises(ValueError, match="единственный profile.json"):
        load_profile_from_file(extra_path)


def test_compressed_size_limit_rejects_member_before_read(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "compressed-limit.chprofile"
    _write_raw_profile(file_path, _profile().model_dump_json().encode("utf-8"))
    info = zipfile.ZipInfo("profile.json", date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_size = 4097
    mocker.patch.object(storage_module, "_MAX_ARCHIVE_SIZE", 4096)
    mocker.patch.object(storage_module.zipfile.ZipFile, "infolist", return_value=[info])
    member_open = mocker.patch.object(storage_module.zipfile.ZipFile, "open")

    with pytest.raises(ValueError, match="Сжатый размер"):
        load_profile_from_file(file_path)

    member_open.assert_not_called()


def test_actual_read_limit_stops_oversized_member(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "actual-limit.chprofile"
    _write_raw_profile(file_path, _profile().model_dump_json().encode("utf-8"))
    mocker.patch.object(storage_module, "_MAX_UNCOMPRESSED_SIZE", 8192)
    mocker.patch.object(storage_module, "_READ_CHUNK_SIZE", 4096)

    def oversized_read(self: zipfile.ZipExtFile, size: int = -1) -> bytes:
        return b"x" * 9000

    mocker.patch.object(storage_module.zipfile.ZipExtFile, "read", oversized_read)
    with pytest.raises(ValueError, match="Фактический размер"):
        load_profile_from_file(file_path)


@pytest.mark.parametrize("encryption_flag", [0x1, 0x40])
def test_zip_encrypted_member_is_rejected(
    tmp_path: Path, mocker: MockerFixture, encryption_flag: int
) -> None:
    file_path = tmp_path / "zip-encrypted.chprofile"
    _write_raw_profile(file_path, _profile().model_dump_json().encode("utf-8"))
    info = zipfile.ZipInfo("profile.json")
    info.flag_bits |= encryption_flag
    mocker.patch.object(storage_module.zipfile.ZipFile, "infolist", return_value=[info])

    with pytest.raises(ValueError, match="profile.json не читается"):
        load_profile_from_file(file_path)


def test_unsupported_zip_compression_is_rejected(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "compression.chprofile"
    _write_raw_profile(file_path, _profile().model_dump_json().encode("utf-8"))
    info = zipfile.ZipInfo("profile.json", date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_BZIP2
    mocker.patch.object(storage_module.zipfile.ZipFile, "infolist", return_value=[info])
    member_open = mocker.patch.object(storage_module.zipfile.ZipFile, "open")

    with pytest.raises(ValueError, match="метод сжатия"):
        load_profile_from_file(file_path)

    member_open.assert_not_called()


def test_load_never_extracts_zip(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "safe.chprofile"
    save_profile_to_file(_profile(), file_path)
    extractall = mocker.patch.object(storage_module.zipfile.ZipFile, "extractall")

    load_profile_from_file(file_path)

    extractall.assert_not_called()


@pytest.mark.parametrize("kdf", ["scrypt", "pbkdf2"])
def test_compatibility_and_migration_of_legacy_fernet(
    tmp_path: Path, kdf: crypto_module.KdfName
) -> None:
    file_path = tmp_path / "legacy.chprofile"
    _write_legacy_profile(file_path, "legacy-password")

    no_password = check_profile_compatibility(file_path)
    assert no_password.status == "password_required"
    assert no_password.encryption == "legacy_fernet"
    assert no_password.migration_required is True
    previous_bytes = file_path.read_bytes()
    with pytest.raises(ValueError, match="Миграция профиля невозможна"):
        migrate_profile_file(file_path)
    assert file_path.read_bytes() == previous_bytes

    wrong_password = check_profile_compatibility(file_path, password="wrong")
    assert wrong_password.status == "wrong_password"

    ready = check_profile_compatibility(file_path, password="legacy-password")
    assert ready.status == "migration_required"
    assert ready.readable is True

    result = migrate_profile_file(file_path, password="legacy-password", kdf=kdf)
    assert result.migrated is True
    assert result.report.status == "current"
    assert result.report.kdf == kdf
    assert load_profile_from_file(file_path, password="legacy-password") == _profile()

    migrated_bytes = file_path.read_bytes()
    migrated_mtime = file_path.stat().st_mtime_ns
    second = migrate_profile_file(file_path, password="legacy-password")
    assert second.migrated is False
    assert file_path.read_bytes() == migrated_bytes
    assert file_path.stat().st_mtime_ns == migrated_mtime


def test_plain_profile_migration_is_noop_and_password_is_not_required(tmp_path: Path) -> None:
    file_path = tmp_path / "plain.chprofile"
    save_profile_to_file(_profile(), file_path)
    previous_bytes = file_path.read_bytes()
    previous_mtime = file_path.stat().st_mtime_ns

    report = check_profile_compatibility(file_path, password="ignored")
    assert report.status == "password_not_required"
    assert report.migration_required is False
    assert migrate_profile_file(file_path, password="ignored").migrated is False
    assert file_path.read_bytes() == previous_bytes
    assert file_path.stat().st_mtime_ns == previous_mtime


def test_failed_migration_preserves_legacy_file(tmp_path: Path) -> None:
    file_path = tmp_path / "legacy.chprofile"
    _write_legacy_profile(file_path, "legacy-password")
    previous_bytes = file_path.read_bytes()

    with pytest.raises(ValueError, match="Миграция профиля невозможна"):
        migrate_profile_file(file_path, password="wrong")

    assert file_path.read_bytes() == previous_bytes


def test_atomic_replace_failure_preserves_legacy_file_during_migration(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    file_path = tmp_path / "legacy.chprofile"
    _write_legacy_profile(file_path, "legacy-password")
    previous_bytes = file_path.read_bytes()
    mocker.patch("chutils.fs.os.replace", side_effect=OSError("replace failed"))

    with pytest.raises(OSError, match="replace failed"):
        migrate_profile_file(file_path, password="legacy-password")

    assert file_path.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [file_path]


def test_unsupported_schema_is_reported_and_not_migrated(tmp_path: Path) -> None:
    file_path = tmp_path / "future.chprofile"
    _write_raw_profile(file_path, b'{"version": "2.0"}')

    report = check_profile_compatibility(file_path)
    assert report.status == "unsupported_schema"
    assert report.supported is False
    with pytest.raises(ValueError, match="Миграция профиля невозможна"):
        migrate_profile_file(file_path)
    with pytest.raises(ValueError, match="Неподдерживаемая версия схемы"):
        load_profile_from_file(file_path)


def test_missing_profile_compatibility_is_invalid(tmp_path: Path) -> None:
    report = check_profile_compatibility(tmp_path / "missing.chprofile")

    assert report.status == "invalid"
    assert report.supported is False
    assert report.readable is False
    with pytest.raises(FileNotFoundError):
        migrate_profile_file(tmp_path / "missing.chprofile")


def test_versioned_compatibility_matrix_and_noop_migration(tmp_path: Path) -> None:
    file_path = tmp_path / "versioned.chprofile"
    save_profile_to_file(_profile(), file_path, password="secret")

    no_password = check_profile_compatibility(file_path)
    assert no_password.status == "password_required"
    assert no_password.encryption == "versioned"
    assert no_password.envelope_version == 1
    assert no_password.kdf == "scrypt"
    assert no_password.supported is True
    assert no_password.readable is False
    assert no_password.migration_required is False
    previous_bytes = file_path.read_bytes()
    previous_mtime = file_path.stat().st_mtime_ns
    no_password_result = migrate_profile_file(file_path)
    assert no_password_result.migrated is False
    assert no_password_result.report.status == "password_required"
    assert file_path.read_bytes() == previous_bytes
    assert file_path.stat().st_mtime_ns == previous_mtime

    wrong_password = check_profile_compatibility(file_path, password="wrong")
    assert wrong_password.status == "wrong_password"
    assert "неверный пароль" in wrong_password.message.lower()

    current = check_profile_compatibility(file_path, password="secret")
    assert current.status == "current"
    assert current.readable is True
    previous_bytes = file_path.read_bytes()
    previous_mtime = file_path.stat().st_mtime_ns
    result = migrate_profile_file(file_path, password="secret")
    assert result.migrated is False
    assert result.report.status == "current"
    assert file_path.read_bytes() == previous_bytes
    assert file_path.stat().st_mtime_ns == previous_mtime


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        pytest.param(
            _envelope_payload({"cipher": "AES-256-GCM", "kdf": "scrypt"}, version=2),
            "unsupported_version",
            id="future-version",
        ),
        pytest.param(_envelope_payload(_header("unknown")), "unsupported_kdf", id="unknown-kdf"),
        pytest.param(_envelope_payload(_header(123)), "invalid", id="numeric-kdf"),
        pytest.param(_envelope_payload(_header(None)), "invalid", id="null-kdf"),
        pytest.param(_envelope_payload(_header([])), "invalid", id="list-kdf"),
        pytest.param(_envelope_payload(_header({})), "invalid", id="object-kdf"),
    ],
)
def test_unsupported_envelope_is_reported_before_migration(
    tmp_path: Path, payload: bytes, status: str
) -> None:
    file_path = tmp_path / "unsupported.chprofile"
    _write_raw_profile(file_path, payload)
    previous_bytes = file_path.read_bytes()

    report = check_profile_compatibility(file_path, password="secret")

    assert report.status == status
    assert report.encryption == "versioned"
    assert report.supported is False
    assert report.readable is False
    with pytest.raises(ValueError, match="Миграция профиля невозможна"):
        migrate_profile_file(file_path, password="secret")
    assert file_path.read_bytes() == previous_bytes


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_cryptography_is_reported_as_dependency_required(
    tmp_path: Path, mocker: MockerFixture, legacy: bool
) -> None:
    file_path = tmp_path / "dependency.chprofile"
    if legacy:
        _write_legacy_profile(file_path, "secret")
    else:
        _write_raw_profile(file_path, _envelope_payload(_header("argon2id")))
    dependency_flag = "_HAS_CRYPTOGRAPHY" if legacy else "_HAS_ARGON2"
    mocker.patch.object(crypto_module, dependency_flag, False)

    report = check_profile_compatibility(file_path, password="secret")

    assert report.status == "dependency_required"
    assert report.supported is False
    assert report.readable is False


@pytest.mark.parametrize("legacy", [False, True])
def test_plaintext_limit_after_decryption_is_invalid(
    tmp_path: Path, mocker: MockerFixture, legacy: bool
) -> None:
    file_path = tmp_path / "plaintext-limit.chprofile"
    if legacy:
        _write_legacy_profile(file_path, "secret")
    else:
        save_profile_to_file(_profile(), file_path, password="secret")
    mocker.patch.object(storage_module, "_MAX_PLAINTEXT_SIZE", 8)

    report = check_profile_compatibility(file_path, password="secret")

    assert report.status == "invalid"
    assert report.readable is False
    with pytest.raises(ValueError, match="Открытый размер"):
        load_profile_from_file(file_path, password="secret")


def test_json_recursion_error_is_reported_as_invalid(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "deep.chprofile"
    _write_raw_profile(file_path, b'{"nested":[]}')
    mocker.patch.object(storage_module.json, "loads", side_effect=RecursionError)

    report = check_profile_compatibility(file_path)

    assert report.status == "invalid"
    assert "вложенность" in report.message


def test_corrupted_deflate_is_reported_as_invalid(tmp_path: Path, mocker: MockerFixture) -> None:
    file_path = tmp_path / "corrupt.chprofile"
    _write_raw_profile(file_path, _profile().model_dump_json().encode("utf-8"))
    mocker.patch.object(
        storage_module.zipfile.ZipExtFile,
        "read",
        side_effect=zlib.error("invalid deflate stream"),
    )

    report = check_profile_compatibility(file_path)

    assert report.status == "invalid"
    assert report.encryption == "unknown"


@pytest.mark.parametrize("failure", ["encryption", "zip"])
def test_encryption_or_zip_failure_preserves_previous_profile(
    tmp_path: Path, mocker: MockerFixture, failure: str
) -> None:
    file_path = tmp_path / "failure.chprofile"
    save_profile_to_file(_profile(), file_path, password="old-secret")
    previous_bytes = file_path.read_bytes()
    if failure == "encryption":
        mocker.patch.object(
            storage_module, "encrypt_portable", side_effect=RuntimeError("encryption failed")
        )
    else:
        mocker.patch.object(
            storage_module.zipfile.ZipFile,
            "writestr",
            side_effect=RuntimeError("zip failed"),
        )

    with pytest.raises(RuntimeError, match=f"{failure} failed"):
        save_profile_to_file(_profile(), file_path, password="new-secret")

    assert file_path.read_bytes() == previous_bytes
    assert list(tmp_path.iterdir()) == [file_path]
