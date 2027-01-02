"""Модели реестра профилей, fencing-аренды, манифеста переносимости и отчётов."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from browser_stealth.errors import JSONScalar
from browser_stealth.redaction import DEFAULT_REDACTION_POLICY, _is_sensitive_key

ProfileLifecycleState = Literal["active", "archived", "deleted"]
PortabilitySupport = Literal["supported", "unsupported", "partial", "excluded"]

_FORBIDDEN_METADATA_KEYS = frozenset(
    {"password", "passwd", "secret", "token", "proxy_password", "credentials", "cookie", "cookies"}
)


class _StrictProfileModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ImportPolicy(str, Enum):
    """Политика разрешения конфликтов при импорте переносимого профиля."""

    REPLACE = "replace"
    MERGE = "merge"
    FAIL_ON_CONFLICT = "fail_on_conflict"


class PortabilityManifest(_StrictProfileModel):
    """Честное описание переносимости категорий данных между backend'ами."""

    schema_version: Literal[1] = 1
    source_backend: str = "unknown"
    target_backend: str | None = None
    full_backup: bool = False
    cookies: PortabilitySupport = "supported"
    local_storage: PortabilitySupport = "supported"
    session_storage: PortabilitySupport = "unsupported"
    indexeddb: PortabilitySupport = "unsupported"
    preferences: PortabilitySupport = "partial"
    extensions: PortabilitySupport = "excluded"

    @model_validator(mode="after")
    def _validate_honest_backup(self) -> Self:
        categories = (
            self.cookies,
            self.local_storage,
            self.session_storage,
            self.indexeddb,
            self.preferences,
            self.extensions,
        )
        if self.full_backup and any(item != "supported" for item in categories):
            raise ValueError(
                "Нельзя объявлять результат полным backup, если часть категорий не поддерживается"
            )
        return self


class ProfileRef(_StrictProfileModel):
    """Безопасная ссылка на арендованный профиль для передачи в BrowserSession."""

    profile_id: str
    profile_dir: Path
    lease_token: str = Field(repr=False)
    fencing_token: int = Field(ge=1)
    registry_db_path: Path | None = None

    @field_validator("profile_dir")
    @classmethod
    def _normalize_dir(cls, value: Path) -> Path:
        return value.expanduser().resolve()


class ProfileRecord(_StrictProfileModel):
    """Запись о профиле в реестре (только метаданные и нормализованный путь)."""

    schema_version: Literal[1] = 1
    id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    profile_dir: Path
    manifest_version: int = Field(default=1, ge=1)
    created_at: float
    fingerprint_metadata: dict[str, JSONScalar] = Field(default_factory=dict)
    portability: PortabilityManifest = Field(default_factory=PortabilityManifest)
    state: ProfileLifecycleState = "active"
    last_used_at: float | None = None
    chromium_locked: bool = False
    possibly_stale_process: bool = False

    @field_validator("profile_dir")
    @classmethod
    def _normalize_dir(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @field_validator("fingerprint_metadata")
    @classmethod
    def _reject_secret_keys(cls, value: dict[str, JSONScalar]) -> dict[str, JSONScalar]:
        for key in value:
            folded = key.casefold()
            if (
                folded in _FORBIDDEN_METADATA_KEYS
                or _is_sensitive_key(key, DEFAULT_REDACTION_POLICY)
                or any(
                    marker in folded
                    for marker in ("password", "passwd", "secret", "token", "cookie", "api_key")
                )
            ):
                raise ValueError(f"Секретное поле {key!r} запрещено хранить в реестре профилей")
        return value


class ProfileLeaseRecord(_StrictProfileModel):
    """Запись об аренде профиля с монотонным fencing_token."""

    profile_id: str
    owner_id: str
    lease_token: str = Field(repr=False)
    fencing_token: int = Field(ge=1)
    lease_until: float
    last_heartbeat: float
    acquired_at: float
    released_at: float | None = None


class ProfileTransferReport(_StrictProfileModel):
    """Безопасный отчёт о переносе данных профиля без значений cookies и storage."""

    schema_version: Literal[1] = 1
    required_schema_version: int = 1
    import_policy: ImportPolicy
    source_backend: str
    target_backend: str
    transferred: dict[str, int] = Field(default_factory=dict)
    skipped: dict[str, str] = Field(default_factory=dict)
    corrupted_items: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


__all__ = [
    "ImportPolicy",
    "PortabilityManifest",
    "PortabilitySupport",
    "ProfileLeaseRecord",
    "ProfileLifecycleState",
    "ProfileRecord",
    "ProfileRef",
    "ProfileTransferReport",
]
