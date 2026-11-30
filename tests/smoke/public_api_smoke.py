"""Smoke-проверка публичного API установленного distribution без pytest.

Запуск вне checkout::

    python -I tests/smoke/public_api_smoke.py base
    python -I tests/smoke/public_api_smoke.py testing
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.util
import subprocess
import sys
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from types import ModuleType

import browser_stealth
from browser_stealth.exceptions import OptionalDependencyError

_FORBIDDEN_BASE_MODULES = (
    "playwright",
    "selenium",
    "nodriver",
    "camoufox",
    "websockets",
    "browserforge",
    "redis",
    "cryptography",
    "pytest",
    "httpx",
)


def _check_exports(package: ModuleType) -> None:
    """Проверяет ``__all__``, доступность экспортов и импорт через ``*``."""
    exports = package.__all__

    assert isinstance(exports, (list, tuple))
    assert all(isinstance(name, str) for name in exports)
    assert len(exports) == len(set(exports))

    directory_names = set(dir(package))
    for name in exports:
        assert hasattr(package, name), f"{package.__name__} не экспортирует {name!r}"
        assert name in directory_names, f"{package.__name__}.__dir__() не содержит {name!r}"
        assert getattr(package, name) is getattr(package, name)

    expected_names = repr(set(exports))
    star_import_check = (
        f"from {package.__name__} import *\n"
        f"assert {{name for name in globals() if not name.startswith('__')}} == {expected_names}\n"
        "assert all(\n"
        f"    globals()[name] is getattr(__import__({package.__name__!r}, fromlist=['*']), name)\n"
        f"    for name in {expected_names}\n"
        ")\n"
    )
    subprocess.run(
        [sys.executable, "-I", "-c", star_import_check],
        check=True,
    )


def _check_installed_distribution() -> None:
    """Проверяет изолированный запуск, расположение пакета и версию."""
    assert sys.flags.isolated, "Smoke требуется запускать через python -I"
    assert browser_stealth.__file__ is not None

    package_file = Path(browser_stealth.__file__).resolve()
    environment_prefix = Path(sys.prefix).resolve()
    assert package_file.is_relative_to(environment_prefix), (
        f"browser_stealth импортирован вне {environment_prefix}: {package_file}"
    )
    assert metadata.version("browser-stealth") == browser_stealth.__version__


def _expect_optional_dependency(
    operation: Callable[[], object],
    *,
    dependency: str,
    extra: str,
) -> None:
    """Проверяет тип optional-ошибки, имя зависимости и подсказку extra."""
    try:
        operation()
    except OptionalDependencyError as exc:
        expected_hint = f"browser-stealth[{extra}]"
        assert exc.dependency == dependency
        assert exc.hint is not None, f"Отсутствует hint для {dependency}"
        assert expected_hint in exc.hint
    else:
        raise AssertionError(f"Ожидалась OptionalDependencyError для {dependency}")


def _check_base_environment() -> None:
    """В base venv нет optional-пакетов, а вызовы API дают понятные ошибки."""
    loaded_modules = [name for name in _FORBIDDEN_BASE_MODULES if name in sys.modules]
    assert not loaded_modules, f"Optional-модули уже загружены: {loaded_modules}"

    available_modules = [
        name for name in _FORBIDDEN_BASE_MODULES if importlib.util.find_spec(name) is not None
    ]
    assert not available_modules, f"Optional-модули доступны в base venv: {available_modules}"

    _expect_optional_dependency(
        lambda: asyncio.run(browser_stealth.apply_antidetect_playwright(object())),
        dependency="playwright",
        extra="playwright",
    )
    _expect_optional_dependency(
        lambda: browser_stealth.apply_antidetect_selenium(object()),
        dependency="selenium",
        extra="selenium",
    )
    _expect_optional_dependency(
        lambda: asyncio.run(browser_stealth.apply_antidetect_nodriver(object())),
        dependency="nodriver",
        extra="nodriver",
    )
    _expect_optional_dependency(
        lambda: asyncio.run(browser_stealth.launch_camoufox()),
        dependency="camoufox",
        extra="camoufox",
    )

    from browser_stealth.concurrency import RedisTaskQueue
    from browser_stealth.fingerprint.external import BrowserForgeProvider

    _expect_optional_dependency(
        RedisTaskQueue,
        dependency="redis",
        extra="redis",
    )
    _expect_optional_dependency(
        lambda: BrowserForgeProvider().generate(seed=1),
        dependency="browserforge",
        extra="fingerprint",
    )


def _check_testing_extra() -> None:
    """Полный testing API импортируется, а LocalTestServer обслуживает запрос."""
    testing = importlib.import_module("browser_stealth.testing")
    _check_exports(testing)

    html = "<!doctype html><title>smoke</title><h1>installed API</h1>"
    with testing.LocalTestServer() as server:
        url = server.serve_html("/smoke", html)
        response = server.fetch(url)

        assert response.status == 200
        assert response.text == html
        assert server.requests_log[-1].method == "GET"
        assert server.requests_log[-1].path == "/smoke"


def main() -> None:
    """Запускает smoke для выбранного набора зависимостей."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("base", "testing"))
    args = parser.parse_args()

    _check_installed_distribution()
    _check_exports(browser_stealth)

    if args.environment == "base":
        _check_base_environment()
    else:
        _check_testing_extra()


if __name__ == "__main__":
    main()
