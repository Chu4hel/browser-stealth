"""Совместимый фасад безопасного поиска элементов."""

from .page.safe_find import (
    MATCH_ATTRIBUTE,
    async_find_by_text,
    install_safe_find,
    safe_find_element,
)

__all__ = [
    "MATCH_ATTRIBUTE",
    "async_find_by_text",
    "install_safe_find",
    "safe_find_element",
]
