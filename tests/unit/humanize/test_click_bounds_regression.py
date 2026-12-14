"""Регрессионные тесты автоматического удержания курсора в границах целевой кнопки."""

from __future__ import annotations

import random
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.humanize import BezierCurveGenerator, WindMouseGenerator, async_click


@pytest.mark.asyncio
async def test_async_click_by_selector_resolves_and_passes_bounds() -> None:
    """async_click(selector=...) должен автоматически передавать bounds элемента в async_move_mouse."""
    page = MagicMock()
    page.mouse = MagicMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()
    elem = MagicMock()
    elem.bounding_box = AsyncMock(
        return_value={"x": 100.0, "y": 400.0, "width": 200.0, "height": 40.0}
    )
    page.query_selector = AsyncMock(return_value=elem)

    with (
        patch("browser_stealth.humanize.pointer._backends._is_nodriver", return_value=False),
        patch("browser_stealth.humanize.pointer._backends._is_playwright", return_value=True),
        patch("browser_stealth.humanize._actions_helpers._is_nodriver", return_value=False),
        patch("browser_stealth.humanize._actions_helpers._is_playwright", return_value=True),
        patch(
            "browser_stealth.humanize.pointer.click.async_move_mouse",
            new_callable=AsyncMock,
        ) as mock_move,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        result = await async_click(page, selector='[data-qa="add-cover-letter"]')

    assert result.clicked is True
    mock_move.assert_awaited_once()
    kwargs = mock_move.call_args.kwargs
    assert kwargs["bounds"] == (100.0, 400.0, 300.0, 440.0)
    assert 100 <= kwargs["x"] <= 300
    assert 400 <= kwargs["y"] <= 440


@pytest.mark.parametrize("algorithm", ["windmouse", "bezier"])
def test_generators_stay_within_button_bounds_near_adjacent_button(algorithm: str) -> None:
    """При заданных bounds кнопки курсор не заносит в соседнюю кнопку «Сгенерировать»."""
    # Целевая кнопка «Добавить сопроводительное» / «Отправить»
    btn_bounds = (100.0, 400.0, 300.0, 440.0)
    target_pt = (200, 420)
    # Соседняя кнопка «Сгенерировать» справа (x: 310..460, y: 400..440)
    gen_left, gen_top, gen_right, gen_bottom = 310.0, 400.0, 460.0, 440.0

    for seed in range(200):
        random.seed(seed)
        if algorithm == "windmouse":
            raw = WindMouseGenerator().generate(
                (200, 260), target_pt, bounds=btn_bounds, with_delays=False
            )
            pts = raw
        else:
            pts = BezierCurveGenerator().generate(
                (200, 260), target_pt, steps=25, bounds=btn_bounds
            )

        assert pts[-1] == target_pt
        for px, py in pts:
            assert not (gen_left <= px <= gen_right and gen_top <= py <= gen_bottom), (
                f"{algorithm} seed={seed}: курсор ({px}, {py}) занесло в соседнюю кнопку"
            )
