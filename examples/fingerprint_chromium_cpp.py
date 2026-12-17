"""Генерация CLI-флагов для fingerprint-chromium (C++ спуфинг) без запуска браузера."""

from browser_stealth.fingerprint import (
    build_fingerprint_chromium_args,
    get_default_fingerprint_chromium_dir,
    seed_to_chromium_int,
)

seed_int = seed_to_chromium_int("account_42")
assert 1 <= seed_int <= 2_147_483_646

args = build_fingerprint_chromium_args(
    seed="account_42",
    platform="windows",
    platform_version="15.0.0",
    brand="Chrome",
    brand_version="135.0.0.0",
    hardware_concurrency=8,
    timezone="Europe/Berlin",
    locale="de-DE",
    languages=["de-DE", "en-US"],
)

assert f"--fingerprint={seed_int}" in args
assert "--fingerprint-platform=windows" in args
assert "--timezone=Europe/Berlin" in args
print(get_default_fingerprint_chromium_dir(), args)
