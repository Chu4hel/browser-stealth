"""Сохранение и загрузка открытого BrowserProfile во временном каталоге."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth import BrowserProfile, ProfileManager

with TemporaryDirectory() as tmp_dir:
    profile = BrowserProfile(
        engine_origin="playwright",
        metadata={"account": "account_01"},
    )
    path = ProfileManager.save(profile, Path(tmp_dir) / "account.chprofile")
    loaded = ProfileManager.load(path)

    assert loaded.metadata["account"] == "account_01"
    print(path.name)
