"""Типы результата человеко-подобных действий и физического клика."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from browser_stealth.errors import JSONValue

if TYPE_CHECKING:
    from browser_stealth.locators.models import ElementRef, ResolutionMetadata

ActionType = Literal["click", "type", "hover", "drag", "scroll"]
ActionStatus = Literal[
    "clicked",
    "typed",
    "hovered",
    "dragged",
    "scrolled",
    "intercepted",
    "target_not_found",
    "outside_viewport",
]
ClickStatus = Literal[
    "clicked",
    "intercepted",
    "target_not_found",
    "outside_viewport",
]


@dataclass(frozen=True)
class ActionResult:
    """Общий безопасный результат выполнения человеко-подобного действия."""

    action: ActionType
    status: ActionStatus
    target: ElementRef | None = None
    resolution: ResolutionMetadata | None = None
    elapsed_ms: float = 0.0
    diagnostic: dict[str, JSONValue] | None = None
    candidate_count: int | None = None
    schema_version: Literal[1] = 1

    def to_dict(self) -> dict[str, JSONValue]:
        """Возвращает безопасное сериализуемое представление без сырых DOM/селекторов.

        Returns:
            Безопасный словарь результата действия.
        """
        payload: dict[str, JSONValue] = {
            "schema_version": self.schema_version,
            "action": self.action,
            "status": self.status,
            "target": self.target.model_dump(mode="json") if self.target is not None else None,
            "resolution": (
                self.resolution.model_dump(mode="json") if self.resolution is not None else None
            ),
            "elapsed_ms": self.elapsed_ms,
            "diagnostic": self.diagnostic,
        }
        if self.candidate_count is not None:
            payload["candidate_count"] = self.candidate_count
        return payload


@dataclass(frozen=True)
class ClickResult(ActionResult):
    """Результат физического клика с предварительным hit-test."""

    status: ClickStatus
    x: int
    y: int
    selector: str = field(repr=False)
    reason: str | None = None
    top_element: str | None = None
    action: ActionType = field(default="click", kw_only=True, compare=False)
    target: ElementRef | None = field(default=None, kw_only=True, compare=False)
    resolution: ResolutionMetadata | None = field(default=None, kw_only=True, compare=False)
    elapsed_ms: float = field(default=0.0, kw_only=True, compare=False)
    diagnostic: dict[str, JSONValue] | None = field(default=None, kw_only=True, compare=False)
    candidate_count: int | None = field(default=None, kw_only=True, compare=False)
    schema_version: Literal[1] = field(default=1, kw_only=True, compare=False)

    @property
    def clicked(self) -> bool:
        """Был ли выполнен физический клик."""
        return self.status == "clicked"


@dataclass(frozen=True)
class DragOffsetResult(ActionResult):
    """Результат перетаскивания на смещение без целевого элемента."""

    status: ActionStatus
    x: int
    y: int
    dx: int
    dy: int
    hold_ms: float = 0.0
    settle_ms: int = 0
    action: ActionType = field(default="drag", kw_only=True, compare=False)
    target: ElementRef | None = field(default=None, kw_only=True, compare=False)
    resolution: ResolutionMetadata | None = field(default=None, kw_only=True, compare=False)
    elapsed_ms: float = field(default=0.0, kw_only=True, compare=False)
    diagnostic: dict[str, JSONValue] | None = field(default=None, kw_only=True, compare=False)
    candidate_count: int | None = field(default=None, kw_only=True, compare=False)
    schema_version: Literal[1] = field(default=1, kw_only=True, compare=False)

    @property
    def end_x(self) -> int:
        """Координата X точки отпускания."""
        return self.x + self.dx

    @property
    def end_y(self) -> int:
        """Координата Y точки отпускания."""
        return self.y + self.dy

    @property
    def moved(self) -> bool:
        """Было ли фактическое смещение курсора."""
        return self.dx != 0 or self.dy != 0


__all__ = [
    "ActionResult",
    "ActionStatus",
    "ActionType",
    "ClickResult",
    "ClickStatus",
    "DragOffsetResult",
]
