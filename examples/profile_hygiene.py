"""Гигиена тестового профиля Chromium во временном каталоге."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth.fs import atomic_write, ensure_dir
from browser_stealth.profiles.hygiene import (
    clean_profile_cache,
    is_profile_locked,
    sanitize_profile,
    sanitize_profile_crash_state,
)

with TemporaryDirectory() as tmp_dir:
    profile_path = Path(tmp_dir)
    cache_file = profile_path / "Default" / "Cache" / "cached.bin"
    ensure_dir(cache_file.parent)
    atomic_write(cache_file, data=b"temporary", mode="wb")

    assert not is_profile_locked(profile_path)
    sanitize_profile_crash_state(profile_path)
    sanitize_profile(profile_path)
    freed_bytes = clean_profile_cache(
        profile_path,
        extra_subdirs=["Default/Storage Cache"],
    )
    assert freed_bytes >= len(b"temporary")
