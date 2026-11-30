"""Реестр провайдерных адаптеров BrowserSession."""

from __future__ import annotations

from browser_stealth.session.models import BrowserProvider
from browser_stealth.session.protocol import BrowserAdapter


def get_adapter(provider: BrowserProvider) -> BrowserAdapter:
    """Лениво загружает адаптер выбранного провайдера.

    Args:
        provider: Идентификатор браузерного провайдера.

    Returns:
        Экземпляр адаптера, реализующий протокол ``BrowserAdapter``.
    """
    if provider == "nodriver":
        from browser_stealth.session._providers.nodriver import NodriverAdapter

        return NodriverAdapter()
    if provider == "playwright":
        from browser_stealth.session._providers.playwright import PlaywrightAdapter

        return PlaywrightAdapter()
    if provider == "selenium":
        from browser_stealth.session._providers.selenium import SeleniumAdapter

        return SeleniumAdapter()
    if provider == "camoufox":
        from browser_stealth.session._providers.camoufox import CamoufoxAdapter

        return CamoufoxAdapter()
    if provider == "bidi":
        from browser_stealth.session._providers.bidi import BiDiAdapter

        return BiDiAdapter()
    raise ValueError(f"Неизвестный провайдер: {provider}")


__all__ = ["get_adapter"]
