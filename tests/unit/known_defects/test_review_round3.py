"""Регрессионные тесты на замечания CodeRabbit раунда 3 (PR #7)."""

from __future__ import annotations

import asyncio
import gc
import json
import re
import sys
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.antidetect._clipboard_scripts import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
)
from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
)
from browser_stealth.antidetect.context_menu_extension import get_context_menu_extension_dir
from browser_stealth.antidetect.scripts import _get_antidetect_js
from browser_stealth.exceptions import OptionalDependencyError
from browser_stealth.fingerprint import external
from browser_stealth.humanize.pointer import _backends
from browser_stealth.humanize.touch import actions as touch_module


def _extract_grant(script: str) -> str:
    match = re.search(r'__bsSystemCopyGrant = "([^"]+)"', script)
    assert match is not None
    return match.group(1)


@pytest.mark.asyncio
async def test_clipboard_isolation_reuses_token_on_repeat() -> None:
    """Повторная установка изоляции использует уже выданный токен."""
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    assert await apply_clipboard_isolation(page) is True
    first_token = _extract_grant(page.add_init_script.await_args_list[0].args[0])

    assert await apply_clipboard_isolation(page) is True
    second_token = _extract_grant(page.add_init_script.await_args_list[1].args[0])

    assert first_token == second_token

    page.evaluate.reset_mock()
    await copy_to_system_clipboard(page, "секрет")
    copy_script = page.evaluate.await_args.args[0]
    assert json.dumps(first_token) in copy_script


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_uses_context_token() -> None:
    """Токен, сохранённый на BrowserContext, используется для его страницы."""
    context = MagicMock()
    del context.send
    context.add_init_script = AsyncMock()
    context.evaluate = AsyncMock(return_value=True)

    page = MagicMock()
    del page.send
    page.context = context
    page.evaluate = AsyncMock(return_value=True)

    assert await apply_clipboard_isolation(context) is True
    token = _extract_grant(context.add_init_script.await_args.args[0])

    await copy_to_system_clipboard(page, "текст")
    copy_script = page.evaluate.await_args.args[0]
    assert json.dumps(token) in copy_script


def test_clipboard_hook_does_not_expose_programmatic_copy_text() -> None:
    """Программное копирование не сохраняет текст в window.__lastCopiedText."""
    assert "saveIsolatedText(value)" not in INSTALL_CLIPBOARD_HOOK_JS
    assert "__bsVirtualClipboard" in INSTALL_CLIPBOARD_HOOK_JS
    assert "configurable: false" in INSTALL_CLIPBOARD_HOOK_JS
    assert "navigator.clipboard" not in COPY_TO_SYSTEM_CLIPBOARD_JS


def test_context_menu_background_shares_offscreen_creation() -> None:
    """background.js ожидает общий Promise создания offscreen-документа."""
    background = (get_context_menu_extension_dir() / "background.js").read_text(encoding="utf-8")
    assert "let offscreenCreation = null;" in background
    assert "offscreenCreation ??=" in background
    assert "await offscreenCreation;" in background


def test_webgl_iframe_checks_unspecified_params() -> None:
    """В iframe незаданные WebGL vendor/renderer вызывают исходный getParameter."""
    js = _get_antidetect_js(webgl_vendor=None, webgl_renderer=None, stealth_minimal=False)
    assert "const subWebGlVendor = null;" in js
    assert "const subWebGlRenderer = null;" in js
    assert "subWebGlVendor !== null" in js
    assert "subWebGlRenderer !== null" in js


def test_client_hints_parse_brand_with_semicolon_in_quotes() -> None:
    """Бренд с ';' внутри кавычек не обрезается при разборе sec-ch-ua."""
    hints = external._parse_client_hints_headers(
        {"sec-ch-ua": '"Not;A=Brand";v="8", "Chromium";v="133"'}
    )
    assert hints["brands"] == [
        {"brand": "Not;A=Brand", "version": "8"},
        {"brand": "Chromium", "version": "133"},
    ]


