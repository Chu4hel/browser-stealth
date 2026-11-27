"""Безопасные взаимодействия с элементами и содержимым страницы."""

from .ready import PageReadyResult, wait_for_page_ready

__all__ = [
    "PageReadyResult",
    "wait_for_page_ready",
]
