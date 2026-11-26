"""Типы результата физического клика с проверкой перекрытия."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ClickStatus = Literal[
    "clicked",
    "intercepted",
    "target_not_found",
    "outside_viewport",
]


@dataclass(frozen=True, slots=True)
class ClickResult:
    """Результат физического клика с предварительным hit-test."""

    status: ClickStatus
    x: int
    y: int
    selector: str = field(repr=False)
    reason: str | None = None
    top_element: str | None = None

    @property
    def clicked(self) -> bool:
        """Был ли выполнен физический клик."""
        return self.status == "clicked"


__all__ = ["ClickResult", "ClickStatus"]
