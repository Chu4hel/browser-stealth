"""Тесты примитива ``expect.change``: наблюдение за результатом действия."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from browser_stealth.exceptions import ChangeObservationError
from browser_stealth.expect import ChangeEvent, ChangeResult, change
from browser_stealth.expect._scripts_change import (
    _JS_CHANGE_PROBE,
    _JS_CHANGE_SNAPSHOT,
    _JS_CHANGE_STATE,
    _JS_CHANGE_STOP,
    _JS_CHANGE_WATCH,
)


def _fingerprint(
    *,
    text: str = "Введите код",
    url: str = "https://example.com/verify",
    nodes: int = 7,
    classes: tuple[str, ...] = (),
    controls: dict[str, Any] | None = None,
    scroll: tuple[float, float] = (0.0, 0.0),
) -> dict[str, Any]:
    return {
        "url": url,
        "title": "Проверка",
        "readyState": "complete",
        "text": text,
        "nodes": nodes,
        "bodyClasses": list(classes),
        "scroll": list(scroll),
        "controls": controls or {},
    }


class ScriptedTab:
    """Поддельная вкладка с виртуальными часами и журналом событий.

    Каждый опрос журнала сдвигает часы на ``step_ms``; события, запланированные
    действием, попадают в журнал, когда виртуальное время до них доходит.
    """

    def __init__(
        self,
        initial: dict[str, Any],
        final: dict[str, Any] | None = None,
        *,
        step_ms: float = 50.0,
    ) -> None:
        self.initial = initial
        self.final = initial if final is None else final
        self.step_ms = step_ms
        self.clock = 0.0
        self.scheduled: list[tuple[float, dict[str, Any]]] = []
        self.events: list[dict[str, Any]] = []
        self.fired = 0
        self.stopped = False
        self.navigate_at: float | None = None
        self.fail_install = False
        self.state_failures = 0
        self.snapshot_failures = 0
        self.install_payload: dict[str, Any] | None = None
        self.probe = {
            "ok": True,
            "url": "https://example.com/next",
            "title": "Готово",
            "readyState": "complete",
        }

    def schedule(self, at_ms: float, payload: dict[str, Any]) -> None:
        self.scheduled.append((float(at_ms), payload))
        self.scheduled.sort(key=lambda item: item[0])

    async def evaluate(self, script: str) -> Any:
        if "function(options)" in script:
            if self.fail_install:
                return {"ok": False, "reason": "no-document"}
            start = script.rindex(")(") + 2
            self.install_payload = json.loads(script[start:-1])
            return {"ok": True, "initial": self.initial, "selectors": [], "t0": 0.0}
        if "typeof watch.state" in script:
            if self.state_failures > 0:
                self.state_failures -= 1
                raise RuntimeError("CDP target closed")
            self.clock += self.step_ms
            if self.navigate_at is not None and self.clock >= self.navigate_at:
                return None
            while self.fired < len(self.scheduled) and self.scheduled[self.fired][0] <= self.clock:
                self.events.append(self.scheduled[self.fired][1])
                self.fired += 1
            last_at = self.events[-1]["at"] if self.events else 0.0
            return {
                "ok": True,
                "events": list(self.events),
                "frames": 12,
                "dropped": 0,
                "lastEventAt": last_at,
                "now": self.clock,
                "observer": True,
            }
        if "typeof watch.snapshot" in script:
            if self.snapshot_failures > 0:
                self.snapshot_failures -= 1
                raise RuntimeError("CDP target closed")
            return {"ok": True, "fingerprint": self.final}
        if "String(location.href)" in script:
            return dict(self.probe)
        if "typeof watch.stop" in script:
            self.stopped = True
            return True
        raise AssertionError(f"неизвестный скрипт: {script[:60]}")


@pytest.mark.asyncio
async def test_transient_class_is_captured_with_duration() -> None:
    """Класс ошибки живёт 280 мс и исчезает — поллинг его пропустил бы."""
    tab = ScriptedTab(_fingerprint())

    def click(page: ScriptedTab) -> None:
        page.schedule(
            50,
            {
                "kind": "attr",
                "at": 50.0,
                "target": "button#verify",
                "name": "class",
                "from": "btn",
                "to": "btn verify-button-wrong",
            },
        )
        page.schedule(
            330,
            {
                "kind": "attr",
                "at": 330.0,
                "target": "button#verify",
                "name": "class",
                "from": "btn verify-button-wrong",
                "to": "btn",
            },
        )

    result = await change(tab, click, timeout=1.0, settle=0.4, poll_interval=0.001)

    assert isinstance(result, ChangeResult)
    assert bool(result) is True
    assert result.changed is True
    assert result.transient is True
    assert result.final_changed is False
    assert result.settled is True
    assert result.timed_out is False
    assert result.what == ("class:verify-button-wrong",)
    assert result.duration_ms == pytest.approx(280.0)
    assert result.events[0].kind == "attr"
    assert result.events[0].target == "button#verify"
    assert tab.stopped is True


@pytest.mark.asyncio
async def test_persistent_change_is_not_transient() -> None:
    tab = ScriptedTab(_fingerprint(), _fingerprint(text="Неверный код"))

    def click(page: ScriptedTab) -> None:
        page.schedule(
            40,
            {
                "kind": "text",
                "at": 40.0,
                "target": "div#error",
                "name": "#text",
                "from": "",
                "to": "Неверный код",
            },
        )

    result = await change(tab, click, timeout=1.0, settle=0.2, poll_interval=0.001)

    assert result.changed is True
    assert result.transient is False
    assert result.final_changed is True
    assert result.what == ("text",)


@pytest.mark.asyncio
async def test_tracked_selector_state_reports_visibility_and_text() -> None:
    before = _fingerprint(
        controls={
            "#error": {
                "classes": [],
                "text": "",
                "visible": False,
                "disabled": False,
                "value": "",
            }
        }
    )
    after = _fingerprint(
        controls={
            "#error": {
                "classes": ["error"],
                "text": "Неверный код",
                "visible": True,
                "disabled": False,
                "value": "",
            }
        }
    )
    tab = ScriptedTab(before, after)

    def click(page: ScriptedTab) -> None:
        page.schedule(60, {"kind": "frame", "at": 60.0, "name": "controls"})

    result = await change(
        tab,
        click,
        selectors="#error",
        timeout=1.0,
        settle=0.2,
        poll_interval=0.001,
    )

    assert tab.install_payload is not None
    assert tab.install_payload["selectors"] == ["#error"]
    assert result.changed is True
    assert result.transient is False
    assert "controls" in result.what
    assert "visible:#error" in result.what
    assert "text:#error" in result.what
    assert "class:error" in result.what


@pytest.mark.asyncio
async def test_navigation_is_reported_when_observer_disappears() -> None:
    tab = ScriptedTab(_fingerprint())
    tab.navigate_at = 100

    result = await change(tab, lambda: None, timeout=1.0, poll_interval=0.001)

    assert result.changed is True
    assert result.transient is False
    assert result.what[0] == "navigation"
    assert "url" in result.what
    assert result.events == ()
    assert tab.stopped is True


@pytest.mark.asyncio
async def test_timeout_without_any_change() -> None:
    tab = ScriptedTab(_fingerprint())

    result = await change(tab, lambda page: None, timeout=0.05, poll_interval=0.001)

    assert result.changed is False
    assert bool(result) is False
    assert result.timed_out is True
    assert result.settled is False
    assert result.what == ()
    assert result.events == ()


@pytest.mark.asyncio
async def test_evaluate_failure_is_not_treated_as_navigation() -> None:
    """Сбой опроса журнала — не навигация: опрос продолжается, изменений нет."""
    tab = ScriptedTab(_fingerprint())
    tab.state_failures = 2

    result = await change(tab, lambda page: None, timeout=0.05, poll_interval=0.001)

    assert result.changed is False
    assert result.what == ()
    assert result.timed_out is True
    assert result.settled is False
    assert tab.stopped is True


@pytest.mark.asyncio
async def test_snapshot_failure_keeps_permanent_change() -> None:
    """Сбой финального снимка повторяется и не превращает изменение в transient."""
    tab = ScriptedTab(_fingerprint(), _fingerprint(text="Код принят"))
    tab.snapshot_failures = 1

    def type_code(page: ScriptedTab) -> None:
        page.schedule(
            20,
            {
                "kind": "characterData",
                "at": 20.0,
                "target": "div#notice",
                "from": "Введите код",
                "to": "Код принят",
            },
        )

    result = await change(tab, type_code, timeout=0.2, settle=0.05, poll_interval=0.001)

    assert result.changed is True
    assert result.transient is False
    assert result.final_changed is True
    assert "text" in result.what


@pytest.mark.asyncio
async def test_action_error_is_reported_without_losing_observation() -> None:
    tab = ScriptedTab(_fingerprint())

    def boom(page: ScriptedTab) -> None:
        page.schedule(
            30,
            {
                "kind": "childList",
                "at": 30.0,
                "target": "div#form",
                "from": "",
                "to": "",
                "added": 1,
                "removed": 0,
            },
        )
        raise RuntimeError("элемент перекрыт")

    result = await change(tab, boom, timeout=0.2, settle=0.1, poll_interval=0.001)

    assert result.action_error == "RuntimeError: элемент перекрыт"
    assert result.changed is True
    assert result.what == ("dom",)
    assert tab.stopped is True


@pytest.mark.asyncio
async def test_action_error_is_redacted() -> None:
    """Сырые секреты из исключения действия не попадают в action_error."""

    def boom() -> None:
        raise RuntimeError("токен token=super-secret-value отклонён")

    tab = ScriptedTab(_fingerprint())
    result = await change(tab, boom, timeout=0.05, poll_interval=0.001)

    assert result.action_error is not None
    assert "super-secret-value" not in result.action_error
    assert "token=[REDACTED]" in result.action_error


class _RemoteObjectTab(ScriptedTab):
    """Вкладка, отвечающая в формате nodriver: список пар [key, RemoteObject]."""

    @staticmethod
    def _remote(value: Any) -> dict[str, Any]:
        if isinstance(value, bool):
            return {"type": "boolean", "value": value}
        if isinstance(value, (int, float)):
            return {"type": "number", "value": value}
        if value is None:
            return {"type": "object", "subtype": "null", "value": None}
        if isinstance(value, str):
            return {"type": "string", "value": value}
        if isinstance(value, dict):
            return {
                "type": "object",
                "value": [
                    [str(key), _RemoteObjectTab._remote(item)] for key, item in value.items()
                ],
            }
        if isinstance(value, list):
            return {
                "type": "array",
                "value": [_RemoteObjectTab._remote(item) for item in value],
            }
        return {"type": "string", "value": str(value)}

    async def evaluate(self, script: str) -> Any:
        raw = await super().evaluate(script)
        if isinstance(raw, dict):
            return [[str(key), self._remote(item)] for key, item in raw.items()]
        return raw


@pytest.mark.asyncio
async def test_nodriver_pair_response_is_unwrapped() -> None:
    """Ответ evaluate в формате nodriver [key, RemoteObject] разворачивается."""
    tab = _RemoteObjectTab(_fingerprint(), _fingerprint(text="Код принят"))

    def type_code(page: ScriptedTab) -> None:
        page.schedule(
            20,
            {
                "kind": "text",
                "at": 20.0,
                "target": "div#notice",
                "name": "#text",
                "from": "",
                "to": "Код принят",
            },
        )

    result = await change(tab, type_code, timeout=0.2, settle=0.05, poll_interval=0.001)

    assert result.changed is True
    assert result.final_changed is True
    assert result.final_snapshot_available is True
    assert result.what == ("text",)
    assert tab.stopped is True


@pytest.mark.asyncio
async def test_unavailable_final_snapshot_is_not_confirmed_rollback() -> None:
    """Недоступный финальный снимок не считается подтверждённым откатом."""
    tab = ScriptedTab(_fingerprint())
    tab.snapshot_failures = 100

    def click(page: ScriptedTab) -> None:
        page.schedule(
            20,
            {
                "kind": "class" if False else "attr",
                "at": 20.0,
                "target": "button#verify",
                "name": "class",
                "from": "btn",
                "to": "btn error",
            },
        )

    result = await change(tab, click, timeout=0.2, settle=0.05, poll_interval=0.001)

    assert result.changed is True
    assert result.final_snapshot_available is False
    assert result.final_changed is False
    assert result.transient is False


@pytest.mark.asyncio
async def test_repeated_evaluate_failures_raise_observation_error() -> None:
    """Серия подряд сбоев чтения журнала поднимает ChangeObservationError."""
    tab = ScriptedTab(_fingerprint())
    tab.state_failures = 100

    with pytest.raises(ChangeObservationError, match="недоступна"):
        await change(tab, None, timeout=1.0, poll_interval=0.001)

    assert tab.stopped is True


@pytest.mark.asyncio
async def test_raise_on_action_error_propagates_and_stops_watcher() -> None:
    tab = ScriptedTab(_fingerprint())

    def boom() -> None:
        raise RuntimeError("нет элемента")

    with pytest.raises(RuntimeError, match="нет элемента"):
        await change(tab, boom, raise_on_action_error=True, timeout=0.1)

    assert tab.stopped is True


@pytest.mark.asyncio
async def test_awaitable_action_is_awaited() -> None:
    tab = ScriptedTab(_fingerprint(), _fingerprint(text="Готово"))

    async def click() -> None:
        tab.schedule(
            20,
            {
                "kind": "text",
                "at": 20.0,
                "target": "div#status",
                "name": "#text",
                "from": "",
                "to": "Готово",
            },
        )

    result = await change(tab, click(), timeout=1.0, settle=0.1, poll_interval=0.001)

    assert result.changed is True
    assert result.what == ("text",)


@pytest.mark.asyncio
async def test_install_failure_raises_observation_error() -> None:
    tab = ScriptedTab(_fingerprint())
    tab.fail_install = True

    with pytest.raises(ChangeObservationError, match="наблюдатель"):
        await change(tab, None)

    assert tab.stopped is False


@pytest.mark.asyncio
async def test_tab_without_evaluate_raises_observation_error() -> None:
    with pytest.raises(ChangeObservationError, match="evaluate"):
        await change(object(), None)


@pytest.mark.asyncio
async def test_invalid_parameters_are_rejected() -> None:
    tab = ScriptedTab(_fingerprint())

    with pytest.raises(ValueError, match="timeout"):
        await change(tab, None, timeout=0)
    with pytest.raises(ValueError, match="settle"):
        await change(tab, None, settle=-1)
    with pytest.raises(ValueError, match="poll_interval"):
        await change(tab, None, poll_interval=0)


@pytest.mark.asyncio
async def test_events_are_typed_models() -> None:
    tab = ScriptedTab(_fingerprint())

    def click(page: ScriptedTab) -> None:
        page.schedule(
            10,
            {
                "kind": "attr",
                "at": 10.0,
                "target": "input#code",
                "name": "value",
                "from": "",
                "to": "1234",
            },
        )

    result = await change(tab, click, timeout=0.5, settle=0.1, poll_interval=0.001)

    assert isinstance(result.events[0], ChangeEvent)
    assert result.events[0].to_value == "1234"
    assert result.what == ("attr:value",)
    assert result.frames == 12
    assert result.dropped_events == 0


# --- JS-инструмент под node -------------------------------------------------

_NODE_SCRIPT = r"""
const vm = require('vm');
const assert = require('assert');

