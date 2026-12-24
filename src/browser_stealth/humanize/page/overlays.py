"""Декларативный механизм подавления и безопасного закрытия фоновых оверлеев."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
import uuid
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from browser_stealth.logging import get_logger

from .._actions_helpers import _is_nodriver, _is_playwright
from ..pointer.actions import async_click

logger = get_logger(__name__)

DEFAULT_OVERLAY_CLOSE_SELECTORS: tuple[str, ...] = (
    '[data-qa="modal-close"]',
    '[data-qa="popup-close"]',
    '[data-qa="close-button"]',
    '[data-dismiss="modal"]',
    '[role="dialog"] button[aria-label*="Закрыть" i]',
    '[role="dialog"] button[aria-label*="Close" i]',
    '[aria-modal="true"] button[aria-label*="Закрыть" i]',
    '[aria-modal="true"] button[aria-label*="Close" i]',
    'button[aria-label="Закрыть"]',
    'button[aria-label="Close"]',
    ".modal-close",
    ".popup-close",
)

DEFAULT_OVERLAY_CLOSE_TEXTS: tuple[str, ...] = (
    "закрыть",
    "close",
    "не сейчас",
    "позже",
    "нет, спасибо",
    "пропустить",
    "понятно",
    "×",
    "✕",
)

DEFAULT_BACKDROP_SELECTORS: tuple[str, ...] = (
    ".modal-backdrop",
    '[data-qa="modal-overlay"]',
    '[class*="modal-overlay"]',
    '[class*="popup-overlay"]',
    '[class*="backdrop"]',
)

_JS_FIND_OVERLAY_TARGET = """
(function(closeSelectors, closeTexts, backdropSelectors, protectedSelectors, marker) {
  if (typeof document === 'undefined' || !document.body) {
    return { action: 'none', hasOverlay: false, skippedProtected: 0, overlayCount: 0 };
  }

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    var style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (style && (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')) {
      return false;
    }
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function findContainer(el) {
    if (!el || !el.closest) return el;
    return el.closest('[role="dialog"], [aria-modal="true"], [class*="modal"], [class*="popup"], [class*="dialog"], [class*="banner"], [class*="overlay"]') || el;
  }

  function isProtected(el) {
    if (!Array.isArray(protectedSelectors) || protectedSelectors.length === 0) return false;
    var container = findContainer(el);
    for (var i = 0; i < protectedSelectors.length; i++) {
      var ps = protectedSelectors[i];
      if (!ps) continue;
      try {
        if (el.matches && el.matches(ps)) return true;
        if (el.closest && el.closest(ps)) return true;
        if (container && container.querySelector) {
          var inner = container.querySelector(ps);
          if (inner && isVisible(inner)) return true;
        }
      } catch (e) {}
    }
    return false;
  }

  function hasVisibleProtectedForm() {
    if (!Array.isArray(protectedSelectors) || protectedSelectors.length === 0) return false;
    for (var i = 0; i < protectedSelectors.length; i++) {
      var ps = protectedSelectors[i];
      if (!ps) continue;
      try {
        var found = document.querySelectorAll(ps);
        for (var j = 0; j < found.length; j++) {
          if (isVisible(found[j])) return true;
        }
      } catch (e) {}
    }
    return false;
  }

  function countVisibleOverlays() {
    var count = 0;
    var seen = [];
    var overlaySel = '[role="dialog"], [aria-modal="true"]';
    try {
      var dialogs = document.querySelectorAll(overlaySel);
      for (var i = 0; i < dialogs.length; i++) {
        if (isVisible(dialogs[i]) && !isProtected(dialogs[i])) {
          seen.push(dialogs[i]);
          count++;
        }
      }
    } catch (e) {}
    if (Array.isArray(backdropSelectors)) {
      for (var b = 0; b < backdropSelectors.length; b++) {
        try {
          var bds = document.querySelectorAll(backdropSelectors[b]);
          for (var k = 0; k < bds.length; k++) {
            if (isVisible(bds[k]) && seen.indexOf(bds[k]) === -1 && !isProtected(bds[k])) {
              count++;
            }
          }
        } catch (e) {}
      }
    }
    return count;
  }

  var skippedProtected = 0;

  if (Array.isArray(closeSelectors)) {
    for (var i = 0; i < closeSelectors.length; i++) {
      var sel = closeSelectors[i];
      if (!sel) continue;
      try {
        var matches = document.querySelectorAll(sel);
        for (var j = 0; j < matches.length; j++) {
          var el = matches[j];
          if (!isVisible(el)) continue;
          if (isProtected(el)) {
            skippedProtected++;
            continue;
          }
          el.setAttribute('data-bs-overlay-target', marker);
          var rect = el.getBoundingClientRect();
          return {
            action: 'click',
            method: 'close_button',
            x: rect.left + rect.width * 0.5,
            y: rect.top + rect.height * 0.5,
            skippedProtected: skippedProtected,
            hasOverlay: true,
            overlayCount: Math.max(1, countVisibleOverlays())
          };
        }
      } catch (e) {}
    }
  }

  if (Array.isArray(closeTexts) && closeTexts.length > 0) {
    var containers = document.querySelectorAll('[role="dialog"], [aria-modal="true"], [class*="banner"], [class*="popup"], [class*="modal"]');
    for (var c = 0; c < containers.length; c++) {
      var box = containers[c];
      if (!isVisible(box)) continue;
      if (isProtected(box)) {
        skippedProtected++;
        continue;
      }
      var btns = box.querySelectorAll('button, [role="button"], a');
      for (var b = 0; b < btns.length; b++) {
        var btn = btns[b];
        if (!isVisible(btn)) continue;
        var label = String(btn.innerText || btn.textContent || btn.getAttribute('aria-label') || btn.getAttribute('title') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
        if (!label || label.length > 32) continue;
        for (var t = 0; t < closeTexts.length; t++) {
          var ct = String(closeTexts[t] || '').toLowerCase();
          if (ct && (label === ct || label.indexOf(ct) !== -1)) {
            btn.setAttribute('data-bs-overlay-target', marker);
            var brect = btn.getBoundingClientRect();
            return {
              action: 'click',
              method: 'close_text',
              x: brect.left + brect.width * 0.5,
              y: brect.top + brect.height * 0.5,
              skippedProtected: skippedProtected,
              hasOverlay: true,
              overlayCount: Math.max(1, countVisibleOverlays())
            };
          }
        }
      }
    }
  }

  var overlayCount = countVisibleOverlays();
  var protectedPresent = hasVisibleProtectedForm();
  if (overlayCount > 0 && !protectedPresent && Array.isArray(backdropSelectors)) {
    for (var bs = 0; bs < backdropSelectors.length; bs++) {
      try {
        var backdrops = document.querySelectorAll(backdropSelectors[bs]);
        for (var bi = 0; bi < backdrops.length; bi++) {
          var bd = backdrops[bi];
          if (!isVisible(bd) || isProtected(bd)) continue;
          var r = bd.getBoundingClientRect();
          if (r.width < 100 || r.height < 100) continue;
          var px = r.left + Math.min(12, r.width * 0.1);
          var py = r.top + Math.min(12, r.height * 0.1);
          var hit = document.elementFromPoint ? document.elementFromPoint(px, py) : bd;
          if (hit === bd || (bd.contains && bd.contains(hit))) {
            bd.setAttribute('data-bs-overlay-target', marker);
            return {
              action: 'backdrop',
              method: 'backdrop',
              x: px,
              y: py,
              skippedProtected: skippedProtected,
              hasOverlay: true,
              overlayCount: overlayCount
            };
          }
        }
      } catch (e) {}
    }
  }

  return {
    action: overlayCount > 0 && !protectedPresent ? 'escape' : 'none',
    skippedProtected: skippedProtected,
    hasOverlay: overlayCount > 0,
    overlayCount: overlayCount,
    protectedPresent: protectedPresent
  };
})
"""

_JS_CLICK_MARKER = """
(function(marker) {
  if (typeof document === 'undefined') return false;
  var el = document.querySelector('[data-bs-overlay-target="' + marker + '"]');
  if (!el) return false;
  el.removeAttribute('data-bs-overlay-target');
  if (typeof el.click === 'function') {
    el.click();
    return true;
  }
  return false;
})
"""

_JS_COUNT_OVERLAYS = """
(function(backdropSelectors, protectedSelectors) {
  if (typeof document === 'undefined' || !document.body) return 0;
  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    var style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (style && (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')) return false;
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }
  function isProtected(el) {
    if (!Array.isArray(protectedSelectors) || protectedSelectors.length === 0) return false;
    for (var i = 0; i < protectedSelectors.length; i++) {
      var ps = protectedSelectors[i];
      if (!ps) continue;
      try {
        if (el.matches && el.matches(ps)) return true;
        if (el.querySelector && isVisible(el.querySelector(ps))) return true;
      } catch (e) {}
    }
    return false;
  }
  var count = 0;
  var dialogs = document.querySelectorAll('[role="dialog"], [aria-modal="true"]');
  for (var i = 0; i < dialogs.length; i++) {
    if (isVisible(dialogs[i]) && !isProtected(dialogs[i])) count++;
  }
  if (Array.isArray(backdropSelectors)) {
    for (var b = 0; b < backdropSelectors.length; b++) {
      try {
        var bds = document.querySelectorAll(backdropSelectors[b]);
        for (var k = 0; k < bds.length; k++) {
          if (isVisible(bds[k]) && !isProtected(bds[k])) count++;
        }
      } catch (e) {}
    }
  }
  return count;
})
"""


class OverlayPolicy(BaseModel):
    """Декларативная политика безопасного закрытия фоновых оверлеев.

    Attributes:
        close_selectors: CSS-селекторы кнопок закрытия промо-баннеров и модалок.
        close_texts: Тексты/aria-label кнопок закрытия или отказа внутри диалогов.
        backdrop_selectors: Селекторы подложек (backdrop), клик по которым закрывает диалог.
        protected_selectors: Селекторы целевых форм/элементов, которые нельзя закрывать.
        allow_escape: Отправлять ли клавишу Escape при наличии незащищённых диалогов.
        allow_backdrop_click: Разрешён ли клик по безопасному краю backdrop.
        use_native_click: Предпочитать ли физический/CDP клик по координатам вместо DOM ``click()``.
        max_rounds: Максимальное число последовательных закрытий за один вызов.
        settle_delay: Пауза в секундах после закрытия оверлея.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    close_selectors: tuple[str, ...] = DEFAULT_OVERLAY_CLOSE_SELECTORS
    close_texts: tuple[str, ...] = DEFAULT_OVERLAY_CLOSE_TEXTS
    backdrop_selectors: tuple[str, ...] = DEFAULT_BACKDROP_SELECTORS
    protected_selectors: tuple[str, ...] = ()
    allow_escape: bool = True
    allow_backdrop_click: bool = True
    use_native_click: bool = True
    max_rounds: int = Field(default=2, ge=1, le=10)
    settle_delay: float = Field(default=0.2, ge=0.0, le=5.0)


class OverlayDismissResult(BaseModel):
    """Результат работы механизма закрытия фоновых оверлеев."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dismissed: bool
    closed_count: int = 0
    methods: tuple[str, ...] = ()
    skipped_protected: int = 0
    elapsed_ms: float = 0.0

    def __bool__(self) -> bool:
        """Позволяет использовать результат в булевых выражениях."""
        return self.dismissed


def _normalize_tuple(
    values: Sequence[str] | str | None, default: tuple[str, ...]
) -> tuple[str, ...]:
    """Нормализует последовательность селекторов в кортеж непустых строк."""
    if values is None:
        return default
    if isinstance(values, str):
        stripped = values.strip()
        return (stripped,) if stripped else ()
    return tuple(v.strip() for v in values if isinstance(v, str) and v.strip())


async def _eval_script(tab: Any, script: str, timeout: float) -> Any:
    """Безопасно выполняет JS-скрипт на вкладке."""
    evaluate = getattr(tab, "evaluate", None)
    if not callable(evaluate):
        return None
    res = evaluate(script)
    if inspect.isawaitable(res):
        return await asyncio.wait_for(res, timeout=timeout)
    return res


async def _press_escape(tab: Any) -> bool:
    """Отправляет нажатие клавиши Escape в Playwright Page или nodriver Tab."""
    try:
        if _is_playwright(tab) and hasattr(tab, "keyboard"):
            await tab.keyboard.press("Escape")
            return True
        if _is_nodriver(tab) and hasattr(tab, "send"):
            from nodriver.cdp import input_ as cdp_input

            await tab.send(
                cdp_input.dispatch_key_event(
                    type_="keyDown",
                    key="Escape",
                    code="Escape",
                    windows_virtual_key_code=27,
                )
            )
            await tab.send(
                cdp_input.dispatch_key_event(
                    type_="keyUp",
                    key="Escape",
                    code="Escape",
                    windows_virtual_key_code=27,
                )
            )
            return True
        keyboard = getattr(tab, "keyboard", None)
        if keyboard is not None and callable(getattr(keyboard, "press", None)):
            res = keyboard.press("Escape")
            if inspect.isawaitable(res):
                await res
            return True
    except Exception as exc:
        logger.debug("Не удалось отправить Escape для закрытия оверлея: %s", exc)
    return False


async def _clear_overlay_marker(tab: Any, marker: str, timeout: float) -> None:
    """Удаляет маркер цели с DOM-элемента после клика."""
    js = (
        "(function(marker) {"
        "  if (typeof document === 'undefined') return;"
        "  var nodes = document.querySelectorAll("
        "    '[data-bs-overlay-target=\"' + marker + '\"]');"
        "  for (var i = 0; i < nodes.length; i++) {"
        "    nodes[i].removeAttribute('data-bs-overlay-target');"
        "  }"
        "})"
        f"({json.dumps(marker)})"
    )
    try:
        await _eval_script(tab, js, timeout=timeout)
    except Exception as exc:
        logger.debug("Не удалось удалить маркер оверлея: %s", exc)


async def _click_target(
    tab: Any,
    *,
    x: float,
    y: float,
    marker: str,
    use_native_click: bool,
    timeout: float,
) -> bool:
    """Кликает по цели нативно по координатам, с fallback на DOM-клик."""
    if use_native_click and x > 0 and y > 0:
        try:
            await async_click(tab, x=round(x), y=round(y), timeout=timeout)
        except Exception as exc:
            logger.debug("Нативный клик по оверлею не удался, пробую DOM click: %s", exc)
        else:
            await _clear_overlay_marker(tab, marker, timeout)
            return True

    clicked = False
    try:
        js = f"({_JS_CLICK_MARKER})({json.dumps(marker)})"
        clicked = bool(await _eval_script(tab, js, timeout=timeout))
        return clicked
    except Exception as exc:
        logger.debug("DOM-клик по оверлею не удался: %s", exc)
        return False
    finally:
        if not clicked:
            await _clear_overlay_marker(tab, marker, timeout)


async def dismiss_overlays(
    tab: Any,
    policy: OverlayPolicy | None = None,
    *,
    protected_selectors: Sequence[str] | str | None = None,
    close_selectors: Sequence[str] | None = None,
    backdrop_selectors: Sequence[str] | None = None,
    allow_escape: bool | None = None,
    allow_backdrop_click: bool | None = None,
    max_rounds: int | None = None,
    timeout: float = 5.0,
) -> OverlayDismissResult:
    """Безопасно закрывает мешающие фоновые оверлеи и промо-диалоги.

    Использует декларативную :class:`OverlayPolicy`: сначала ищет кнопки закрытия
    по селекторам и тексту, затем при отсутствии защищённых целевых форм может
    использовать клик по безопасному краю backdrop или клавишу ``Escape``.

    Args:
        tab: Вкладка браузера (nodriver Tab или Playwright Page) с методом ``evaluate``.
        policy: Декларативная политика закрытия оверлеев.
        protected_selectors: Переопределение ``policy.protected_selectors``.
        close_selectors: Переопределение ``policy.close_selectors``.
        backdrop_selectors: Переопределение ``policy.backdrop_selectors``.
        allow_escape: Переопределение ``policy.allow_escape``.
        allow_backdrop_click: Переопределение ``policy.allow_backdrop_click``.
        max_rounds: Переопределение ``policy.max_rounds``.
        timeout: Таймаут на каждую операцию JS/клика в секундах.

    Returns:
        :class:`OverlayDismissResult` со статистикой закрытых оверлеев.
    """
    started_at = time.monotonic()
    if tab is None or not callable(getattr(tab, "evaluate", None)):
        return OverlayDismissResult(dismissed=False, elapsed_ms=0.0)

    base = policy or OverlayPolicy()
    eff_protected = _normalize_tuple(protected_selectors, base.protected_selectors)
    eff_close = _normalize_tuple(close_selectors, base.close_selectors)
    eff_backdrop = _normalize_tuple(backdrop_selectors, base.backdrop_selectors)
    eff_escape = base.allow_escape if allow_escape is None else allow_escape
    eff_backdrop_click = (
        base.allow_backdrop_click if allow_backdrop_click is None else allow_backdrop_click
    )
    eff_rounds = base.max_rounds if max_rounds is None else max(1, int(max_rounds))

    methods_used: list[str] = []
    skipped_protected = 0

    for _ in range(eff_rounds):
        marker = uuid.uuid4().hex
        probe_js = (
            f"({_JS_FIND_OVERLAY_TARGET})("
            f"{json.dumps(list(eff_close))}, "
            f"{json.dumps(list(base.close_texts))}, "
            f"{json.dumps(list(eff_backdrop))}, "
            f"{json.dumps(list(eff_protected))}, "
            f"{json.dumps(marker)})"
        )
        try:
            probe = await _eval_script(tab, probe_js, timeout=timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Ошибка поиска оверлеев: %s", exc)
            break

        if not isinstance(probe, dict):
            break

        skipped_protected += int(probe.get("skippedProtected") or 0)
        action = str(probe.get("action") or "none")

        if action == "none":
            break

        closed_this_round = False
        method = str(probe.get("method") or action)

        if action == "click" or (action == "backdrop" and eff_backdrop_click):
            closed_this_round = await _click_target(
                tab,
                x=float(probe.get("x") or 0.0),
                y=float(probe.get("y") or 0.0),
                marker=marker,
                use_native_click=base.use_native_click,
                timeout=timeout,
            )
        elif action in {"escape", "backdrop"} and eff_escape:
            before_count = int(probe.get("overlayCount") or 0)
            if await _press_escape(tab):
                if base.settle_delay > 0:
                    await asyncio.sleep(base.settle_delay)
                count_js = (
                    f"({_JS_COUNT_OVERLAYS})("
                    f"{json.dumps(list(eff_backdrop))}, "
                    f"{json.dumps(list(eff_protected))})"
                )
                try:
                    after_count = await _eval_script(tab, count_js, timeout=timeout)
                    closed_this_round = isinstance(after_count, int) and after_count < before_count
                except Exception:
                    closed_this_round = False
                method = "escape"

        if not closed_this_round:
            break

        methods_used.append(method)
        if base.settle_delay > 0 and method != "escape":
            await asyncio.sleep(base.settle_delay)

    return OverlayDismissResult(
        dismissed=bool(methods_used),
        closed_count=len(methods_used),
        methods=tuple(methods_used),
        skipped_protected=skipped_protected,
        elapsed_ms=round((time.monotonic() - started_at) * 1000.0, 2),
    )


async_dismiss_overlays = dismiss_overlays
"""Алиас :func:`dismiss_overlays`."""

__all__ = [
    "DEFAULT_BACKDROP_SELECTORS",
    "DEFAULT_OVERLAY_CLOSE_SELECTORS",
    "DEFAULT_OVERLAY_CLOSE_TEXTS",
    "OverlayDismissResult",
    "OverlayPolicy",
    "async_dismiss_overlays",
    "dismiss_overlays",
]
