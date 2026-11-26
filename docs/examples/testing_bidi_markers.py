"""Реальнобраузерный BiDi-тест выделяется парой e2e и bidi."""

import pytest


@pytest.mark.e2e
@pytest.mark.bidi
async def test_bidi_example() -> None:
    """Тело conformance-теста запускается только с установленным браузером."""