let now = 0;
const frameQueue = [];
let observerCb = null;

class FakeObserver {
  constructor(cb) { observerCb = cb; }
  observe() {}
  disconnect() { this.disconnected = true; }
}

global.MutationObserver = FakeObserver;
global.performance = { now: () => now };
global.requestAnimationFrame = (fn) => { frameQueue.push(fn); return frameQueue.length; };
global.cancelAnimationFrame = () => {};

function tick(count) {
  for (let i = 0; i < count; i++) {
    const fn = frameQueue.shift();
    now += 16;
    if (fn) fn();
  }
}

const verify = {
  nodeType: 1, tagName: 'BUTTON', id: 'verify', className: 'btn',
  parentElement: null, internalText: 'Проверить', disabled: false, value: '',
  get innerText() { return this.internalText; },
  set innerText(value) { this.internalText = value; },
  getAttribute(name) {
    if (name === 'class') return this.className;
    if (name === 'aria-busy') return this.busy === undefined ? null : this.busy;
    return null;
  },
  getBoundingClientRect() { return { width: 10, height: 10 }; }
};

const body = {
  nodeType: 1, tagName: 'BODY', id: '', className: '', parentElement: null,
  innerText: 'Введите код', textContent: 'Введите код',
  getAttribute() { return null; },
  getElementsByTagName() { return { length: 7 }; },
  getBoundingClientRect() { return { width: 100, height: 100 }; }
};

