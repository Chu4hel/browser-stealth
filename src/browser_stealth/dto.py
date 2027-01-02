"""Публичные версионированные и безопасные DTO для браузера, вкладок, снимков и профилей."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from browser_stealth.errors import JSONValue, SafeCause
from browser_stealth.profiles.models import ProfileApplicationReport
from browser_stealth.redaction import safe_message, safe_url
from browser_stealth.session.models import (
    BrowserMode,
    BrowserProvider,
    BrowserSessionState,
    BrowserSessionStatus,
    ConnectionMode,
    ProviderCapabilities,
    ProxySummary,
    ResourceOwnership,
)


class _StrictDTO(BaseModel):
    """Базовый контракт строгих неизменяемых DTO."""

    model_config = ConfigDict(frozen=True, extra="forbid")


def _safe_float(value: object, default: float = 0.0) -> float:
    """Безопасно преобразует значение в float, возвращая default при ошибке.

    Args:
        value: Исходное значение из сырого словаря.
        default: Значение по умолчанию при нечисловом входе.

    Returns:
        Число float или default.
    """
    if isinstance(value, (int, float, str)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    return default


class BrowserStatus(_StrictDTO):
    """Публичный безопасный статус браузера и управляемой сессии."""

    schema_version: Literal[1] = 1
    state: BrowserSessionState = "new"
    provider: BrowserProvider = "nodriver"
    mode: BrowserMode = "auto"
    connection_mode: ConnectionMode | None = None
    ownership: ResourceOwnership | None = None
    connected: bool = False
    health: Literal["connected", "disconnected", "unknown"] = "unknown"
    capabilities: ProviderCapabilities = Field(default_factory=ProviderCapabilities)
    proxy: ProxySummary | None = None
    cleanup_complete: bool = True
    possible_resource_leak: bool = False
    last_error: SafeCause | None = None
    diagnostic: dict[str, JSONValue] | None = None

    @classmethod
    def from_session_status(cls, status: BrowserSessionStatus) -> BrowserStatus:
        """Преобразует BrowserSessionStatus в версионированный публичный BrowserStatus.

        Args:
            status: Внутренний статус сессии браузера.

        Returns:
            Версионированный публичный объект статуса ``BrowserStatus``.
        """
        return cls(
            state=status.state,
            provider=status.provider,
            mode=status.requested_mode,
            connection_mode=status.connection_mode,
            ownership=status.ownership,
            connected=status.connected,
            health=status.health,
            capabilities=status.capabilities,
            proxy=status.proxy.effective or status.proxy.requested,
            cleanup_complete=status.cleanup_complete,
            possible_resource_leak=status.possible_resource_leak,
            last_error=status.last_error,
        )


class TabInfo(_StrictDTO):
    """Безопасное описание вкладки браузера без query string и секретов."""

    schema_version: Literal[1] = 1
    tab_id: str
    provider: str
    active: bool = False
    title: str = ""
    url: str | None = None
    state: Literal["open", "loading", "closed", "crashed", "unknown"] = "open"

    @field_validator("url")
    @classmethod
    def _sanitize_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return safe_url(value)

    @field_validator("title")
    @classmethod
    def _sanitize_title(cls, value: str) -> str:
        return safe_message(value)


class ViewportInfo(_StrictDTO):
    """Размеры viewport и прокрутки страницы."""

    width: float = Field(ge=0.0)
    height: float = Field(ge=0.0)
    scroll_x: float = 0.0
    scroll_y: float = 0.0


class PageNodeInfo(_StrictDTO):
    """Типизированное безопасное описание узла страницы из inspect."""

    tag: str
    role: str = ""
    name: str = ""
    text: str = ""
    selector: str = ""
    box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    visible: bool = False
    enabled: bool = True
    attrs: dict[str, str] = Field(default_factory=dict)


class PageSnapshot(_StrictDTO):
    """Версионированный типизированный снимок страницы без сырого DOM и секретов."""

    schema_version: Literal[1] = 1
    session_id: str | None = None
    page_id: str | None = None
    url: str = ""
    title: str = ""
    viewport: ViewportInfo = Field(default_factory=lambda: ViewportInfo(width=0.0, height=0.0))
    nodes: tuple[PageNodeInfo, ...] = ()
    total: int = Field(default=0, ge=0)
    truncated: bool = False

    @field_validator("url")
    @classmethod
    def _sanitize_url(cls, value: str) -> str:
        return safe_url(value)

    @field_validator("title")
    @classmethod
    def _sanitize_title(cls, value: str) -> str:
        return safe_message(value)

    @classmethod
    def from_raw_dict(
        cls,
        payload: dict[str, object],
        *,
        session_id: str | None = None,
        page_id: str | None = None,
    ) -> Self:
        """Строит PageSnapshot из нормализованного/отредактированного словаря inspect.

        Args:
            payload: Словарь с данными снимка страницы от модуля инспекции.
            session_id: Идентификатор сессии браузера, если известен.
            page_id: Идентификатор страницы, если известен.

        Returns:
            Экземпляр ``PageSnapshot``, сформированный из входного словаря.
        """
        raw_vp = payload.get("viewport")
        vp_dict = raw_vp if isinstance(raw_vp, dict) else {}
        viewport = ViewportInfo(
            width=_safe_float(vp_dict.get("width")),
            height=_safe_float(vp_dict.get("height")),
            scroll_x=_safe_float(vp_dict.get("scrollX", vp_dict.get("scroll_x"))),
            scroll_y=_safe_float(vp_dict.get("scrollY", vp_dict.get("scroll_y"))),
        )
        raw_nodes = payload.get("nodes")
        nodes: list[PageNodeInfo] = []
        if isinstance(raw_nodes, list):
            for item in raw_nodes:
                if not isinstance(item, dict):
                    continue
                raw_box = item.get("box")
                box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
                if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4:
                    box = (
                        _safe_float(raw_box[0]),
                        _safe_float(raw_box[1]),
                        _safe_float(raw_box[2]),
                        _safe_float(raw_box[3]),
                    )
                raw_attrs = item.get("attrs")
                attrs = (
                    {str(k): str(v) for k, v in raw_attrs.items()}
                    if isinstance(raw_attrs, dict)
                    else {}
                )
                nodes.append(
                    PageNodeInfo(
                        tag=str(item.get("tag", "")),
                        role=str(item.get("role", "")),
                        name=str(item.get("name", "")),
                        text=str(item.get("text", "")),
                        selector=str(item.get("selector", "")),
                        box=box,
                        visible=bool(item.get("visible", False)),
                        enabled=bool(item.get("enabled", True)),
                        attrs=attrs,
                    )
                )
        raw_total = payload.get("total", len(nodes))
        total = int(raw_total) if isinstance(raw_total, (int, float)) else len(nodes)
        return cls(
            session_id=session_id,
            page_id=page_id,
            url=str(payload.get("url", "") or ""),
            title=str(payload.get("title", "") or ""),
            viewport=viewport,
            nodes=tuple(nodes),
            total=max(0, total),
            truncated=bool(payload.get("truncated", False)),
        )


class DownloadResult(_StrictDTO):
    """Безопасный результат загрузки файла."""

    schema_version: Literal[1] = 1
    artifact_id: str
    source_url: str | None = None
    filename: str
    mime_type: str | None = None
    size_bytes: int = Field(ge=0)
    status: Literal["completed", "failed", "cancelled"] = "completed"

    @field_validator("source_url")
    @classmethod
    def _sanitize_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return safe_url(value)


class ProfileReport(_StrictDTO):
    """Безопасный отчёт о состоянии и переносимости профиля."""

    schema_version: Literal[1] = 1
    profile_id: str
    state: Literal["ready", "active", "locked", "corrupted", "missing", "closed"] = "ready"
    portability_capabilities: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    last_used_at: str | None = None
    application_report: ProfileApplicationReport | None = None


__all__ = [
    "BrowserStatus",
    "DownloadResult",
    "PageNodeInfo",
    "PageSnapshot",
    "ProfileReport",
    "TabInfo",
    "ViewportInfo",
]
