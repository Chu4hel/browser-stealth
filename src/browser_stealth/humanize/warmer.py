"""Совместимый фасад прогрева профилей."""

from .warming.warmer import (
    DEFAULT_SEARCH_QUERIES,
    ProfileWarmer,
    SyncProfileWarmer,
    get_random_search_queries,
    get_search_engine_config,
    is_organic_url,
)

__all__ = [
    "DEFAULT_SEARCH_QUERIES",
    "ProfileWarmer",
    "SyncProfileWarmer",
    "get_random_search_queries",
    "get_search_engine_config",
    "is_organic_url",
]