const doc = {
  body, title: 'Проверка', readyState: 'complete',
  location: { href: 'https://example.com/verify' },
  querySelector(sel) { return sel === '#verify' ? verify : null; }
};

global.document = doc;
global.location = doc.location;
global.window = global;
global.scrollX = 0;
global.scrollY = 0;

const source = {
  watch: __JS_WATCH__,
  state: __JS_STATE__,
  snapshot: __JS_SNAPSHOT__,
  stop: __JS_STOP__,
  probe: __JS_PROBE__
};

const install = vm.runInThisContext('(' + source.watch + ')')({
  selectors: ['#verify'], textLimit: 100, maxEvents: 50
});
assert.strictEqual(install.ok, true);
assert.strictEqual(install.initial.url, 'https://example.com/verify');
assert.strictEqual(install.initial.nodes, 7);
assert.strictEqual(install.initial.text, 'Введите код');
assert.deepStrictEqual(install.initial.controls['#verify'].classes, ['btn']);
assert.strictEqual(install.initial.controls['#verify'].visible, true);

// Отклик: класс ошибки появился на 120 мс и исчез на 400 мс.
now = 120;
verify.className = 'btn verify-button-wrong';
observerCb([{ type: 'attributes', target: verify, attributeName: 'class', oldValue: 'btn' }]);
tick(2);

