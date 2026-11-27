"""Инициализация пакета профилей браузеров."""

from browser_stealth.profiles._registry_models import (
    ImportPolicy,
    PortabilityManifest,
    PortabilitySupport,
    ProfileLeaseRecord,
    ProfileLifecycleState,
    ProfileRecord,
    ProfileRef,
    ProfileTransferReport,
)
from browser_stealth.profiles.hygiene import (
    clean_profile_cache,
    is_profile_locked,
    sanitize_profile,
    sanitize_profile_crash_state,
)
from browser_stealth.profiles.manager import ProfileManager
from browser_stealth.profiles.models import (
    BrowserProfile,
    CookieData,
    HeaderData,
    ProfileApplicationCategory,
    ProfileApplicationItem,
    ProfileApplicationReport,
    StorageData,
)
from browser_stealth.profiles.portability import (
    apply_import_policy,
    build_backend_manifest,
    export_transfer_archive,
    validate_transfer_archive,
)
from browser_stealth.profiles.registry import (
    ProfileLease,
    ProfileRegistry,
)
from browser_stealth.profiles.rotation import (
    LeastUsedRotation,
    ProfileRotationStrategy,
    RandomRotation,
    RoundRobinRotation,
    StickyAffinityRotation,
)
from browser_stealth.profiles.storage import (
    ProfileCompatibilityReport,
    ProfileMigrationResult,
    check_profile_compatibility,
    load_profile_from_file,
    migrate_profile_file,
    save_profile_to_file,
)

__all__ = [
    "BrowserProfile",
    "CookieData",
    "HeaderData",
    "ImportPolicy",
    "LeastUsedRotation",
    "PortabilityManifest",
    "PortabilitySupport",
    "ProfileApplicationCategory",
    "ProfileApplicationItem",
    "ProfileApplicationReport",
    "ProfileCompatibilityReport",
    "ProfileLease",
    "ProfileLeaseRecord",
    "ProfileLifecycleState",
    "ProfileManager",
    "ProfileMigrationResult",
    "ProfileRecord",
    "ProfileRef",
    "ProfileRegistry",
    "ProfileRotationStrategy",
    "ProfileTransferReport",
    "RandomRotation",
    "RoundRobinRotation",
    "StickyAffinityRotation",
    "StorageData",
    "apply_import_policy",
    "build_backend_manifest",
    "check_profile_compatibility",
    "clean_profile_cache",
    "export_transfer_archive",
    "is_profile_locked",
    "load_profile_from_file",
    "migrate_profile_file",
    "sanitize_profile",
    "sanitize_profile_crash_state",
    "save_profile_to_file",
    "validate_transfer_archive",
]
