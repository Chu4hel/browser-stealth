"""Адаптер выбора LocatorBackend по BrowserSession, Playwright Page/Frame или nodriver Tab."""

from __future__ import annotations

from typing import Any

from browser_stealth.exceptions import UnsupportedCapabilityError
from browser_stealth.locators.backends.nodriver import NodriverLocatorBackend
from browser_stealth.locators.backends.playwright import PlaywrightLocatorBackend
from browser_stealth.locators.backends.protocol import LocatorBackend


def _is_playwright_target(obj: Any) -> bool:
    mod = getattr(type(obj), "__module__", "")
    return (
        isinstance(mod, str) and mod.startswith("playwright.") and hasattr(obj, "evaluate_handle")
    )


def _is_nodriver_target(obj: Any) -> bool:
    mod = getattr(type(obj), "__module__", "")
    return isinstance(mod, str) and mod.startswith("nodriver.") and hasattr(obj, "evaluate")


async def resolve_backend(context: Any) -> LocatorBackend:
    """Нормализует контекст в конкретный LocatorBackend.

    Args:
        context: Экземпляр ``BrowserSession``, Playwright ``Page``/``Frame`` или nodriver ``Tab``.

    Returns:
        Экземпляр ``LocatorBackend``, соответствующий переданному контексту.

    Raises:
        UnsupportedCapabilityError: Если провайдер или тип контекста не поддерживается.
    """
    snapshot_fn = getattr(context, "_action_target_snapshot", None)
    if callable(snapshot_fn):
        snap = await snapshot_fn()
        if snap.provider == "playwright":
            return PlaywrightLocatorBackend(
                snap.page,
                session_id=snap.session_id,
                target_key=snap.target_key,
                session_generation=snap.generation,
                registry=snap.registry,
            )
        if snap.provider == "nodriver":
            return NodriverLocatorBackend(
                snap.page,
                session_id=snap.session_id,
                target_key=snap.target_key,
                session_generation=snap.generation,
                registry=snap.registry,
            )
        raise UnsupportedCapabilityError(
            f"Провайдер {snap.provider!r} не поддерживает слой локаторов",
            operation="resolve",
        )

    if _is_playwright_target(context):
        return PlaywrightLocatorBackend(context)
    if _is_nodriver_target(context):
        return NodriverLocatorBackend(context)

    raise UnsupportedCapabilityError(
        f"Неподдерживаемый контекст для локатора: {type(context).__name__}",
        operation="resolve",
    )


__all__ = ["resolve_backend"]
