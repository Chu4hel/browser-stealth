"""Тесты обобщённого детекта капч разных вендоров."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.humanize.page import captcha as captcha_module
from browser_stealth.humanize.page.captcha import (
    CaptchaInfo,
    CaptchaState,
    CaptchaVendor,
    detect_captcha,
)


def _tab_with_probe(probe: Any) -> MagicMock:
    """Вкладка, чей evaluate отдаёт заранее заданную пробу DOM."""
    tab = MagicMock()
    tab.evaluate = AsyncMock(return_value=probe)
    return tab


def _probe(**vendors: dict[str, bool]) -> dict[str, dict[str, bool]]:
    defaults = {
        "hcaptcha": {"present": False, "solved": False},
        "recaptcha": {"present": False, "solved": False},
        "geetest": {"present": False, "solved": False},
        "botdetect": {"present": False, "solved": False},
    }
    defaults.update(vendors)
    return defaults


@pytest.mark.asyncio
async def test_detect_captcha_maps_turnstile_states(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turnstile берётся из detect_cf_turnstile: solved и challenge различаются."""
    tab = _tab_with_probe(None)
    monkeypatch.setattr(
        captcha_module,
        "detect_cf_turnstile",
        AsyncMock(return_value={"found": True, "solved": True}),
    )
    assert await detect_captcha(tab) == CaptchaInfo(
        vendor=CaptchaVendor.CLOUDFLARE_TURNSTILE,
        state=CaptchaState.SOLVED,
    )

    monkeypatch.setattr(
        captcha_module,
        "detect_cf_turnstile",
        AsyncMock(return_value={"found": True, "solved": False, "interactive": True}),
    )
    assert await detect_captcha(tab) == CaptchaInfo(
        vendor=CaptchaVendor.CLOUDFLARE_TURNSTILE,
        state=CaptchaState.CHALLENGE,
    )


@pytest.mark.asyncio
async def test_detect_captcha_finds_hcaptcha_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Заполненный h-captcha-response переводит hCaptcha в состояние solved."""
    monkeypatch.setattr(captcha_module, "detect_cf_turnstile", AsyncMock(return_value=None))
    tab = _tab_with_probe(_probe(hcaptcha={"present": True, "solved": True}))

    assert await detect_captcha(tab) == CaptchaInfo(
        vendor=CaptchaVendor.HCAPTCHA,
        state=CaptchaState.SOLVED,
    )


@pytest.mark.asyncio
async def test_detect_captcha_reports_geetest_and_botdetect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GeeTest и BotDetect распознаются как present без токена решения."""
    monkeypatch.setattr(captcha_module, "detect_cf_turnstile", AsyncMock(return_value=None))

    geetest = await detect_captcha(
        _tab_with_probe(_probe(geetest={"present": True, "solved": False}))
    )
    botdetect = await detect_captcha(
        _tab_with_probe(_probe(botdetect={"present": True, "solved": False}))
    )

    assert geetest == CaptchaInfo(vendor=CaptchaVendor.GEETEST, state=CaptchaState.PRESENT)
    assert botdetect == CaptchaInfo(vendor=CaptchaVendor.BOTDETECT, state=CaptchaState.PRESENT)


@pytest.mark.asyncio
async def test_detect_captcha_returns_none_without_captcha(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пустая страница и сбой evaluate дают None, а не исключение."""
    monkeypatch.setattr(captcha_module, "detect_cf_turnstile", AsyncMock(return_value=None))

    assert await detect_captcha(_tab_with_probe(_probe())) is None

    broken = MagicMock()
    broken.evaluate = AsyncMock(side_effect=RuntimeError("cdp недоступен"))
    assert await detect_captcha(broken) is None
