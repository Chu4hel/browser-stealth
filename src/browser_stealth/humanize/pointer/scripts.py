"""JavaScript runtime виртуального курсора внутри страницы."""

from __future__ import annotations

import json
from typing import Literal

CursorAction = Literal["install", "move", "show", "hide", "remove"]

_JS_VIRTUAL_CURSOR = r"""
(function start(cfg) {
  if (window.top !== window) return 'frame';
  if (!document.documentElement) {
    document.addEventListener('DOMContentLoaded', function() { start(cfg); }, { once: true });
    return 'pending';
  }

  var token = cfg.token;
  var action = cfg.action;
  var state = cfg.state || {};
  var selector = '[data-bs-overlay="virtual-cursor"]';
  var controller = window.__browserStealthVirtualCursor;

  if (action === 'remove') {
    var rootsToRemove = document.querySelectorAll(selector);
    for (var r = 0; r < rootsToRemove.length; r++) {
      if (rootsToRemove[r].getAttribute('data-bs-token') === token && rootsToRemove[r].parentNode) {
        rootsToRemove[r].parentNode.removeChild(rootsToRemove[r]);
      }
    }
    if (controller && controller.token === token) delete window.__browserStealthVirtualCursor;
    return 'removed';
  }

  if (controller && controller.token !== token) return 'conflict';

  var svgNs = 'http://www.w3.org/2000/svg';
  var roots = document.querySelectorAll(selector);
  var root = roots.length ? roots[0] : null;

  if (root && root.getAttribute('data-bs-token') !== token) return 'conflict';

  function format(value) {
    return String(Math.round(Number(value) * 100) / 100);
  }

  function setPassive(element) {
    element.style.setProperty('pointer-events', 'none', 'important');
  }

  function createRoot() {
    var svg = document.createElementNS(svgNs, 'svg');
    svg.setAttribute('data-bs-overlay', 'virtual-cursor');
    svg.setAttribute('data-bs-token', token);
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('width', '32');
    svg.setAttribute('height', '40');
    svg.style.cssText = 'position:fixed;left:0;top:0;z-index:2147483647;overflow:visible;user-select:none;';
    setPassive(svg);

    var trail = document.createElementNS(svgNs, 'polyline');
    trail.setAttribute('fill', 'none');
    trail.setAttribute('stroke', '#ef4444');
    trail.setAttribute('stroke-width', '3');
    trail.setAttribute('stroke-linecap', 'round');
    trail.setAttribute('stroke-linejoin', 'round');
    trail.setAttribute('opacity', '0.45');
    setPassive(trail);

    var arrow = document.createElementNS(svgNs, 'path');
    arrow.setAttribute('d', 'M0 0 L0 28 L7 21 L12 34 L18 31 L13 19 L24 19 Z');
    arrow.setAttribute('fill', '#ffffff');
    arrow.setAttribute('stroke', '#111827');
    arrow.setAttribute('stroke-width', '1.5');
    arrow.setAttribute('stroke-linejoin', 'round');
    setPassive(arrow);

    svg.appendChild(trail);
    svg.appendChild(arrow);
    document.documentElement.appendChild(svg);
    return svg;
  }

  if (!controller) {
    controller = {
      token: token,
      x: Number(state.x),
      y: Number(state.y),
      visible: state.visible !== false,
      maxPoints: Number(state.trailLength) || 12,
      points: []
    };
    window.__browserStealthVirtualCursor = controller;
  }

  if (!root) root = createRoot();

  for (var d = 1; d < roots.length; d++) {
    if (roots[d].getAttribute('data-bs-token') === token && roots[d].parentNode) {
      roots[d].parentNode.removeChild(roots[d]);
    }
  }

  var trail = root.querySelector('polyline');
  var targetX = Number(state.x);
  var targetY = Number(state.y);

  if (action === 'install') {
    controller.x = targetX;
    controller.y = targetY;
    controller.visible = state.visible !== false;
    controller.maxPoints = Number(state.trailLength) || 12;
    controller.points = [{ x: targetX, y: targetY }];
  } else if (action === 'move') {
    if (controller.visible && (controller.x !== targetX || controller.y !== targetY)) {
      controller.points.push({ x: targetX, y: targetY });
      while (controller.points.length > controller.maxPoints) controller.points.shift();
    } else {
      controller.points = [{ x: targetX, y: targetY }];
    }
    controller.x = targetX;
    controller.y = targetY;
  } else if (action === 'show') {
    controller.x = targetX;
    controller.y = targetY;
    controller.visible = true;
    controller.points = [{ x: targetX, y: targetY }];
  } else if (action === 'hide') {
    controller.x = targetX;
    controller.y = targetY;
    controller.visible = false;
    controller.points = [{ x: targetX, y: targetY }];
  }

  if (trail) {
    var points = [];
    for (var p = 0; p < controller.points.length; p++) {
      points.push(format(controller.points[p].x) + ',' + format(controller.points[p].y));
    }
    trail.setAttribute('points', points.join(' '));
  }

  root.style.transform = 'translate3d(' + format(controller.x) + 'px,' + format(controller.y) + 'px,0)';
  root.style.visibility = controller.visible ? 'visible' : 'hidden';
  var statuses = { install: 'installed', move: 'moved', show: 'shown', hide: 'hidden' };
  return statuses[action];
})
"""


