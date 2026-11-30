"""Проверки публичных экспортов root-фасада и всех публичных пакетов."""

from __future__ import annotations

import importlib
import pkgutil
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

import pytest

import browser_stealth
from browser_stealth import proxy, testing


def _public_api_packages() -> list[ModuleType]:
    """Автоматически собирает root и публичные пакеты с объявленным ``__all__``."""
    packages = [browser_stealth]
    prefix = f"{browser_stealth.__name__}."

    for module_info in pkgutil.walk_packages(browser_stealth.__path__, prefix=prefix):
        if not module_info.ispkg:
            continue
        relative_parts = module_info.name.removeprefix(prefix).split(".")
        if any(part.startswith("_") for part in relative_parts):
            continue
        package = importlib.import_module(module_info.name)
        if hasattr(package, "__all__"):
            packages.append(package)

    return sorted(packages, key=lambda package: package.__name__)


_PUBLIC_API_PACKAGES = _public_api_packages()


def test_root_is_in_public_package_inventory() -> None:
    """Root-фасад обязательно входит в автоматически собранный inventory."""
    package_names = [package.__name__ for package in _PUBLIC_API_PACKAGES]

    assert package_names[0] == "browser_stealth"
    assert len(package_names) == len(set(package_names))


@pytest.mark.parametrize(
    ("module_name", "required"),
    [
        pytest.param(
            "browser_stealth",
            {
                "BrowserSession",
                "BrowserSessionDisconnectedError",
                "BrowserSessionTimeoutError",
                "BrowserSessionProfileError",
                "BrowserSessionAntidetectError",
                "AntidetectPlan",
                "AntidetectApplyReport",
                "build_antidetect_plan",
                "CapabilityReport",
                "SafeCause",
                "CleanupIssue",
                "ProfileApplicationReport",
            },
            id="root",
        ),
        pytest.param(
            "browser_stealth.session",
            {
                "BrowserSession",
                "BrowserSessionError",
                "BrowserSessionClosedError",
                "BrowserSessionConfigurationError",
                "BrowserSessionDisconnectedError",
                "BrowserSessionTimeoutError",
                "BrowserSessionProfileError",
                "BrowserSessionAntidetectError",
                "UnsupportedProviderCapabilityError",
                "AntidetectPlan",
                "AntidetectApplyReport",
                "build_antidetect_plan",
                "CapabilityOperation",
                "CapabilityReport",
                "SafeCause",
                "CleanupIssue",
            },
            id="session",
        ),
        pytest.param(
            "browser_stealth.antidetect",
            {"AntidetectPlan", "AntidetectApplyReport", "build_antidetect_plan"},
            id="antidetect",
        ),
        pytest.param(
            "browser_stealth.profiles",
            {
                "BrowserProfile",
                "ProfileApplicationCategory",
                "ProfileApplicationItem",
                "ProfileApplicationReport",
            },
            id="profiles",
        ),
    ],
)
def test_required_public_exports(module_name: str, required: set[str]) -> None:
    package = importlib.import_module(module_name)

    assert required <= set(package.__all__)
    assert all(hasattr(package, name) for name in required)


