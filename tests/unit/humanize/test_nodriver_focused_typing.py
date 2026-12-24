"""Тесты focused-ввода в nodriver: клавишные действия не вставляются текстом."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from browser_stealth.humanize.input import _nodriver_typing as nd

pytestmark = pytest.mark.asyncio


async def test_async_type_nodriver_focused_dispatches_key_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Действия 'key' отправляются как события клавиш, а не как insert_text."""
    actions = [
        SimpleNamespace(action="type", char="a"),
        SimpleNamespace(action="key", char="ArrowLeft"),
        SimpleNamespace(action="backspace", char=""),
    ]

    class FakeGenerator:
        def generate_sequence(self, text: str, **kwargs: Any) -> list[Any]:
            return list(actions)

    class FakeDelayGenerator:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def generate(self, delay: float) -> float:
            return 0.0

    dispatched: list[str] = []
    sent: list[Any] = []

    async def fake_dispatch(page: Any, cdp_input: Any, **kwargs: Any) -> None:
        dispatched.append(kwargs["key"])

    class FakePage:
        async def send(self, cmd: Any) -> None:
            sent.append(cmd)

    monkeypatch.setattr("browser_stealth.humanize.math_utils.KeyboardTypoGenerator", FakeGenerator)
    monkeypatch.setattr(
        "browser_stealth.humanize.math_utils.JitterDelayGenerator", FakeDelayGenerator
    )
    monkeypatch.setattr(nd, "_dispatch_cdp_key", fake_dispatch)
    monkeypatch.setattr(nd, "_ensure_nodriver", lambda: None)
    mock_cdp = MagicMock()
    mock_cdp.input_ = MagicMock()
    monkeypatch.setitem(sys.modules, "nodriver", MagicMock())
    monkeypatch.setitem(sys.modules, "nodriver.cdp", mock_cdp)

    await nd._async_type_nodriver_focused(FakePage(), "a")

    assert dispatched == ["ArrowLeft", "Backspace"]
    assert len(sent) == 1
