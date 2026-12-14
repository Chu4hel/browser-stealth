"""Чтение текущего URL вкладки или страницы независимо от бэкенда браузера."""

from __future__ import annotations

import inspect
from typing import Any

from browser_stealth.logging import get_logger

logger = get_logger(__name__)


def _as_url(value: Any) -> str:
    """Приводит значение к строке URL без пробелов по краям.

    Args:
        value: Произвольное значение из атрибута или результата evaluate.

    Returns:
        Строка URL без пробелов по краям или пустая строка.
    """
    return value.strip() if isinstance(value, str) else ""


def static_url(page_or_tab: Any) -> str:
    """Возвращает URL из уже известных полей без обращения к CDP.

    Args:
        page_or_tab: Объект Playwright Page или nodriver Tab.

    Returns:
        URL из ``target.url``, затем из ``url``, либо пустая строка.
    """
    if page_or_tab is None:
        return ""
    target = getattr(page_or_tab, "target", None)
    if target is not None:
        target_url = _as_url(getattr(target, "url", None))
        if target_url:
            return target_url
    url_attr = getattr(page_or_tab, "url", None)
    if callable(url_attr):
        try:
            result = url_attr()
        except Exception:
            return ""
        if inspect.isawaitable(result):
            close = getattr(result, "close", None)
            if callable(close):
                close()
            return ""
        return _as_url(result)
    return _as_url(url_attr)


async def current_url(page_or_tab: Any) -> str:
    """Возвращает текущий URL, не полагаясь только на TargetInfo.

    TargetInfo у nodriver обновляется асинхронно: после навигации он может
    оставаться пустым или прежним, поэтому при пустых статических полях
    адрес дочитывается через ``window.location.href``.

    Args:
        page_or_tab: Объект Playwright Page или nodriver Tab.

    Returns:
        Строка с текущим URL-адресом или пустая строка в случае неудачи.
    """
    url = static_url(page_or_tab)
    if url:
        return url
    evaluator = getattr(page_or_tab, "evaluate", None)
    if not callable(evaluator):
        return ""
    try:
        result = evaluator("window.location.href")
        if inspect.isawaitable(result):
            result = await result
    except Exception as exc:
        logger.debug(f"Не удалось прочитать location.href: {exc}")
        return ""
    return _as_url(result)


__all__ = [
    "current_url",
    "static_url",
]
