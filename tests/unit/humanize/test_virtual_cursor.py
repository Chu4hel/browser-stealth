from __future__ import annotations

import json
import shutil
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from browser_stealth.humanize import VirtualCursor
from browser_stealth.humanize._scripts_virtual_cursor import build_virtual_cursor_script


class FakePlaywrightPage:
    def __init__(self) -> None:
        self.init_scripts: list[str] = []
        self.evaluations: list[str] = []
        self.result = "installed"
        self.closed = False

    async def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    async def evaluate(self, script: str) -> str:
        self.evaluations.append(script)
        return self.result

    def is_closed(self) -> bool:
        return self.closed


class FakeNodriverTab:
    def __init__(self) -> None:
        self.commands: list[Any] = []
        self.evaluations: list[str] = []
        self.remove_error: Exception | None = None
        self.session_id = "session-1"

    async def send(self, command: Any) -> Any:
        self.commands.append(command)
        if command.kind == "add":
            return "script-identifier"
        if command.kind == "remove" and self.remove_error is not None:
            raise self.remove_error
        return None

    async def evaluate(self, script: str) -> str:
        self.evaluations.append(script)
        return "installed"


def _nodriver_modules() -> dict[str, ModuleType]:
    page = ModuleType("nodriver.cdp.page")

    def enable() -> Any:
        return SimpleNamespace(kind="enable")

    def add_script_to_evaluate_on_new_document(*, source: str) -> Any:
        return SimpleNamespace(kind="add", source=source)

    def remove_script_to_evaluate_on_new_document(*, identifier: Any) -> Any:
        return SimpleNamespace(kind="remove", identifier=identifier)

    page.enable = enable
    page.add_script_to_evaluate_on_new_document = add_script_to_evaluate_on_new_document
    page.remove_script_to_evaluate_on_new_document = remove_script_to_evaluate_on_new_document

    cdp = ModuleType("nodriver.cdp")
    cdp.page = page
    nodriver = ModuleType("nodriver")
    nodriver.cdp = cdp
    return {"nodriver": nodriver, "nodriver.cdp": cdp, "nodriver.cdp.page": page}


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"x": True}, TypeError),
        ({"x": "10"}, TypeError),
        ({"x": float("nan")}, ValueError),
        ({"y": float("inf")}, ValueError),
        ({"visible": 1}, TypeError),
        ({"trail_length": True}, TypeError),
        ({"trail_length": 1}, ValueError),
        ({"trail_length": 101}, ValueError),
        ({"timeout": 0}, ValueError),
    ],
)
def test_virtual_cursor_validates_parameters(
    kwargs: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        VirtualCursor(FakePlaywrightPage(), **kwargs)


def test_virtual_cursor_rejects_unsupported_target() -> None:
    with pytest.raises(TypeError, match="Playwright Page и nodriver Tab"):
        VirtualCursor(object())


@pytest.mark.asyncio
async def test_playwright_lifecycle_is_idempotent() -> None:
    page = FakePlaywrightPage()
    cursor = VirtualCursor(page, x=10, y=20, trail_length=3)

    assert await cursor.install() is cursor
    await cursor.install()
    assert len(page.init_scripts) == 1
    assert len(page.evaluations) == 2

    await cursor.move_to(30, 40)
    await cursor.hide()
    await cursor.show()
    assert '"action":"move"' in page.evaluations[-3]
    assert '"action":"hide"' in page.evaluations[-2]
    assert '"action":"show"' in page.evaluations[-1]

    await cursor.remove()
    await cursor.remove()
    assert len(page.init_scripts) == 2
    assert '"action":"remove"' in page.init_scripts[-1]
    assert '"action":"remove"' in page.evaluations[-1]
    with pytest.raises(RuntimeError, match="уже удалён"):
        await cursor.show()

    scripts = page.init_scripts + page.evaluations
    assert all("dispatchMouseEvent" not in script for script in scripts)
    assert all("mousemove" not in script for script in scripts)


@pytest.mark.asyncio
async def test_context_manager_removes_cursor_after_exception() -> None:
    page = FakePlaywrightPage()

    with pytest.raises(RuntimeError, match="сбой"):
        async with VirtualCursor(page):
            raise RuntimeError("сбой")

    assert '"action":"remove"' in page.evaluations[-1]


@pytest.mark.asyncio
async def test_conflicting_handle_rolls_back_preload() -> None:
    page = FakePlaywrightPage()
    page.result = "conflict"

    with pytest.raises(RuntimeError, match="другой VirtualCursor"):
        await VirtualCursor(page).install()

    assert len(page.init_scripts) == 2
    assert '"action":"remove"' in page.init_scripts[-1]


@pytest.mark.asyncio
async def test_closed_page_is_reported_and_cleanup_is_safe() -> None:
    page = FakePlaywrightPage()
    cursor = VirtualCursor(page)
    await cursor.install()
    page.closed = True

    with pytest.raises(RuntimeError, match="закрыта"):
        await cursor.move_to(10, 10)
    await cursor.remove()


@pytest.mark.asyncio
async def test_nodriver_preload_identifier_is_removed() -> None:
    tab = FakeNodriverTab()
    with patch.dict(sys.modules, _nodriver_modules()):
        cursor = VirtualCursor(tab)
        await cursor.install()
        await cursor.install()

        assert [command.kind for command in tab.commands] == ["enable", "add"]
        assert len(tab.evaluations) == 2

        await cursor.remove()
        assert [command.kind for command in tab.commands] == ["enable", "add", "remove"]
        assert tab.commands[-1].identifier == "script-identifier"
        assert '"action":"remove"' in tab.evaluations[-1]


@pytest.mark.asyncio
async def test_nodriver_lost_identifier_registers_token_bound_tombstone() -> None:
    tab = FakeNodriverTab()
    tab.remove_error = RuntimeError("Script not found")
    with patch.dict(sys.modules, _nodriver_modules()):
        cursor = VirtualCursor(tab)
        await cursor.install()
        await cursor.remove()

    assert [command.kind for command in tab.commands] == [
        "enable",
        "add",
        "remove",
        "enable",
        "add",
    ]
    assert '"action":"remove"' in tab.commands[-1].source
    assert cursor._token in tab.commands[-1].source
    assert '"action":"remove"' in tab.evaluations[-1]


@pytest.mark.asyncio
async def test_nodriver_session_change_does_not_remove_reused_identifier() -> None:
    tab = FakeNodriverTab()
    with patch.dict(sys.modules, _nodriver_modules()):
        cursor = VirtualCursor(tab)
        await cursor.install()
        tab.session_id = "session-2"
        await cursor.remove()

    assert [command.kind for command in tab.commands] == ["enable", "add", "enable", "add"]
    assert '"action":"remove"' in tab.commands[-1].source
    assert cursor._token in tab.commands[-1].source


def _runtime_script(token: str, action: str, x: float, y: float, visible: bool = True) -> str:
    return build_virtual_cursor_script(
        token=token,
        action=action,
        x=x,
        y=y,
        visible=visible,
        trail_length=3,
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js не установлен")
def test_virtual_cursor_js_runtime() -> None:
    scripts = {
        "install": _runtime_script("cursor-a", "install", 10, 20),
        "move1": _runtime_script("cursor-a", "move", 30, 40),
        "move2": _runtime_script("cursor-a", "move", 50, 60),
        "move3": _runtime_script("cursor-a", "move", 70, 80),
        "hide": _runtime_script("cursor-a", "hide", 70, 80, visible=False),
        "hiddenMove": _runtime_script("cursor-a", "move", 90, 100, visible=False),
        "show": _runtime_script("cursor-a", "show", 90, 100),
        "remove": _runtime_script("cursor-a", "remove", 90, 100),
        "installB": _runtime_script("cursor-b", "install", 5, 6),
        "removeB": _runtime_script("cursor-b", "remove", 5, 6),
        "conflict": _runtime_script("cursor-b", "install", 0, 0),
        "frame": _runtime_script("cursor-frame", "install", 0, 0),
    }
    script = r"""
    const assert = require('assert');
    const scripts = __SCRIPTS__;
    const run = (name) => eval(scripts[name]);
    const selector = '[data-bs-overlay="virtual-cursor"]';

    class Element {
      constructor(tag, attrs = {}) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.children = [];
        this.parentNode = null;
        this.style = {
          cssText: '',
          setProperty(name, value, priority) {
            this[name] = value;
            this[name + 'Priority'] = priority;
          }
        };
      }
      setAttribute(name, value) { this.attrs[name] = String(value); }
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      }
      appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
      removeChild(child) {
        const index = this.children.indexOf(child);
        if (index >= 0) this.children.splice(index, 1);
        child.parentNode = null;
        return child;
      }
      matches(selector) {
        if (selector === 'polyline') return this.tagName.toLowerCase() === selector;
        const match = selector.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/);
        if (!match) return false;
        const value = this.getAttribute(match[1]);
        return match[2] === undefined ? value !== null : value === match[2];
      }
      querySelector(selector) {
        for (const child of this.children) {
          if (child.matches(selector)) return child;
          const nested = child.querySelector(selector);
          if (nested) return nested;
        }
        return null;
      }
      querySelectorAll(selector) {
        const found = [];
        for (const child of this.children) {
          if (child.matches(selector)) found.push(child);
          found.push(...child.querySelectorAll(selector));
        }
        return found;
      }
    }

    class Document {
      constructor() {
        this.documentElement = new Element('html');
        this.documentElement.appendChild(new Element('body'));
      }
      createElementNS(ns, tag) { return new Element(tag); }
      querySelector(selector) {
        if (this.documentElement.matches(selector)) return this.documentElement;
        return this.documentElement.querySelector(selector);
      }
      querySelectorAll(selector) {
        const found = this.documentElement.matches(selector) ? [this.documentElement] : [];
        found.push(...this.documentElement.querySelectorAll(selector));
        return found;
      }
    }

    global.document = new Document();
    global.window = {};
    window.top = window;

    assert.strictEqual(run('install'), 'installed');
    let roots = document.querySelectorAll(selector);
    assert.strictEqual(roots.length, 1);
    const root = roots[0];
    assert.strictEqual(root.getAttribute('aria-hidden'), 'true');
    assert.strictEqual(root.style['pointer-events'], 'none');
    assert.strictEqual(root.style['pointer-eventsPriority'], 'important');
    assert(root.style.cssText.includes('position:fixed'));
    assert(root.style.cssText.includes('z-index:2147483647'));
    assert.strictEqual(root.style.transform, 'translate3d(10px,20px,0)');

    assert.strictEqual(run('install'), 'installed');
    assert.strictEqual(document.querySelectorAll(selector).length, 1);
    assert.strictEqual(document.querySelector(selector), root);

    run('move1');
    run('move2');
    run('move3');
    assert.strictEqual(root.style.transform, 'translate3d(70px,80px,0)');
    assert.strictEqual(root.querySelector('polyline').getAttribute('points'), '30,40 50,60 70,80');

    run('hide');
    assert.strictEqual(root.style.visibility, 'hidden');
    run('hiddenMove');
    assert.strictEqual(root.querySelector('polyline').getAttribute('points'), '90,100');
    run('show');
    assert.strictEqual(root.style.visibility, 'visible');
    assert.strictEqual(root.querySelector('polyline').getAttribute('points'), '90,100');

    assert.strictEqual(run('conflict'), 'conflict');
    assert.strictEqual(document.querySelector(selector), root);

    document.documentElement.removeChild(root);
    assert.strictEqual(run('move1'), 'moved');
    assert.strictEqual(document.querySelectorAll(selector).length, 1);

    assert.strictEqual(run('remove'), 'removed');
    assert.strictEqual(run('remove'), 'removed');
    assert.strictEqual(document.querySelectorAll(selector).length, 0);

    assert.strictEqual(run('installB'), 'installed');
    assert.strictEqual(document.querySelectorAll(selector).length, 1);
    assert.strictEqual(document.querySelector(selector).getAttribute('data-bs-token'), 'cursor-b');
    assert.strictEqual(run('removeB'), 'removed');
    assert.strictEqual(document.querySelectorAll(selector).length, 0);

    window.top = {};
    assert.strictEqual(run('frame'), 'frame');
    assert.strictEqual(document.querySelectorAll(selector).length, 0);
    console.log('VIRTUAL_CURSOR_JS_PASSED');
    """.replace("__SCRIPTS__", json.dumps(scripts, ensure_ascii=False))

    result = subprocess.run(
        ["node"],
        input=script,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert "VIRTUAL_CURSOR_JS_PASSED" in result.stdout
    assert "innerHTML" not in scripts["install"]
    assert "dispatchMouseEvent" not in scripts["install"]


def test_virtual_cursor_is_exported_from_root() -> None:
    import browser_stealth

    assert browser_stealth.VirtualCursor is VirtualCursor
    assert "VirtualCursor" in browser_stealth.__all__