now = 400;
verify.className = 'btn';
observerCb([{
  type: 'attributes', target: verify, attributeName: 'class',
  oldValue: 'btn verify-button-wrong'
}]);

const state = vm.runInThisContext('(' + source.state + ')')();
assert.strictEqual(state.ok, true);
assert.ok(state.frames >= 2, 'кадры должны сниматься');
const attrs = state.events.filter((event) => event.kind === 'attr');
assert.strictEqual(attrs.length, 2);
assert.strictEqual(attrs[0].from, 'btn');
assert.strictEqual(attrs[0].to, 'btn verify-button-wrong');
assert.strictEqual(attrs[1].from, 'btn verify-button-wrong');
assert.strictEqual(attrs[1].to, 'btn');
assert.strictEqual(attrs[0].target, 'button#verify');
assert.strictEqual(state.lastEventAt, 400);

const snapshot = vm.runInThisContext('(' + source.snapshot + ')')();
assert.deepStrictEqual(snapshot.fingerprint.controls['#verify'].classes, ['btn']);

// Две мутации в одной пачке: промежуточное значение берётся из oldValue.
verify.className = 'btn x';
verify.className = 'btn';
observerCb([
  { type: 'attributes', target: verify, attributeName: 'class', oldValue: 'btn' },
  { type: 'attributes', target: verify, attributeName: 'class', oldValue: 'btn x' }
]);
const chained = vm.runInThisContext('(' + source.state + ')')().events.filter(
  (event) => event.kind === 'attr'
);
assert.strictEqual(chained[2].to, 'btn x');
assert.strictEqual(chained[3].from, 'btn x');
assert.strictEqual(chained[3].to, 'btn');

