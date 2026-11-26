"""Конфигурация pytest для browser-stealth."""

from __future__ import annotations

import os

import pytest

# Предотвращаем маршрутизацию локального тестового трафика через внешние прокси
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"

pytest_plugins = ["browser_stealth.testing.fixtures"]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--redis-url",
        action="store",
        default=None,
        help="URL реального Redis для интеграционных тестов RedisTaskQueue",
    )


def pytest_configure() -> None:
    from browser_stealth.testing.fixtures import load_env_file

    load_env_file()
