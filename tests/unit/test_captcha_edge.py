"""Граничные случаи Canvas-снимков капчи и HITL-ожидания."""

from __future__ import annotations

import json
from typing import Any

import pytest

from browser_stealth.captcha import (
    CaptchaSnapshot,
    captcha_snapshot,
    detect_hh_captcha,
    save_captcha_snapshot,
    verify_captcha_key,
    wait_for_manual_captcha_resolution,
)


class SequenceTab:
    """Вкладка, возвращающая последовательность ответов evaluate."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.index = 0
        self.calls = 0

    async def evaluate(self, script: str) -> Any:
        self.calls += 1
        if self.index >= len(self.responses):
            return json.dumps({"found": False, "loaded": False, "data_url": ""})
        value = self.responses[self.index]
        self.index += 1
        return value


class NoEvaluateTab:
    """Вкладка без метода evaluate."""


class RaisingTab:
    """Вкладка, у которой evaluate всегда падает."""

    async def evaluate(self, script: str) -> Any:
        raise RuntimeError("CDP недоступен")


def _payload(**overrides: Any) -> dict[str, Any]:
    """Создаёт ответ JS с контейнером капчи."""
    data: dict[str, Any] = {
        "found": True,
        "loaded": False,
        "image": False,
        "src": "https://hh.ru/captcha/picture?key=k1",
        "width": 0,
        "height": 0,
        "data_url": "",
    }
    data.update(overrides)
    return data


@pytest.mark.asyncio
async def test_detect_without_evaluate_reports_unavailable() -> None:
    """Без evaluate детектор сообщает reason='unavailable'."""
    status = await detect_hh_captcha(NoEvaluateTab())

    assert status["found"] is False
    assert status["loaded"] is False
    assert status["reason"] == "unavailable"


@pytest.mark.asyncio
async def test_detect_on_evaluate_error_reports_unavailable() -> None:
    """Ошибка evaluate не всплывает наружу и трактуется как unavailable."""
    status = await detect_hh_captcha(RaisingTab())

    assert status["reason"] == "unavailable"


@pytest.mark.asyncio
async def test_detect_on_invalid_json_reports_unavailable() -> None:
    """Некорректный JSON от evaluate трактуется как недоступность капчи."""
    tab = SequenceTab(["not-a-json"])

    status = await detect_hh_captcha(tab)

    assert status["reason"] == "unavailable"
    assert tab.calls == 1


@pytest.mark.asyncio
async def test_captcha_snapshot_without_evaluate_returns_empty_model() -> None:
    """captcha_snapshot без evaluate возвращает пустую модель с селекторами."""
    snapshot = await captcha_snapshot(NoEvaluateTab())

    assert isinstance(snapshot, CaptchaSnapshot)
    assert snapshot.found is False
    assert snapshot.loaded is False
    assert snapshot.image_bytes == b""
    assert snapshot.sha256 == ""
    assert snapshot.selectors


@pytest.mark.asyncio
async def test_wait_returns_false_for_invalid_timeout_or_tab() -> None:
    """timeout <= 0 и tab=None дают False без опроса вкладки."""
    tab = SequenceTab([json.dumps(_payload())])

    assert await wait_for_manual_captcha_resolution(tab, timeout=0) is False
    assert await wait_for_manual_captcha_resolution(None, timeout=5.0) is False
    assert tab.calls == 0


@pytest.mark.asyncio
async def test_wait_awaits_async_on_status_callback() -> None:
    """Асинхронный on_status дожидается выполнения и получает статусы опроса."""
    tab = SequenceTab(
        [
            json.dumps(_payload(found=True)),
            json.dumps(_payload(found=False, src="")),
        ]
    )
    seen: list[bool] = []

    async def on_status(status: dict[str, Any]) -> None:
        seen.append(bool(status["found"]))

    resolved = await wait_for_manual_captcha_resolution(
        tab,
        timeout=2.0,
        poll_interval=0.0,
        on_status=on_status,
    )

    assert resolved is True
    assert seen == [True, False]


@pytest.mark.asyncio
async def test_wait_swallows_on_status_errors_and_continues() -> None:
    """Исключение в on_status логируется, но ожидание продолжается."""
    tab = SequenceTab(
        [
            json.dumps(_payload(found=True)),
            json.dumps(_payload(found=False, src="")),
        ]
    )
    calls: list[int] = []

    def on_status(status: dict[str, Any]) -> None:
        calls.append(1)
        raise RuntimeError("ui error")

    resolved = await wait_for_manual_captcha_resolution(
        tab,
        timeout=2.0,
        poll_interval=0.0,
        on_status=on_status,
    )

    assert resolved is True
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_wait_detects_key_change_against_explicit_expected_key() -> None:
    """При заданном expected_captcha_key смена ключа сразу останавливает ожидание."""
    tab = SequenceTab([json.dumps(_payload(src="https://hh.ru/captcha?key=k2"))])
    statuses: list[dict[str, Any]] = []

    resolved = await wait_for_manual_captcha_resolution(
        tab,
        timeout=2.0,
        poll_interval=0.0,
        on_status=statuses.append,
        expected_captcha_key="k1",
        stop_on_key_change=True,
    )

    assert resolved is False
    assert len(statuses) == 1
    assert statuses[0]["initial_captcha_key"] == "k1"
    assert statuses[0]["key_changed"] is True


@pytest.mark.asyncio
async def test_save_captcha_snapshot_returns_none_without_image(tmp_path) -> None:
    """Если изображение не загружено, файл не создаётся и возвращается None."""
    tab = SequenceTab([json.dumps(_payload(found=True, loaded=False))])
    target = tmp_path / "captcha.png"

    saved = await save_captcha_snapshot(tab, target)

    assert saved is None
    assert not target.exists()


@pytest.mark.asyncio
async def test_verify_captcha_key_false_when_captcha_absent() -> None:
    """verify_captcha_key возвращает False, если капчи нет на странице."""
    tab = SequenceTab([json.dumps(_payload(found=False, src=""))])

    assert await verify_captcha_key(tab, "k1") is False
