"""Модели ссылок и метаданных результата разрешения локаторов."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


class _StrictLocatorModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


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
    "LocatorState",
    "PixelSpace",
    "RequestedDescriptor",
    "ResolutionMetadata",
    "ResolvedElement",
    "StrategyKind",
    "_StrictLocatorModel",
]