def test_fpgen_missing_model_error_mentions_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Сообщение и hint о скачивании модели содержат подкоманду fetch."""
    monkeypatch.setattr(external.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setitem(sys.modules, "fpgen", None)

    with pytest.raises(OptionalDependencyError) as exc_info:
        external._ensure_fpgen()

    assert "python -m fpgen fetch" in str(exc_info.value)
    assert exc_info.value.hint is not None
    assert "python -m fpgen fetch" in exc_info.value.hint


def test_normalize_memory_gb_handles_undefined_and_fraction() -> None:
    """deviceMemory 'undefined', 0.5 и None нормализуются к 8 ГБ."""
    assert external._normalize_memory_gb("undefined") == 8
    assert external._normalize_memory_gb(0.5) == 8
    assert external._normalize_memory_gb(None) == 8
    assert external._normalize_memory_gb(4) == 4


def test_nodriver_fallback_backend_checks_identity_and_cleans_up() -> None:
    """Резервный словарь бэкендов сверяет identity вкладки и очищается при GC."""

    class UnhashableTab:
        __hash__: Any = None

        def __eq__(self, other: object) -> bool:
            return self is other

    _backends._NODRIVER_FALLBACK_BACKENDS.clear()
    tab_a = UnhashableTab()
    tab_b = UnhashableTab()
    try:
        backend_a = _backends._nodriver_backend_for(tab_a)
        assert _backends._nodriver_backend_for(tab_a) is backend_a
        assert _backends._nodriver_backend_for(tab_b) is not backend_a
        assert id(tab_a) in _backends._NODRIVER_FALLBACK_BACKENDS

        key_a = id(tab_a)
        del tab_a
        gc.collect()
        assert key_a not in _backends._NODRIVER_FALLBACK_BACKENDS
    finally:
        _backends._NODRIVER_FALLBACK_BACKENDS.clear()


@pytest.mark.asyncio
async def test_touch_tap_js_end_contains_changed_touch() -> None:
    """touchend передаёт завершённое касание в changedTouches."""

    class FakePage:
        def __init__(self) -> None:
            self.mouse = MagicMock()
            self.mouse.click = AsyncMock()
            self.evaluate = AsyncMock(return_value=True)

    page = FakePage()
    with patch("browser_stealth.humanize.touch.actions.asyncio.sleep", AsyncMock()):
        await touch_module.async_touch_tap(page, 50.0, 60.0, hold_time=0.0)

    scripts = [c.args[0] for c in page.evaluate.await_args_list if c.args]
    assert "changedTouches: [t]" in scripts[-1]
    assert "new Touch({ identifier: 1" in scripts[-1]


@pytest.mark.asyncio
async def test_touch_tap_nodriver_end_cleanup_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Зависший touchEnd в finally не блокирует возврат async_touch_tap."""
    tab = MagicMock()
    tab._is_nodriver = True
    calls: list[str] = []
    hanging = asyncio.Event()

    async def fake_send(cmd: Any) -> None:
        name = cmd[1]["type_"] if isinstance(cmd, tuple) else getattr(cmd, "type_", None)
        calls.append(str(name))
        if name == "touchEnd":
            await hanging.wait()

    tab.send = fake_send

    class FakeInput:
        @staticmethod
        def TouchPoint(**kwargs: Any) -> dict[str, Any]:
            return kwargs

        @staticmethod
        def dispatch_touch_event(**kwargs: Any) -> Any:
            return ("dispatch_touch_event", kwargs)

    fake_cdp = MagicMock()
    fake_cdp.input_ = FakeInput
    monkeypatch.setattr(touch_module, "_TOUCH_END_CLEANUP_TIMEOUT", 0.05)

    with (
        patch.dict(
            sys.modules,
            {"nodriver": MagicMock(), "nodriver.cdp": fake_cdp, "nodriver.cdp.input_": FakeInput},
        ),
        patch("browser_stealth.humanize.touch.actions._ensure_nodriver", lambda: None),
        patch("browser_stealth.humanize.touch.actions.asyncio.sleep", AsyncMock()),
    ):
        started = time.monotonic()
        await asyncio.wait_for(
            touch_module.async_touch_tap(tab, 200.0, 300.0, hold_time=0.0), timeout=1.0
        )
        elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert calls[-1] == "touchEnd"
