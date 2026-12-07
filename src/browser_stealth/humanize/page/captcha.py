"""Обобщённое обнаружение капч: Cloudflare Turnstile, hCaptcha, GeeTest, BotDetect, reCAPTCHA.

Модуль отвечает только на вопрос «какая капча на странице и в каком она состоянии»,
не пытаясь её решить. Для Turnstile используется существующий детектор
:func:`browser_stealth.humanize.page.turnstile.detect_cf_turnstile`, остальные
вендоры распознаются по DOM-маркерам и заполненным response-токенам.
"""

from __future__ import annotations

import inspect
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict

from browser_stealth.logging import get_logger

from .turnstile import detect_cf_turnstile

logger = get_logger(__name__)


class CaptchaVendor(str, Enum):
    """Поддерживаемые вендоры капч."""

    CLOUDFLARE_TURNSTILE = "cloudflare_turnstile"
    HCAPTCHA = "hcaptcha"
    RECAPTCHA = "recaptcha"
    GEETEST = "geetest"
    BOTDETECT = "botdetect"


class CaptchaState(str, Enum):
    """Наблюдаемое состояние капчи."""

    PRESENT = "present"
    CHALLENGE = "challenge"
    SOLVED = "solved"


class CaptchaInfo(BaseModel):
    """Найденная капча: вендор и её состояние."""

    model_config = ConfigDict(frozen=True)

    vendor: CaptchaVendor
    state: CaptchaState


CAPTCHA_PROBE_JS = """
(function() {
  function findAll(root, selector) {
    var out = [];
    try { out = Array.prototype.slice.call(root.querySelectorAll(selector)); } catch (e) {}
    try {
      var all = root.querySelectorAll('*');
      for (var i = 0; i < all.length; i++) {
        if (all[i] && all[i].shadowRoot) {
          out = out.concat(findAll(all[i].shadowRoot, selector));
        }
      }
    } catch (e) {}
    return out;
  }
  function has(selector) { return findAll(document, selector).length > 0; }
  function filled(selector) {
    var nodes = findAll(document, selector);
    for (var i = 0; i < nodes.length; i++) {
      var value = nodes[i] && nodes[i].value;
      if (value && String(value).trim().length > 10) { return true; }
    }
    return false;
  }
  var hcaptcha = has('iframe[src*="hcaptcha.com"]') || has('div.h-captcha') ||
    has('[data-hcaptcha-widget-id]') || has('textarea[name="h-captcha-response"]');
  var recaptcha = has('iframe[src*="recaptcha"]') || has('div.g-recaptcha') ||
    has('textarea[name="g-recaptcha-response"]');
  var geetest = has('.geetest_holder') || has('[class*="geetest"]') ||
    has('script[src*="geetest"]') || has('input[name="geetest_challenge"]');
  var botdetect = has('img[src*="BotDetectCaptcha"]') || has('img[src*="Captcha.ashx"]') ||
    has('[class*="LBD_Captcha"]') || has('input[name*="CaptchaCode"]');
  return {
    hcaptcha: {
      present: hcaptcha,
      solved: hcaptcha && filled('textarea[name="h-captcha-response"]')
    },
    recaptcha: {
      present: recaptcha,
      solved: recaptcha && filled('textarea[name="g-recaptcha-response"]')
    },
    geetest: { present: geetest, solved: false },
    botdetect: { present: botdetect, solved: false }
  };
})();
"""

_VENDOR_PROBES: tuple[tuple[CaptchaVendor, str], ...] = (
    (CaptchaVendor.HCAPTCHA, "hcaptcha"),
    (CaptchaVendor.RECAPTCHA, "recaptcha"),
    (CaptchaVendor.GEETEST, "geetest"),
    (CaptchaVendor.BOTDETECT, "botdetect"),
)


async def _evaluate_js(tab: Any, script: str) -> Any:
    """Выполняет JavaScript в контексте nodriver Tab или Playwright Page."""
    eval_method = getattr(tab, "evaluate", None)
    if not callable(eval_method):
        return None
    result = eval_method(script)
    if inspect.isawaitable(result):
        return await result
    return result


def _state(solved: bool, challenge: bool = False) -> CaptchaState:
    """Сопоставляет флаги детекта состоянию капчи."""
    if solved:
        return CaptchaState.SOLVED
    if challenge:
        return CaptchaState.CHALLENGE
    return CaptchaState.PRESENT


async def _detect_turnstile(tab: Any) -> CaptchaInfo | None:
    """Обнаруживает Turnstile через существующий детектор Cloudflare."""
    try:
        detected = await detect_cf_turnstile(tab)
    except Exception as exc:
        logger.debug(f"Ошибка детекта Turnstile: {exc}")
        return None
    if not isinstance(detected, dict) or not detected.get("found"):
        return None
    state = _state(
        solved=bool(detected.get("solved")),
        challenge=bool(detected.get("interactive")),
    )
    return CaptchaInfo(vendor=CaptchaVendor.CLOUDFLARE_TURNSTILE, state=state)


async def detect_captcha(tab: Any) -> CaptchaInfo | None:
    """Определяет вендора и состояние капчи на странице.

    Порядок проверки: Cloudflare Turnstile, hCaptcha, reCAPTCHA, GeeTest,
    BotDetect. Возвращается первая найденная капча.

    Args:
        tab: Объект вкладки nodriver Tab или Playwright Page.

    Returns:
        CaptchaInfo с вендором и состоянием либо None, если капчи нет.
    """
    turnstile = await _detect_turnstile(tab)
    if turnstile is not None:
        return turnstile

    try:
        probe = await _evaluate_js(tab, CAPTCHA_PROBE_JS)
    except Exception as exc:
        logger.debug(f"Ошибка детекта капчи: {exc}")
        return None
    if not isinstance(probe, dict):
        return None

    for vendor, key in _VENDOR_PROBES:
        data = probe.get(key)
        if not isinstance(data, dict) or not data.get("present"):
            continue
        return CaptchaInfo(vendor=vendor, state=_state(solved=bool(data.get("solved"))))
    return None


__all__ = [
    "CAPTCHA_PROBE_JS",
    "CaptchaInfo",
    "CaptchaState",
    "CaptchaVendor",
    "detect_captcha",
]