def build_virtual_cursor_script(
    *,
    token: str,
    action: CursorAction,
    x: float,
    y: float,
    visible: bool,
    trail_length: int,
) -> str:
    """Собирает самовыполняющийся скрипт виртуального курсора.

    Returns:
        JavaScript-выражение с JSON-конфигурацией и lifecycle-runtime.
    """
    config = {
        "token": token,
        "action": action,
        "state": {
            "x": x,
            "y": y,
            "visible": visible,
            "trailLength": trail_length,
        },
    }
    payload = json.dumps(config, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return f"({_JS_VIRTUAL_CURSOR})({payload})"


_JS_HIT_TEST = r"""
(function(cfg) {
  var targets = null;
  try {
    targets = document.querySelectorAll(cfg.selector);
  } catch (error) {
    return {status: 'target_not_found', reason: 'invalid_selector', top_element: null};
  }
  if (!targets || targets.length === 0) {
    return {status: 'target_not_found', reason: 'missing_target', top_element: null};
  }

  var x = Number(cfg.x);
  var y = Number(cfg.y);
  var viewportWidth = window.innerWidth || document.documentElement.clientWidth;
  var viewportHeight = window.innerHeight || document.documentElement.clientHeight;
  if (x < 0 || y < 0 || x >= viewportWidth || y >= viewportHeight) {
    return {status: 'outside_viewport', reason: 'outside_viewport', top_element: null};
  }

  var hit = document.elementFromPoint(x, y);
  if (!hit) {
    return {status: 'intercepted', reason: 'no_hit', top_element: null};
  }

  function isVisible(el) {
    if (!el || typeof el.getBoundingClientRect !== 'function') return false;
    var rect = el.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    var style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (style && (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')) {
      return false;
    }
    return true;
  }

  function describe(element) {
    var tag = String(element.tagName || element.nodeName || 'unknown').toLowerCase();
    var id = element.id ? '#' + String(element.id).slice(0, 80) : '';
    var classes = String(element.getAttribute('class') || '')
      .trim().split(/\s+/).filter(Boolean).slice(0, 3)
      .map(function(value) { return '.' + value.slice(0, 40); }).join('');
    return (tag + id + classes).slice(0, 200);
  }

  var topElement = describe(hit);
  for (var i = 0; i < targets.length; i++) {
    var target = targets[i];
    if (!isVisible(target)) continue;
    if (hit === target) {
      return {status: 'clicked', reason: 'target', top_element: topElement};
    }
    if (target.contains(hit)) {
      return {status: 'clicked', reason: 'descendant', top_element: topElement};
    }
  }
  return {status: 'intercepted', reason: 'overlay', top_element: topElement};
})
"""


def build_hit_test_script(*, selector: str, x: int, y: int) -> str:
    """Собирает JavaScript-проверку верхнего элемента в точке клика.

    Args:
        selector: CSS-селектор ожидаемого элемента.
        x: Координата X точки проверки во viewport.
        y: Координата Y точки проверки во viewport.

    Returns:
        Готовый JavaScript-вызов для выполнения в браузере.
    """
    config = {"selector": selector, "x": x, "y": y}
    payload = json.dumps(config, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return f"({_JS_HIT_TEST})({payload})"


__all__ = ["build_hit_test_script", "build_virtual_cursor_script"]
