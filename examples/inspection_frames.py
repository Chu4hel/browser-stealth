"""Плоское дерево фреймов без обхода кросс-доменных iframe."""

from browser_stealth import inspect


async def list_frames(tab: object) -> None:
    """Печатает глубину, URL и security origin каждого фрейма."""
    tree = await inspect.frames(tab)
    for frame in tree:
        print(frame["depth"], frame["url"], frame["security_origin"])
