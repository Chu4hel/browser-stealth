"""Универсальное ожидание готовности SPA-страницы."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from browser_stealth.captcha import detect_image_captcha
from browser_stealth.exceptions import BrowserSessionTimeoutError, BrowserStealthError
from browser_stealth.logging import get_logger

from .turnstile import detect_cf_turnstile

logger = get_logger(__name__)

_JS_CHECK_PAGE_READY = """
(function(selectors, requireBody, trackQuiet) {
  var now = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
  var readyState = typeof document !== 'undefined' && document.readyState ? String(document.readyState) : '';
  var body = typeof document !== 'undefined' ? document.body : null;
  var hasBody = false;
  if (body) {
    var text = String(body.innerText || body.textContent || '').trim();
    var childCount = body.children ? body.children.length : 0;
    hasBody = text.length > 0 || childCount > 0;
  }
  var matchedSelector = null;
  if (Array.isArray(selectors) && selectors.length > 0 && typeof document !== 'undefined') {
    for (var i = 0; i < selectors.length; i++) {
      var sel = selectors[i];
      if (!sel) continue;
      try {
        if (document.querySelector(sel) !== null) {
          matchedSelector = sel;
          break;
        }
      } catch (e) {}
    }
  }
  var quietMs = 0;
  if (trackQuiet && typeof window !== 'undefined') {
    if (typeof window.__bsDomQuietSince !== 'number') {
      window.__bsDomQuietSince = now;
    }
    if (!window.__bsDomQuietObserver && typeof MutationObserver !== 'undefined' && document.documentElement) {
      window.__bsDomQuietObserver = new MutationObserver(function() {
        window.__bsDomQuietSince = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
      });
      window.__bsDomQuietObserver.observe(document.documentElement, {
        subtree: true,
        childList: true,
        attributes: true,
        characterData: true
      });
    }
    quietMs = Math.max(0, now - window.__bsDomQuietSince);
  }
  return {
    readyState: readyState,
    hasBody: requireBody ? hasBody : Boolean(body),
    matchedSelector: matchedSelector,
    quietMs: quietMs
  };
})
"""


class PageReadyResult(BaseModel):
    """Типизированный результат ожидания готовности страницы.

    Attributes:
        ready: True, если страница готова к взаимодействию.
        ready_state: Значение ``document.readyState`` на момент завершения.
        has_body: Присутствует ли непустой ``document.body``.
        matched_selector: Первый найденный селектор из ``expected_selectors`` или None.
        quiet_ms: Сколько миллисекунд DOM не менялся на момент завершения ожидания.
        anti_bot_detected: Обнаружен ли активный (нерешённый) антибот-челлендж.
        anti_bot_kind: Тип обнаруженного антибота (например, ``"cf_turnstile"``).
        timed_out: True, если ожидание завершилось по таймауту.
        elapsed_ms: Затраченное время в миллисекундах.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ready: bool
    ready_state: str = ""
    has_body: bool = False
    matched_selector: str | None = None
    quiet_ms: float = 0.0
    anti_bot_detected: bool = False
    anti_bot_kind: str | None = None
    timed_out: bool = False
    elapsed_ms: float = 0.0

    def __bool__(self) -> bool:
        """Позволяет использовать результат в булевых выражениях (``if await wait_for_page_ready(...):``)."""
        return self.ready


def _normalize_selectors(expected_selectors: Sequence[str] | str | None) -> tuple[str, ...]:
    """Нормализует селекторы в кортеж непустых строк."""
    if expected_selectors is None:
        return ()
    if isinstance(expected_selectors, str):
        stripped = expected_selectors.strip()
        return (stripped,) if stripped else ()
    return tuple(s.strip() for s in expected_selectors if isinstance(s, str) and s.strip())


