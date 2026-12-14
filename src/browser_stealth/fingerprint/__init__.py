"""Подсистема комбинаторного синтеза цифровой личности браузера (Fingerprint Synthesizer)."""

from __future__ import annotations

from .chromium_cpp import (
    auto_update_fingerprint_chromium_if_due,
    build_fingerprint_chromium_args,
    install_fingerprint_chromium,
    seed_to_chromium_int,
    update_fingerprint_chromium,
)
from .chromium_install import (
    Installation,
    PruneResult,
    discover_fingerprint_chromium_executable,
    get_default_fingerprint_chromium_dir,
    list_fingerprint_chromium_installations,
    prune_fingerprint_chromium,
    uninstall_fingerprint_chromium,
)
from .models import (
    AudioFingerprint,
    FingerprintProfile,
    HardwareFingerprint,
    MediaDeviceItem,
    ScreenFingerprint,
    WebGLFingerprint,
)
from .synthesizer import FingerprintSynthesizer

__all__ = [
    "AudioFingerprint",
    "FingerprintProfile",
    "FingerprintSynthesizer",
    "HardwareFingerprint",
    "Installation",
    "MediaDeviceItem",
    "PruneResult",
    "ScreenFingerprint",
    "WebGLFingerprint",
    "auto_update_fingerprint_chromium_if_due",
    "build_fingerprint_chromium_args",
    "discover_fingerprint_chromium_executable",
    "get_default_fingerprint_chromium_dir",
    "install_fingerprint_chromium",
    "list_fingerprint_chromium_installations",
    "prune_fingerprint_chromium",
    "seed_to_chromium_int",
    "uninstall_fingerprint_chromium",
    "update_fingerprint_chromium",
]
