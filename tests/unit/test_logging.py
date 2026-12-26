"""Тесты фасада логирования."""

from __future__ import annotations

from browser_stealth.logging import get_logger


def test_get_logger_root_name() -> None:
    """Без имени возвращается корневой логгер библиотеки."""
    assert get_logger().name == "browser_stealth"
    assert get_logger(None).name == "browser_stealth"
    assert get_logger("").name == "browser_stealth"


def test_get_logger_prefixes_submodule_name() -> None:
    """Имя подмодуля получает префикс browser_stealth."""
    assert get_logger("proxy.parser").name == "browser_stealth.proxy.parser"


def test_get_logger_keeps_existing_prefix() -> None:
    """Уже префиксное имя не дублирует browser_stealth."""
    assert get_logger("browser_stealth.humanize").name == "browser_stealth.humanize"
