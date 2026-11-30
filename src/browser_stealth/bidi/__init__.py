"""Подсистема кроссбраузерного управления и антидетекта через WebDriver BiDi."""

from __future__ import annotations

from browser_stealth.bidi.antidetect import apply_antidetect_bidi
from browser_stealth.bidi.capabilities import (
    BiDiCapabilityReport,
    BiDiOperationReport,
    get_bidi_capability_report,
)
from browser_stealth.bidi.client import BiDiClient
from browser_stealth.bidi.endpoint import BiDiEndpoint, parse_bidi_url, resolve_bidi_endpoint
from browser_stealth.bidi.exceptions import (
    BiDiCommandError,
    BiDiConnectionError,
    BiDiError,
    BiDiProtocolError,
    BiDiSessionError,
    BiDiTimeoutError,
)
from browser_stealth.bidi.session import BiDiSession, bidi_session, extract_bidi_url
from browser_stealth.bidi.transport import BiDiTransport, BiDiTransportFactory

__all__ = [
    "BiDiCapabilityReport",
    "BiDiClient",
    "BiDiCommandError",
    "BiDiConnectionError",
    "BiDiEndpoint",
    "BiDiError",
    "BiDiOperationReport",
    "BiDiProtocolError",
    "BiDiSession",
    "BiDiSessionError",
    "BiDiTimeoutError",
    "BiDiTransport",
    "BiDiTransportFactory",
    "apply_antidetect_bidi",
    "bidi_session",
    "extract_bidi_url",
    "get_bidi_capability_report",
    "parse_bidi_url",
    "resolve_bidi_endpoint",
]