def test_fresh_import_does_not_require_optional_browser_dependencies() -> None:
    script = """
import builtins
import importlib.util
import sys

BLOCKED = {"playwright", "nodriver", "selenium", "camoufox"}
original_find_spec = importlib.util.find_spec
original_import = builtins.__import__

def find_spec(name, *args, **kwargs):
    if name.split(".", 1)[0] in BLOCKED:
        return None
    return original_find_spec(name, *args, **kwargs)

def guarded_import(name, *args, **kwargs):
    level = kwargs.get("level", args[3] if len(args) > 3 else 0)
    if level == 0 and name.split(".", 1)[0] in BLOCKED:
        raise ModuleNotFoundError(name)
    return original_import(name, *args, **kwargs)

importlib.util.find_spec = find_spec
builtins.__import__ = guarded_import
import browser_stealth
import browser_stealth.session
import browser_stealth.antidetect
import browser_stealth.profiles

assert browser_stealth.BrowserSession is browser_stealth.session.BrowserSession
assert browser_stealth.build_antidetect_plan is browser_stealth.antidetect.build_antidetect_plan
assert not BLOCKED.intersection(sys.modules)
"""

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def _load_star_import(package: ModuleType, tmp_path: Path) -> ModuleType:
    """Исполняет настоящий ``from package import *`` через временный модуль."""
    module_name = f"_star_import_{package.__name__.replace('.', '_')}"
    module_path = tmp_path / f"{module_name}.py"
    module_path.write_text(
        f"from {package.__name__} import *\n"
        "PUBLIC_NAMES = {name for name in globals() if not name.startswith('__')}\n",
        encoding="utf-8",
    )
    spec = spec_from_file_location(module_name, module_path)
    assert spec is not None
    assert spec.loader is not None

    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "package",
    _PUBLIC_API_PACKAGES,
    ids=lambda package: package.__name__,
)
def test_public_all_exports(package: ModuleType, tmp_path: Path) -> None:
    """Каждый элемент ``__all__`` доступен, стабилен и импортируется через ``*``."""
    exports = package.__all__

    assert isinstance(exports, (list, tuple))
    assert all(isinstance(name, str) for name in exports)
    assert len(exports) == len(set(exports))

    directory_names = set(dir(package))
    for name in exports:
        assert hasattr(package, name), f"{package.__name__} не экспортирует {name!r}"
        assert name in directory_names, f"{package.__name__}.__dir__() не содержит {name!r}"
        assert getattr(package, name) is getattr(package, name)

    star_module = _load_star_import(package, tmp_path)
    assert set(star_module.PUBLIC_NAMES) == set(exports)
    for name in exports:
        assert getattr(star_module, name) is getattr(package, name)


@pytest.mark.parametrize("package", [proxy, testing], ids=lambda package: package.__name__)
def test_lazy_mapping_and_getattr(package: ModuleType) -> None:
    """Lazy mapping разрешается в те же объекты, что и публичный ``__getattr__``."""
    mapping = package._LAZY_MAPPING

    assert isinstance(mapping, dict)
    assert mapping
    assert set(mapping) <= set(package.__all__)

    for exported_name, target in mapping.items():
        assert isinstance(exported_name, str)
        assert isinstance(target, tuple)
        assert len(target) == 2
        module_name, attribute_name = target
        assert isinstance(module_name, str)
        assert module_name.startswith(".")
        assert isinstance(attribute_name, str)

        target_module = importlib.import_module(module_name, package.__name__)
        expected = getattr(target_module, attribute_name)
        assert package.__getattr__(exported_name) is expected
        assert getattr(package, exported_name) is expected


@pytest.mark.parametrize("package", [proxy, testing], ids=lambda package: package.__name__)
def test_lazy_dir_contains_all_public_names(package: ModuleType) -> None:
    """Пользовательский ``__dir__`` включает ``__all__`` и lazy mapping."""
    directory_names = package.__dir__()

    assert isinstance(directory_names, list)
    assert all(isinstance(name, str) for name in directory_names)
    assert directory_names == sorted(set(directory_names))
    assert set(package.__all__) <= set(directory_names)
    assert set(package._LAZY_MAPPING) <= set(directory_names)


def test_testing_getattr_imports_public_subpackages() -> None:
    """``testing.__getattr__`` также разрешает публичные подмодули вне mapping."""
    submodule_names = set(testing.__all__) - set(testing._LAZY_MAPPING)

    assert submodule_names
    for name in sorted(submodule_names):
        expected = importlib.import_module(f".{name}", testing.__name__)
        assert testing.__getattr__(name) is expected
        assert getattr(testing, name) is expected


@pytest.mark.parametrize("package", [proxy, testing], ids=lambda package: package.__name__)
def test_lazy_packages_reject_unknown_attributes(package: ModuleType) -> None:
    """Неизвестное публичное имя дает ``AttributeError``, а не другой тип ошибки."""
    missing_name = "missing_public_api_export"

    assert not hasattr(package, missing_name)
    with pytest.raises(AttributeError, match=f"has no attribute '{missing_name}'"):
        getattr(package, missing_name)
