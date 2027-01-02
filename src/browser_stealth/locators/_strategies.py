"""Планирование стратегий поиска локаторов и проверка состояния элементов."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from browser_stealth.locators.models import LocatorSpec, LocatorState, StrategyKind

_STRATEGY_FIELDS: tuple[tuple[str, StrategyKind, str], ...] = (
    ("css_selector", "css", "css"),
    ("xpath", "xpath", "xpath"),
    ("test_id", "test_id", "test_id"),
    ("role", "role", "role"),
    ("text", "text", "text"),
    ("vision", "vision", "vision"),
)


@dataclass(frozen=True, slots=True)
class _StrategyStep:
    kind: StrategyKind
    spec: LocatorSpec
    strategy_id: str
    is_primary: bool


def _state_satisfied(desc: Any, expected: LocatorState) -> bool:
    """Проверяет, удовлетворяет ли состояние элемента ожидаемому уровню.

    Args:
        desc: Описание состояния элемента от backend.
        expected: Ожидаемое состояние (``attached``, ``visible``, ``enabled``, ``editable``).

    Returns:
        ``True``, если состояние элемента соответствует ``expected``.
    """
    if expected == "attached":
        return bool(desc.attached)
    if expected == "visible":
        return bool(desc.attached and desc.visible)
    if expected == "enabled":
        return bool(desc.attached and desc.visible and desc.enabled)
    return bool(desc.attached and desc.visible and desc.enabled and desc.editable)


def _is_native_playwright_locator(target: Any) -> bool:
    """Определяет, является ли объект нативным Playwright ``Locator``.

    Args:
        target: Проверяемая цель.

    Returns:
        ``True``, если объект принадлежит модулю ``playwright.*`` и имеет ``element_handles``.
    """
    mod = getattr(type(target), "__module__", "")
    return (
        isinstance(mod, str)
        and mod.startswith("playwright.")
        and hasattr(target, "element_handles")
    )


def _first_spec_strategy(spec: LocatorSpec) -> tuple[StrategyKind, str] | None:
    """Возвращает первую заданную стратегию в ``LocatorSpec`` и её суффикс.

    Args:
        spec: Спецификация локатора.

    Returns:
        Кортеж ``(StrategyKind, суффикс)`` или ``None``, если критериев поиска нет.
    """
    for attr_name, kind, suffix in _STRATEGY_FIELDS:
        if getattr(spec, attr_name) is not None:
            return kind, suffix
    return None


def _build_strategy_steps(spec: LocatorSpec) -> tuple[_StrategyStep, ...]:
    """Строит упорядоченный каскад стратегий поиска с дедупликацией.

    Args:
        spec: Спецификация локатора.

    Returns:
        Кортеж шагов: основная стратегия, semantic-фоллбеки, явные fallbacks
        и опциональный финальный поиск единственного видимого кандидата.
    """
    steps: list[_StrategyStep] = []
    seen_keys: set[tuple[object, ...]] = set()

    def _add(kind: StrategyKind, s: LocatorSpec, strategy_id: str, *, is_primary: bool) -> None:
        vision = s.vision
        vision_key = (vision.text, vision.region) if vision is not None else None
        key: tuple[object, ...] = (
            kind,
            s.css_selector,
            s.xpath,
            s.test_id,
            s.role,
            s.name,
            s.text,
            s.exact,
            vision_key,
            tuple(fb.digest() for fb in s.fallbacks),
        )
        if key in seen_keys:
            return
        seen_keys.add(key)
        steps.append(
            _StrategyStep(kind=kind, spec=s, strategy_id=strategy_id, is_primary=is_primary)
        )

    primary = _first_spec_strategy(spec)
    if primary is not None:
        _add(primary[0], spec, f"primary_{primary[1]}", is_primary=True)

    semantic_fallbacks: tuple[tuple[str, StrategyKind, str], ...] = (
        ("role", "role", "role"),
        ("text", "text", "text"),
        ("test_id", "test_id", "test_id"),
    )
    for attr_name, kind, suffix in semantic_fallbacks:
        if getattr(spec, attr_name) is not None:
            _add(kind, spec, f"fallback_{suffix}", is_primary=False)

    for idx, fb in enumerate(spec.fallbacks):
        inherited = fb.model_copy(
            update={
                "frame": spec.frame,
                "scope": spec.scope,
                "state": spec.state,
                "shadow": spec.shadow,
            }
        )
        fb_strategy = _first_spec_strategy(inherited)
        if fb_strategy is not None:
            _add(
                fb_strategy[0],
                inherited,
                f"explicit_fallback_{idx}_{fb_strategy[1]}",
                is_primary=False,
            )

    if spec.strict:
        _add("visible_candidate", spec, "fallback_visible_candidate", is_primary=False)

    return tuple(steps)


__all__ = [
    "_StrategyStep",
    "_build_strategy_steps",
    "_is_native_playwright_locator",
    "_state_satisfied",
]
