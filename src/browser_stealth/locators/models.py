"""Публичные безопасные модели локаторов, ссылок и метаданных разрешения."""

from __future__ import annotations

import hashlib
import math
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

LocatorState = Literal["attached", "visible", "enabled", "editable"]
StrategyKind = Literal[
    "css",
    "xpath",
    "test_id",
    "role",
    "text",
    "visible_candidate",
    "vision",
    "native_locator",
    "element_ref",
]
CandidateKind = Literal[
    "button",
    "link",
    "input",
    "select",
    "textarea",
    "checkbox",
    "radio",
    "switch",
    "tab",
    "menuitem",
    "option",
    "combobox",
    "interactive",
    "element",
]
PixelSpace = Literal["css_viewport", "device_pixels"]

_SENSITIVE_STRATEGIES = ("selector", "primary", "xpath", "test_id", "role", "name", "text", "scope")


class _StrictLocatorModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _require_non_blank(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not value.strip():
        raise ValueError(f"Поле {field_name!r} не может быть пустым")
    return value


def _validate_finite_bbox(bbox: tuple[float, float, float, float], name: str) -> None:
    x, y, width, height = bbox
    if not all(math.isfinite(item) for item in bbox):
        raise ValueError(f"{name} должен содержать только конечные числа")
    if x < 0 or y < 0:
        raise ValueError(f"{name}: координаты x и y не могут быть отрицательными")
    if width <= 0 or height <= 0:
        raise ValueError(f"{name}: width и height должны быть больше нуля")


class FrameSpec(_StrictLocatorModel):
    """Явное описание шага перехода во вложенный frame."""

    selector: str | None = Field(default=None, repr=False)
    name: str | None = Field(default=None, repr=False)
    url: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def _validate_single_criterion(self) -> Self:
        _require_non_blank(self.selector, "selector")
        _require_non_blank(self.name, "name")
        _require_non_blank(self.url, "url")
        provided = [key for key in ("selector", "name", "url") if getattr(self, key) is not None]
        if len(provided) != 1:
            raise ValueError("FrameSpec требует ровно одно из полей: selector, name или url")
        return self


class VisualQuery(_StrictLocatorModel):
    """Семантический запрос для vision-поиска по viewport."""

    text: str = Field(min_length=1, max_length=500, repr=False)
    region: tuple[float, float, float, float] | None = None

    @model_validator(mode="after")
    def _validate_query(self) -> Self:
        _require_non_blank(self.text, "text")
        if self.region is not None:
            _validate_finite_bbox(self.region, "region")
        return self


class VisionMatchSource(_StrictLocatorModel):
    """Привязка vision-результата к конкретному снимку, frame и документу."""

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    pixel_space: PixelSpace = "css_viewport"
    dpr: float = Field(default=1.0, gt=0.0)
    frame_path: tuple[str, ...] = ()
    document_key: str | None = None
    generation: int | None = None
    capture_id: str | None = None

    @model_validator(mode="after")
    def _validate_dpr(self) -> Self:
        if not math.isfinite(self.dpr):
            raise ValueError("dpr должен быть конечным положительным числом")
        return self


class VisionMatch(_StrictLocatorModel):
    """Совпадение, возвращённое vision-провайдером."""

    bbox: tuple[float, float, float, float]
    confidence: float
    label: str = Field(default="", max_length=200)
    source: VisionMatchSource | None = None

    @model_validator(mode="after")
    def _validate_match(self) -> Self:
        _validate_finite_bbox(self.bbox, "bbox")
        if not math.isfinite(self.confidence) or not (0.0 <= self.confidence <= 1.0):
            raise ValueError("confidence должен находиться в диапазоне [0.0, 1.0]")
        return self


class LocatorSpec(_StrictLocatorModel):
    """Типизированная спецификация поиска элемента с контролируемым healing."""

    frame: FrameSpec | tuple[FrameSpec, ...] | None = None
    primary: str | None = Field(default=None, repr=False)
    selector: str | None = Field(default=None, repr=False)
    xpath: str | None = Field(default=None, repr=False)
    test_id: str | None = Field(default=None, repr=False)
    role: str | None = Field(default=None, repr=False)
    name: str | None = Field(default=None, repr=False)
    text: str | None = Field(default=None, repr=False)
    exact: bool = False
    scope: str | None = Field(default=None, repr=False)
    shadow: bool = False
    state: LocatorState = "visible"
    strict: bool = True
    candidate_index: int | None = None
    fallbacks: tuple[LocatorSpec, ...] = ()
    vision: VisualQuery | None = None

    @property
    def css_selector(self) -> str | None:
        """Возвращает согласованный CSS-селектор из primary или selector."""
        return self.primary if self.primary is not None else self.selector

    @property
    def frame_steps(self) -> tuple[FrameSpec, ...]:
        """Возвращает нормализованный путь FrameSpec."""
        if self.frame is None:
            return ()
        if isinstance(self.frame, FrameSpec):
            return (self.frame,)
        return self.frame

    def digest(self) -> str:
        """Возвращает необратимый SHA-256 дайджест спецификации без раскрытия query.

        Returns:
            Первые 16 шестнадцатеричных символов SHA-256 дайджеста.
        """
        payload = "|".join(
            [
                self.css_selector or "",
                self.xpath or "",
                self.test_id or "",
                self.role or "",
                self.name or "",
                self.text or "",
                str(self.exact),
                self.scope or "",
                str(self.shadow),
                self.state,
                str(self.strict),
                str(self.candidate_index),
                str(len(self.frame_steps)),
                self.vision.text if self.vision is not None else "",
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @model_validator(mode="after")
    def _validate_spec(self) -> Self:
        for field_name in _SENSITIVE_STRATEGIES:
            _require_non_blank(getattr(self, field_name), field_name)

        if self.primary is not None and self.selector is not None and self.primary != self.selector:
            raise ValueError("Поля primary и selector не могут содержать разные значения")

        if self.name is not None and self.role is None:
            raise ValueError("Поле name требует указания role")

        if self.exact and self.text is None:
            raise ValueError("Флаг exact=True требует указания text")

        css = self.css_selector
        primary_mechanisms = [
            key
            for key, value in (("selector", css), ("xpath", self.xpath), ("test_id", self.test_id))
            if value is not None
        ]
        if len(primary_mechanisms) > 1:
            raise ValueError(
                "Одновременно допускается не более одного primary-механизма: selector, xpath или test_id"
            )

        if self.shadow and self.xpath is not None:
            raise ValueError("XPath не поддерживается вместе с shadow=True")

        if self.candidate_index is not None:
            if self.candidate_index < 0:
                raise ValueError("candidate_index должен быть >= 0")
            if self.strict:
                raise ValueError("candidate_index допускается только при strict=False")

        has_criterion = any(
            value is not None
            for value in (css, self.xpath, self.test_id, self.role, self.text, self.vision)
        )
        if not has_criterion:
            raise ValueError("LocatorSpec требует хотя бы один критерий поиска")

        for fb in self.fallbacks:
            if fb.fallbacks:
                raise ValueError("Вложенные fallbacks запрещены")
            if "frame" in fb.model_fields_set and fb.frame_steps != self.frame_steps:
                raise ValueError("Fallback не может переопределять frame основного LocatorSpec")
            if "scope" in fb.model_fields_set and fb.scope != self.scope:
                raise ValueError("Fallback не может переопределять scope основного LocatorSpec")
            if "state" in fb.model_fields_set and fb.state != self.state:
                raise ValueError("Fallback не может переопределять state основного LocatorSpec")
            if "shadow" in fb.model_fields_set and fb.shadow != self.shadow:
                raise ValueError("Fallback не может переопределять shadow основного LocatorSpec")

        return self


class FrameRef(_StrictLocatorModel):
    """Безопасная ссылка на frame без URL и секретов."""

    schema_version: Literal[1] = 1
    frame_id: str
    frame_path: tuple[str, ...] = ()


class DocumentRef(_StrictLocatorModel):
    """Безопасная ссылка на документ и его поколение навигации."""

    schema_version: Literal[1] = 1
    target_id: str
    frame_path: tuple[str, ...] = ()
    generation: int


class ElementRef(_StrictLocatorModel):
    """Безопасное сериализуемое описание разрешённого элемента без сырого DOM/URL."""

    schema_version: Literal[1] = 1
    ref_id: str
    session_id: str | None = None
    provider: str
    target_key: str
    frame_ref: FrameRef
    document_ref: DocumentRef
    resolved_by: str
    candidate_index: int | None = None
    locator_digest: str | None = None


class CandidateDescription(_StrictLocatorModel):
    """Безопасное описание одного кандидата при неоднозначности."""

    index: int = Field(ge=0)
    kind: CandidateKind = "element"
    attached: bool = True
    visible: bool = False
    enabled: bool = False
    editable: bool = False


class RequestedDescriptor(_StrictLocatorModel):
    """Безопасное описание запрошенной цели без сырых значений локатора."""

    target_kind: str
    strategies: tuple[StrategyKind, ...] = ()
    has_frame: bool = False
    has_scope: bool = False
    shadow: bool = False
    state: LocatorState = "visible"
    strict: bool = True


class ResolutionMetadata(_StrictLocatorModel):
    """Метаданные разрешения элемента."""

    schema_version: Literal[1] = 1
    requested: RequestedDescriptor
    resolved_by: str
    healed: bool = False
    elapsed_ms: float = 0.0
    attempts: int = 1
    candidate_count: int = 1


class ResolvedElement(_StrictLocatorModel):
    """Сериализуемый снимок разрешённого элемента без backend handle."""

    schema_version: Literal[1] = 1
    ref: ElementRef
    resolution: ResolutionMetadata


__all__ = [
    "CandidateDescription",
    "CandidateKind",
    "DocumentRef",
    "ElementRef",
    "FrameRef",
    "FrameSpec",
    "LocatorSpec",
    "LocatorState",
    "PixelSpace",
    "RequestedDescriptor",
    "ResolutionMetadata",
    "ResolvedElement",
    "StrategyKind",
    "VisionMatch",
    "VisionMatchSource",
    "VisualQuery",
]
