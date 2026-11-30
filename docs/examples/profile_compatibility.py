"""Проверка совместимости и явная миграция профиля без изменений текущего файла."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth import BrowserProfile, ProfileManager

with TemporaryDirectory() as tmp_dir:
    path = ProfileManager.save(
        BrowserProfile(engine_origin="selenium"),
        Path(tmp_dir) / "account.chprofile",
    )
    report = ProfileManager.check_compatibility(path)
    print(report.status, report.encryption, report.kdf, report.migration_required)
    assert report.status == "current"
    assert not report.migration_required

    result = ProfileManager.migrate(path, kdf="scrypt")
    assert not result.migrated
