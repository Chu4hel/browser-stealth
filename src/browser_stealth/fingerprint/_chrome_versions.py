"""Централизованные константы актуальных версий Chrome/Chromium для генераторов отпечатков."""

from __future__ import annotations

import re

DEFAULT_CHROME_MAJOR: int = 159
"""Актуальная мажорная версия Chrome Stable (обновляется scripts/update_chrome_versions.py)."""

DEFAULT_CHROME_MIN_MAJOR: int = 155
"""Нижняя граница поддерживаемого диапазона мажорных версий Chrome."""

DEFAULT_CHROME_MAX_MAJOR: int = 159
"""Верхняя граница поддерживаемого диапазона мажорных версий Chrome."""
DEFAULT_CHROME_VERSION: str = f"{DEFAULT_CHROME_MAJOR}.0.0.0"
DEFAULT_CHROME_FULL_VERSION: str = "159.0.8154.34"


def replace_chrome_version(user_agent: str, chrome_version: str = DEFAULT_CHROME_VERSION) -> str:
    """Заменяет версию Chrome в строке User-Agent на указанную.

    Args:
        user_agent: Исходная строка User-Agent.
        chrome_version: Целевая версия Chrome (например, '158.0.0.0' или '158.0.8127.107').

    Returns:
        Обновленная строка User-Agent.
    """
    return re.sub(r"Chrome/\d+(?:\.\d+)*", f"Chrome/{chrome_version}", user_agent)