async def _evaluate_ready_probe(
    tab: Any,
    selectors: tuple[str, ...],
    require_non_empty_body: bool,
    track_quiet: bool,
    eval_timeout: float,
) -> dict[str, Any] | None:
    """Выполняет JS-проверку readyState, body, селекторов и тишины DOM."""
    eval_method = getattr(tab, "evaluate", None)
    if not callable(eval_method):
        return None
    script = (
        f"({_JS_CHECK_PAGE_READY})"
        f"({json.dumps(list(selectors))}, {json.dumps(require_non_empty_body)}, "
        f"{json.dumps(track_quiet)})"
    )
    res = eval_method(script)
    if inspect.isawaitable(res):
        res = await asyncio.wait_for(res, timeout=eval_timeout)
    return res if isinstance(res, dict) else None


async def wait_for_page_ready(
    tab: Any,
    expected_selectors: Sequence[str] | str | None = None,
    check_anti_bot: bool = True,
    *,
    timeout: float = 30.0,
    poll_interval: float = 0.25,
    anti_bot_check_interval: float = 1.0,
    require_non_empty_body: bool = True,
    quiet_ms: float = 0.0,
    accepted_ready_states: Sequence[str] = ("interactive", "complete"),
    raise_on_timeout: bool = False,
    raise_on_anti_bot: bool = False,
) -> PageReadyResult:
    """Ожидает готовности SPA-страницы с проверкой DOM и антибот-челленджей.

    Поллит ``document.readyState``, непустой ``document.body``, появление хотя бы
    одного из ``expected_selectors`` (если заданы) и при ``quiet_ms>0`` — тишину
    DOM (отсутствие мутаций, отслеживаемых ``MutationObserver``). При
    ``check_anti_bot=True`` периодически проверяет наличие Cloudflare Turnstile
    через :func:`detect_cf_turnstile`.

    Args:
        tab: Вкладка браузера (nodriver Tab или Playwright Page) с методом ``evaluate``.
        expected_selectors: CSS-селектор или последовательность селекторов,
            появление хотя бы одного из которых означает готовность SPA.
        check_anti_bot: Проверять ли периодически наличие Cloudflare Turnstile.
        timeout: Максимальное время ожидания в секундах.
        poll_interval: Интервал между проверками DOM в секундах.
        anti_bot_check_interval: Минимальный интервал между вызовами ``detect_cf_turnstile``.
        require_non_empty_body: Требовать ли непустой ``document.body`` (текст или дочерние узлы).
        quiet_ms: Сколько миллисекунд DOM должен оставаться неизменным после
            выполнения остальных условий (0 — не ждать тишины).
        accepted_ready_states: Допустимые значения ``document.readyState``.
        raise_on_timeout: Выбрасывать ли ``BrowserSessionTimeoutError`` при истечении таймаута.
        raise_on_anti_bot: Выбрасывать ли ``BrowserStealthError`` сразу при обнаружении антибота.

    Returns:
        Экземпляр :class:`PageReadyResult` с деталями состояния страницы.

    Raises:
        BrowserSessionTimeoutError: Если ``raise_on_timeout=True`` и страница не стала готова за ``timeout``.
        BrowserStealthError: Если ``raise_on_anti_bot=True`` и обнаружен нерешённый антибот.
    """
    started_at = time.monotonic()
    if tab is None or not callable(getattr(tab, "evaluate", None)):
        return PageReadyResult(ready=False, elapsed_ms=0.0)

    selectors = _normalize_selectors(expected_selectors)
    accepted_states = {s.lower() for s in accepted_ready_states if s}
    effective_timeout = max(0.0, float(timeout))
    effective_poll = max(0.01, float(poll_interval))
    effective_antibot_interval = max(0.0, float(anti_bot_check_interval))
    effective_quiet = max(0.0, float(quiet_ms))
    track_quiet = effective_quiet > 0.0

    last_ready_state = ""
    last_has_body = False
    last_matched_selector: str | None = None
    last_quiet_ms = 0.0
    anti_bot_detected = False
    anti_bot_kind: str | None = None
    last_antibot_check = -effective_antibot_interval - 1.0

    while True:
        now = time.monotonic()
        elapsed_sec = now - started_at

        if check_anti_bot and (now - last_antibot_check) >= effective_antibot_interval:
            last_antibot_check = now
            try:
                turnstile = await detect_cf_turnstile(tab)
            except Exception as exc:
                logger.debug("Ошибка проверки антибота в wait_for_page_ready: %s", exc)
                turnstile = None

            if (
                isinstance(turnstile, dict)
                and turnstile.get("found")
                and not turnstile.get("solved")
            ):
                anti_bot_detected = True
                anti_bot_kind = "cf_turnstile"
                if raise_on_anti_bot:
                    raise BrowserStealthError(
                        "Обнаружен нерешённый антибот-челлендж Cloudflare Turnstile.",
                        code="anti_bot_detected",
                    )
            else:
                try:
                    image_captcha = await detect_image_captcha(tab)
                except Exception as exc:
                    logger.debug("Ошибка проверки image-капчи в wait_for_page_ready: %s", exc)
                    image_captcha = None

                if isinstance(image_captcha, dict) and image_captcha.get("found"):
                    anti_bot_detected = True
                    anti_bot_kind = "image_captcha"
                    if raise_on_anti_bot:
                        raise BrowserStealthError(
                            "Обнаружена графическая капча (anti-bot).",
                            code="anti_bot_detected",
                        )
                else:
                    anti_bot_detected = False
                    anti_bot_kind = None

        eval_timeout = (
            max(0.5, min(5.0, effective_timeout - elapsed_sec)) if effective_timeout > 0 else 1.0
        )
        try:
            probe = await _evaluate_ready_probe(
                tab,
                selectors=selectors,
                require_non_empty_body=require_non_empty_body,
                track_quiet=track_quiet,
                eval_timeout=eval_timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Сбой DOM-проверки в wait_for_page_ready: %s", exc)
            probe = None

        if isinstance(probe, dict):
            last_ready_state = str(probe.get("readyState") or "")
            last_has_body = bool(probe.get("hasBody"))
            matched = probe.get("matchedSelector")
            last_matched_selector = str(matched) if isinstance(matched, str) and matched else None
            quiet_value = probe.get("quietMs")
            last_quiet_ms = float(quiet_value) if isinstance(quiet_value, (int, float)) else 0.0

            state_ok = not accepted_states or last_ready_state.lower() in accepted_states
            body_ok = last_has_body if require_non_empty_body else True
            selectors_ok = (last_matched_selector is not None) if selectors else True
            quiet_ok = (not track_quiet) or last_quiet_ms >= effective_quiet

            if state_ok and body_ok and selectors_ok and quiet_ok and not anti_bot_detected:
                return PageReadyResult(
                    ready=True,
                    ready_state=last_ready_state,
                    has_body=last_has_body,
                    matched_selector=last_matched_selector,
                    quiet_ms=round(last_quiet_ms, 2),
                    anti_bot_detected=False,
                    anti_bot_kind=None,
                    timed_out=False,
                    elapsed_ms=round((time.monotonic() - started_at) * 1000.0, 2),
                )

        elapsed_sec = time.monotonic() - started_at
        if elapsed_sec >= effective_timeout:
            result = PageReadyResult(
                ready=False,
                ready_state=last_ready_state,
                has_body=last_has_body,
                matched_selector=last_matched_selector,
                quiet_ms=round(last_quiet_ms, 2),
                anti_bot_detected=anti_bot_detected,
                anti_bot_kind=anti_bot_kind,
                timed_out=True,
                elapsed_ms=round(elapsed_sec * 1000.0, 2),
            )
            if raise_on_timeout:
                raise BrowserSessionTimeoutError(
                    f"Страница не достигла готовности за {effective_timeout:.1f} с "
                    f"(readyState={last_ready_state!r}, has_body={last_has_body}, "
                    f"anti_bot_detected={anti_bot_detected})."
                )
            return result

        sleep_for = min(effective_poll, max(0.0, effective_timeout - elapsed_sec))
        if sleep_for > 0:
            await asyncio.sleep(sleep_for)


__all__ = [
    "PageReadyResult",
    "wait_for_page_ready",
]
