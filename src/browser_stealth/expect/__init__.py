"""Наблюдение за результатом действия: пакет ``expect``.

Отвечает на вопрос «нажатие сработало?» без заранее известного состояния:
снимает отпечаток страницы, выполняет действие, быстро следит за DOM
(``MutationObserver`` плюс покадровая выборка) и возвращает
``{changed, what, transient, duration_ms}``.

Пример:
    >>> from browser_stealth.expect import change
    >>> result = await change(page, page.click("#verify"))
    >>> if result.changed and result.transient:
    ...     print("отклик откатился за", result.duration_ms, "мс")
"""

from __future__ import annotations

from browser_stealth.expect.change import ChangeEvent, ChangeResult, change

__all__ = ["ChangeEvent", "ChangeResult", "change"]