// Структурное изменение и покадровое событие по прокрутке.
observerCb([{
  type: 'childList', target: body,
  addedNodes: [{ nodeType: 1, tagName: 'DIV', id: 'error', className: 'error' }],
  removedNodes: []
}]);
global.scrollY = 120;
tick(1);
const after = vm.runInThisContext('(' + source.state + ')')();
const child = after.events.find((event) => event.kind === 'childList');
assert.strictEqual(child.added, 1);
assert.strictEqual(child.removed, 0);
const frame = after.events
  .filter((event) => event.kind === 'frame')
  .find((event) => event.name.split(',').includes('scroll'));
assert.ok(frame, 'прокрутка должна попасть в кадр');

// После снятия наблюдателя журнал недоступен, но проба документа работает.
const stopped = vm.runInThisContext('(' + source.stop + ')')();
assert.strictEqual(stopped, true);
assert.strictEqual(vm.runInThisContext('(' + source.state + ')')() === null, true);
const probe = vm.runInThisContext('(' + source.probe + ')')();
assert.strictEqual(probe.ok, true);
assert.strictEqual(probe.url, 'https://example.com/verify');
"""


def _node_script() -> str:
    return (
        _NODE_SCRIPT.replace("__JS_WATCH__", _JS_CHANGE_WATCH)
        .replace("__JS_STATE__", _JS_CHANGE_STATE)
        .replace("__JS_SNAPSHOT__", _JS_CHANGE_SNAPSHOT)
        .replace("__JS_STOP__", _JS_CHANGE_STOP)
        .replace("__JS_PROBE__", _JS_CHANGE_PROBE)
    )


def test_js_watcher_captures_transient_class_under_node() -> None:
    completed = subprocess.run(
        ["node", "-e", _node_script()],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


_PARALLEL_WATCH_SCRIPT = r"""
const vm = require('vm');
const assert = require('assert');

