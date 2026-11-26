"""Модели данных профилей и сессий браузеров."""

from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from browser_stealth.exceptions import BrowserSessionProfileError


class CookieData(BaseModel):
    """Данные Cookie записи."""

    name: str
    value: str
    domain: str
    path: str = "/"
    expires: float | None = None
    http_only: bool = False
    secure: bool = False
    same_site: Literal["Strict", "Lax", "None"] | None = None


class StorageData(BaseModel):
    """Данные хранилищ браузера (LocalStorage, SessionStorage, IndexedDB)."""

    local_storage: dict[str, dict[str, str]] = Field(default_factory=dict)
    session_storage: dict[str, dict[str, str]] = Field(default_factory=dict)
    indexed_db: dict[str, dict[str, str]] = Field(default_factory=dict)


class HeaderData(BaseModel):
    """Метаданные заголовков и браузера."""

    user_agent: str | None = None
    accept_language: str | None = None
    sec_ch_ua: str | None = None
    custom_headers: dict[str, str] = Field(default_factory=dict)


ProfileApplicationCategory: TypeAlias = Literal[
    "cookies",
    "local_storage",
    "session_storage",
    "indexed_db",
    "headers",
    "user_agent",
]


class ProfileApplicationItem(BaseModel):
    """Безопасный результат применения одной категории данных профиля."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: ProfileApplicationCategory
    status: Literal["applied", "skipped", "failed"]
    reason: str | None = None


class ProfileApplicationReport(BaseModel):
    """Отчёт о применении профиля без значений cookies, заголовков и хранилищ."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    items: tuple[ProfileApplicationItem, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def applied(self) -> tuple[ProfileApplicationItem, ...]:
        """Возвращает успешно применённые элементы."""
        return tuple(item for item in self.items if item.status == "applied")

    @property
    def skipped(self) -> tuple[ProfileApplicationItem, ...]:
        """Возвращает пропущенные элементы."""
        return tuple(item for item in self.items if item.status == "skipped")

    @property
    def failed(self) -> tuple[ProfileApplicationItem, ...]:
        """Возвращает элементы с ошибками применения."""
        return tuple(item for item in self.items if item.status == "failed")


class BrowserProfile(BaseModel):
    """Универсальная модель профиля браузера для экспорта/импорта."""

    version: str = "1.0"
    engine_origin: str | None = None
    cookies: list[CookieData] = Field(default_factory=list)
    storage: StorageData = Field(default_factory=StorageData)
    headers: HeaderData = Field(default_factory=HeaderData)
    metadata: dict[str, str] = Field(default_factory=dict)


def _safe_profile_error(profile: BrowserProfile, error: BaseException) -> str:
    """Возвращает обобщённое сообщение без данных профиля и backend."""
    del profile
    return f"{type(error).__name__}: ошибка применения профиля"


def _interrupted_profile_report(
    provider: str,
    items: tuple[ProfileApplicationItem, ...],
    warnings: tuple[str, ...],
) -> ProfileApplicationReport:
    """Дополняет отчёт категориями, не достигнутыми до strict-ошибки."""
    present = {item.category for item in items}
    categories: tuple[ProfileApplicationCategory, ...] = (
        "cookies",
        "local_storage",
        "session_storage",
        "indexed_db",
        "headers",
        "user_agent",
    )
    skipped = tuple(
        ProfileApplicationItem(
            category=category,
            status="skipped",
            reason="Применение прервано после ошибки",
        )
        for category in categories
        if category not in present
    )
    return ProfileApplicationReport(
        provider=provider,
        items=(*items, *skipped),
        warnings=warnings,
    )


class _ProfileApplicationError(BrowserSessionProfileError, RuntimeError):
    """Strict-ошибка адаптера с сохранённым безопасным отчётом."""

    def __init__(
        self,
        message: str,
        *,
        report: ProfileApplicationReport,
    ) -> None:
        """Создаёт ошибку без потери отчёта при переводе на границе сессии."""
        super().__init__(message, operation="profile_data")
        self.report = report
