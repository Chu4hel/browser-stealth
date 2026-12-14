"""Проверки единственного источника и запускаемости примеров документации."""

from __future__ import annotations

import ast
import builtins
import os
import re
import subprocess
import symtable
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = ROOT / "docs"
EXAMPLES_DIR = DOCS_DIR / "examples"

RUNNABLE_EXAMPLES = frozenset(
    {
        "antidetect_config.py",
        "antidetect_flag_diagnostics.py",
        "api_facade.py",
        "concurrency_claim.py",
        "concurrency_idle_reaper.py",
        "concurrency_legacy_queue.py",
        "concurrency_persistent_queue.py",
        "concurrency_rate_limiter.py",
        "concurrency_worker_pool.py",
        "crypto_roundtrip.py",
        "extraction_complete.py",
        "extraction_schema.py",
        "fingerprint_synthesize.py",
        "fingerprint_chromium_cpp.py",
        "humanize_bezier.py",
        "humanize_typing_duration.py",
        "humanize_windmouse.py",
        "profile_compatibility.py",
        "profile_hygiene.py",
        "profile_storage.py",
        "proxy_no_proxy.py",
        "proxy_parse.py",
        "proxy_pool.py",
        "proxy_redaction.py",
        "testing_assertions.py",
        "testing_mock_playwright.py",
        "testing_pytest_plugins.py",
        "testing_snapshot_recorder.py",
    }
)

ILLUSTRATIVE_EXAMPLES = frozenset(
    {
        "antidetect_bidi.py",
        "antidetect_clearance.py",
        "antidetect_flag_policy.py",
        "antidetect_nodriver.py",
        "antidetect_playwright.py",
        "antidetect_selenium.py",
        "bidi_antidetect.py",
        "bidi_borrowed_session.py",
        "bidi_capability_report.py",
        "bidi_events.py",
        "bidi_low_level_client.py",
        "bidi_owned_session.py",
        "bidi_preassociated_session.py",
        "bidi_selenium_options.py",
        "concurrency_browser_pool.py",
        "concurrency_tab_pool.py",
        "expect_change.py",
        "fingerprint_browserforge.py",
        "fingerprint_chromium_launch.py",
        "fingerprint_to_antidetect.py",
        "humanize_captcha_detect.py",
        "humanize_controlled_inputs.py",
        "humanize_drag_offset.py",
        "humanize_hit_test.py",
        "humanize_locators.py",
        "humanize_overlays.py",
        "humanize_page_ready.py",
        "humanize_touch.py",
        "humanize_turnstile.py",
        "humanize_typing.py",
        "humanize_virtual_cursor_nodriver.py",
        "humanize_virtual_cursor_playwright.py",
        "humanize_vision.py",
        "inspection_artifacts.py",
        "inspection_audit_selectors.py",
        "inspection_burst.py",
        "inspection_captcha.py",
        "inspection_failure_context.py",
        "inspection_find.py",
        "inspection_find_cascade.py",
        "inspection_frames.py",
        "inspection_nodriver.py",
        "inspection_redaction.py",
        "inspection_snapshot.py",
        "permissions.py",
        "profile_exports.py",
        "profile_launch.py",
        "profile_warmer.py",
        "proxy_resolver.py",
        "quickstart_browser_session.py",
        "quickstart_nodriver.py",
        "quickstart_playwright.py",
        "quickstart_selenium.py",
        "testing_bidi_markers.py",
        "testing_dom_recorder.py",
        "testing_html_snapshot.py",
        "testing_live_session.py",
        "testing_local_server.py",
    }
)

EXAMPLE_FILES = frozenset(path.name for path in EXAMPLES_DIR.glob("*.py"))
ALL_EXAMPLES = RUNNABLE_EXAMPLES | ILLUSTRATIVE_EXAMPLES

SNIPPET_RE = re.compile(r'^\s*--8<--\s+"([^"]+)"\s*$', re.MULTILINE)
PYTHON_FENCE_RE = re.compile(r"^```python\s*\n(.*?)^```\s*$", re.MULTILINE | re.DOTALL)

