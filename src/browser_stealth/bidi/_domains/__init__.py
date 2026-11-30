"""Доменные фасады команд WebDriver BiDi."""

from __future__ import annotations

from browser_stealth.bidi._domains.browsing_context import BrowsingContextDomain
from browser_stealth.bidi._domains.script import ScriptDomain
from browser_stealth.bidi._domains.session import SessionDomain

__all__ = ["BrowsingContextDomain", "ScriptDomain", "SessionDomain"]
