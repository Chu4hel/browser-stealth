"""Регрессионные тесты исправлений корневых модулей: lifecycle, plugin, dto, forms, captcha, crypto."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest

from browser_stealth import captcha as captcha_module
from browser_stealth import crypto as crypto_module
from browser_stealth import lifecycle
from browser_stealth import plugin as plugin_module
from browser_stealth.dto import PageSnapshot
from browser_stealth.forms import FormQuestion, fill_form


@pytest.fixture
def isolated_callbacks() -> Iterator[None]:
    """Сохраняет и восстанавливает глобальное состояние lifecycle."""
    saved_callbacks = list(lifecycle._callbacks)
    saved_tasks = set(lifecycle._pending_tasks)
    lifecycle._callbacks.clear()
    lifecycle._pending_tasks.clear()
    try:
        yield
    finally:
        lifecycle._callbacks.clear()
        lifecycle._callbacks.extend(saved_callbacks)
        lifecycle._pending_tasks.clear()
        lifecycle._pending_tasks.update(saved_tasks)


@pytest.mark.asyncio
async def test_lifecycle_tracks_background_task_until_done(isolated_callbacks: None) -> None:
    """Асинхронная очистка в работающем loop удерживается в _pending_tasks до завершения."""
    done = asyncio.Event()

    async def cleanup() -> None:
        await asyncio.sleep(0)
        done.set()

    lifecycle.register_cleanup(cleanup)

    lifecycle._run_cleanups()

    assert len(lifecycle._pending_tasks) == 1
    await asyncio.wait_for(done.wait(), timeout=1.0)
    for _ in range(10):
        if not lifecycle._pending_tasks:
            break
        await asyncio.sleep(0)
    assert lifecycle._pending_tasks == set()


@pytest.mark.asyncio
async def test_plugin_keeps_reference_to_background_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Фоновая задача плагина хранится в _background_tasks до завершения."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_apply(context: Any, config: Any = None) -> None:
        started.set()
        await release.wait()

    monkeypatch.setattr(plugin_module, "apply_antidetect_playwright", fake_apply)
    plugin_module._background_tasks.clear()
    try:
        plugin = plugin_module.BrowserStealthPluginImpl()
        plugin.apply_playwright(object())

        assert len(plugin_module._background_tasks) == 1
        await asyncio.wait_for(started.wait(), timeout=1.0)
        release.set()
        for _ in range(10):
            if not plugin_module._background_tasks:
                break
            await asyncio.sleep(0)
        assert plugin_module._background_tasks == set()
    finally:
        plugin_module._background_tasks.clear()


def test_page_snapshot_from_raw_dict_survives_malformed_numbers() -> None:
    """Нечисловые viewport/box не валят from_raw_dict, а заменяются безопасными значениями."""
    snapshot = PageSnapshot.from_raw_dict(
        {
            "viewport": {"width": "bad", "height": "10px", "scrollX": None, "scrollY": "2.5"},
            "nodes": [{"tag": "div", "box": [1, "x", None, 4]}],
        }
    )

    assert snapshot.viewport.width == 0.0
    assert snapshot.viewport.height == 0.0
    assert snapshot.viewport.scroll_x == 0.0
    assert snapshot.viewport.scroll_y == 2.5
    assert snapshot.nodes[0].box == (1.0, 0.0, 0.0, 4.0)


class _FailingTab:
    """Вкладка, evaluate которой падает с секретом в тексте ошибки."""

    async def evaluate(self, script: str) -> Any:
        raise RuntimeError(
            "navigation failed for https://user:pass@example.com/path?token=secret-token-123"
        )


@pytest.mark.asyncio
async def test_fill_form_error_is_redacted() -> None:
    """Ошибка fill_form проходит через safe_message и не раскрывает секреты."""
    report = await fill_form(
        _FailingTab(),
        [FormQuestion(question_text="Имя", suggested_answer="Иван")],
    )

    error = report["error"]
    assert isinstance(error, str)
    assert "secret-token-123" not in error
    assert "pass@" not in error


@pytest.mark.asyncio
async def test_wait_captcha_never_busy_loops_with_zero_poll_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """poll_interval=0 не приводит к busy-loop: минимальная пауза сохраняется."""

    class FakeTab:
        async def evaluate(self, script: str) -> str:
            return json.dumps(
                {
                    "found": True,
                    "loaded": False,
                    "src": "https://hh.ru/captcha?key=k1",
                    "data_url": "",
                }
            )

    now = {"value": 0.0}
    delays: list[float] = []

    def fake_monotonic() -> float:
        return now["value"]

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)
        now["value"] += delay

    monkeypatch.setattr(captcha_module.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(captcha_module.asyncio, "sleep", fake_sleep)

    resolved = await captcha_module.wait_for_manual_captcha_resolution(
        FakeTab(), timeout=0.05, poll_interval=0.0
    )

    assert resolved is False
    assert delays
    assert all(delay >= 0.001 for delay in delays)


def test_decrypt_rejects_oversized_ciphertext(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ciphertext больше допустимого лимита отвергается до декодирования."""
    token = crypto_module.encrypt_portable("payload", seed="limit-seed")
    monkeypatch.setattr(crypto_module, "_MAX_CIPHERTEXT_SIZE", 4)

    with pytest.raises(ValueError):
        crypto_module.decrypt_portable(token, seed="limit-seed", raise_on_error=True)