BANNED_IMPORT_ROOTS = frozenset(
    {
        "aiohttp",
        "camoufox",
        "ftplib",
        "http",
        "httpx",
        "nodriver",
        "playwright",
        "redis",
        "requests",
        "selenium",
        "socket",
        "urllib",
        "websocket",
        "websockets",
    }
)
BANNED_CALL_NAMES = frozenset(
    {
        "async_playwright",
        "bidi_session",
        "create_connection",
        "launch_nodriver",
        "launch_playwright",
        "open_connection",
        "open_socket",
        "solve_cf_turnstile",
        "urlopen",
        "webdriver",
    }
)
IMPLICIT_GLOBALS = frozenset(
    {
        "__annotations__",
        "__builtins__",
        "__cached__",
        "__doc__",
        "__file__",
        "__loader__",
        "__name__",
        "__package__",
        "__spec__",
    }
)


def test_inventories_are_disjoint_and_complete() -> None:
    assert RUNNABLE_EXAMPLES.isdisjoint(ILLUSTRATIVE_EXAMPLES)
    assert EXAMPLE_FILES == ALL_EXAMPLES


@pytest.mark.parametrize("name", sorted(ALL_EXAMPLES))
def test_every_example_parses_and_compiles(name: str) -> None:
    path = EXAMPLES_DIR / name
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    compile(tree, str(path), "exec")


def test_all_snippet_targets_exist_inside_docs() -> None:
    references: list[tuple[Path, str]] = []
    for markdown_path in sorted(DOCS_DIR.rglob("*.md")):
        for target in SNIPPET_RE.findall(markdown_path.read_text(encoding="utf-8")):
            references.append((markdown_path, target))
            resolved = (DOCS_DIR / target).resolve()
            assert resolved.is_relative_to(DOCS_DIR.resolve())
            assert resolved.is_file(), f"{markdown_path}: отсутствует {target}"
            assert resolved.parent == EXAMPLES_DIR.resolve()
    assert references


def test_every_example_is_referenced() -> None:
    referenced = {
        Path(target).name
        for markdown_path in DOCS_DIR.rglob("*.md")
        for target in SNIPPET_RE.findall(markdown_path.read_text(encoding="utf-8"))
    }
    assert referenced == ALL_EXAMPLES


def test_python_fences_do_not_duplicate_example_source() -> None:
    for markdown_path in sorted(DOCS_DIR.rglob("*.md")):
        source = markdown_path.read_text(encoding="utf-8")
        for body in PYTHON_FENCE_RE.findall(source):
            assert SNIPPET_RE.fullmatch(body), f"inline Python в {markdown_path}"


def _imported_module(name: str) -> str:
    parts = name.split(".")
    if parts[0] == "browser_stealth" and len(parts) > 1:
        return ".".join(parts[:2])
    return parts[0]


@pytest.mark.parametrize("name", sorted(RUNNABLE_EXAMPLES))
def test_runnable_examples_are_offline_and_browser_free(name: str) -> None:
    tree = ast.parse((EXAMPLES_DIR / name).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert _imported_module(alias.name) not in BANNED_IMPORT_ROOTS
                assert alias.name != "browser_stealth.bidi"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert _imported_module(node.module) not in BANNED_IMPORT_ROOTS
            assert node.module != "browser_stealth.bidi"
        elif isinstance(node, ast.Call):
            function = node.func
            call_name = ""
            if isinstance(function, ast.Name):
                call_name = function.id
            elif isinstance(function, ast.Attribute):
                call_name = function.attr
            assert call_name not in BANNED_CALL_NAMES


@pytest.mark.parametrize("name", sorted(RUNNABLE_EXAMPLES))
def test_runnable_examples_have_no_undefined_globals(name: str) -> None:
    source = (EXAMPLES_DIR / name).read_text(encoding="utf-8")
    symbols = symtable.symtable(source, str(EXAMPLES_DIR / name), "exec")
    allowed = set(vars(builtins)) | IMPLICIT_GLOBALS
    allowed.update(
        symbol.get_name()
        for symbol in symbols.get_symbols()
        if symbol.is_imported() or symbol.is_assigned() or symbol.is_namespace()
    )

    def collect(scope: symtable.SymbolTable) -> set[str]:
        undefined = {
            symbol.get_name()
            for symbol in scope.get_symbols()
            if symbol.is_referenced() and symbol.is_global() and symbol.get_name() not in allowed
        }
        for child in scope.get_children():
            undefined.update(collect(child))
        return undefined

    undefined = collect(symbols)
    assert not undefined, f"{name}: неопределённые имена {sorted(undefined)}"


@pytest.mark.parametrize("name", sorted(RUNNABLE_EXAMPLES))
def test_runnable_example_executes_in_isolated_cwd(name: str, tmp_path: Path) -> None:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES_DIR / name)],
        cwd=tmp_path,
        env=env,
        timeout=30,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