class FakeObserver {
  constructor(cb) { this.cb = cb; }
  observe() {}
  disconnect() { this.disconnected = true; }
}
global.MutationObserver = FakeObserver;
global.performance = { now: () => 1 };
global.requestAnimationFrame = () => 1;
global.cancelAnimationFrame = () => {};
const body = {
  nodeType: 1, tagName: 'BODY', id: '', className: '', parentElement: null,
  innerText: 'ok', textContent: 'ok', getAttribute() { return null; },
  getElementsByTagName() { return { length: 1 }; },
  getBoundingClientRect() { return { width: 10, height: 10 }; }
};
const doc = {
  body, title: 'T', readyState: 'complete',
  location: { href: 'https://example.com/' },
  querySelector() { return null; }
};
global.document = doc;
global.location = doc.location;
global.window = global;
global.scrollX = 0;
global.scrollY = 0;

const watch = __JS_WATCH__;
const state = __JS_STATE__;
const stop = __JS_STOP__;

const installA = vm.runInThisContext('(' + watch + ')')({ token: 'sess-a' });
const installB = vm.runInThisContext('(' + watch + ')')({ token: 'sess-b' });
assert.strictEqual(installA.token, 'sess-a');
assert.strictEqual(installB.token, 'sess-b');
// Установка второго наблюдателя не снимает первый.
const stateA = vm.runInThisContext('(' + state + ')')({ token: 'sess-a' });
assert.strictEqual(stateA.ok, true);
const stateB = vm.runInThisContext('(' + state + ')')({ token: 'sess-b' });
assert.strictEqual(stateB.ok, true);
// Остановка по чужому токену не снимает наблюдатель.
const wrongStop = vm.runInThisContext('(' + stop + ')')({ token: 'other' });
assert.strictEqual(wrongStop, false);
assert.strictEqual(vm.runInThisContext('(' + state + ')')({ token: 'sess-a' }).ok, true);
assert.strictEqual(vm.runInThisContext('(' + stop + ')')({ token: 'sess-a' }), true);
// Снятый наблюдатель в том же документе — не навигация (null).
const stoppedA = vm.runInThisContext('(' + state + ')')({ token: 'sess-a' });
assert.strictEqual(stoppedA.ok, false);
assert.strictEqual(stoppedA.reason, 'stopped');
// Наблюдатель второй сессии продолжает работать.
assert.strictEqual(vm.runInThisContext('(' + state + ')')({ token: 'sess-b' }).ok, true);
"""


def test_js_parallel_watchers_are_isolated_by_token_under_node() -> None:
    script = (
        _PARALLEL_WATCH_SCRIPT.replace("__JS_WATCH__", _JS_CHANGE_WATCH)
        .replace("__JS_STATE__", _JS_CHANGE_STATE)
        .replace("__JS_STOP__", _JS_CHANGE_STOP)
    )
    completed = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
