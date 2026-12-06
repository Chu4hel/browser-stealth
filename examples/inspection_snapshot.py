"""Семантический снимок ограниченного размера."""

from browser_stealth import inspect


async def read_snapshot(tab: object) -> dict[str, object]:
    """Читает до 200 узлов, скрывая невидимые элементы."""
    return await inspect.snapshot(
        tab,
        max_nodes=200,
        include_hidden=False,
        text_limit=120,
    )
