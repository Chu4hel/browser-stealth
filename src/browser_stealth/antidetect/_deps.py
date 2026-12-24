"""Проверка доступности опциональных браузерных зависимостей."""

from __future__ import annotations

import importlib.util
import sys

from browser_stealth.exceptions import OptionalDependencyError


def _ensure_playwright() -> None:
    if "playwright" in sys.modules:
        return
    try:
        if importlib.util.find_spec("playwright") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Для использования Playwright-функций требуется библиотека 'playwright'.\n"
            'Установите её: pip install "browser-stealth[playwright]"',
            dependency="playwright",
            hint='Выполните pip install "browser-stealth[playwright]"',
        )


def _ensure_selenium() -> None:
    if "selenium" in sys.modules:
        return
    try:
        if importlib.util.find_spec("selenium") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Для использования Selenium-функций требуется библиотека 'selenium'.\n"
            'Установите её: pip install "browser-stealth[selenium]"',
            dependency="selenium",
            hint='Выполните pip install "browser-stealth[selenium]"',
        )


def _ensure_nodriver() -> None:
    if "nodriver" in sys.modules:
        return
    try:
        if importlib.util.find_spec("nodriver") is None:
            raise ImportError()
    except (ImportError, ValueError):
        raise OptionalDependencyError(
            "Для использования nodriver-функций требуется библиотека 'nodriver'.\n"
            'Установите её: pip install "browser-stealth[nodriver]"',
            dependency="nodriver",
            hint='Выполните pip install "browser-stealth[nodriver]"',
        )


__all__ = [
    "_ensure_nodriver",
    "_ensure_playwright",
    "_ensure_selenium",
]
