"""Проверки метаданных distribution и контракта зависимостей проекта."""

from __future__ import annotations

import re
import tomllib
from importlib import metadata
from pathlib import Path
from typing import Any

import browser_stealth

_PYPROJECT_PATH = Path(__file__).resolve().parents[2] / "pyproject.toml"
_PROJECT: dict[str, Any] = tomllib.loads(_PYPROJECT_PATH.read_text(encoding="utf-8"))


def _requirement_name(requirement: str) -> str:
    """Возвращает каноническое имя пакета из PEP 508-требования."""
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    assert match is not None, f"Некорректное требование: {requirement!r}"
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def _requirement_names(requirements: list[str]) -> set[str]:
    """Возвращает имена пакетов из списка требований."""
    return {_requirement_name(requirement) for requirement in requirements}


def test_distribution_version_matches_public_version() -> None:
    """Версия установленного distribution совпадает с ``__version__``."""
    assert metadata.version("browser-stealth") == browser_stealth.__version__


def test_all_extra_contains_every_declared_extra() -> None:
    """Мета-extra ``all`` включает все функциональные extras, включая новые."""
    optional_dependencies = _PROJECT["project"]["optional-dependencies"]
    declared_extras = set(optional_dependencies) - {"all"}
    included_extras: set[str] = set()

    for requirement in optional_dependencies["all"]:
        match = re.fullmatch(
            r"\s*browser-stealth\s*\[([^\]]+)\]\s*",
            requirement,
        )
        assert match is not None, f"Мета-extra 'all' должен ссылаться на extras: {requirement!r}"
        included_extras.update(name.strip() for name in match.group(1).split(","))

    assert declared_extras <= included_extras


def test_coverage_tools_are_development_only() -> None:
    """Coverage-инструменты не попадают в runtime-зависимости и extras."""
    project = _PROJECT["project"]
    runtime_requirements = list(project["dependencies"])
    for requirements in project["optional-dependencies"].values():
        runtime_requirements.extend(requirements)

    runtime_names = _requirement_names(runtime_requirements)
    development_names = _requirement_names(_PROJECT["dependency-groups"]["dev"])
    coverage_tools = {"pytest-cov", "coverage"}

    assert "pytest-cov" in development_names
    assert coverage_tools.isdisjoint(runtime_names)
