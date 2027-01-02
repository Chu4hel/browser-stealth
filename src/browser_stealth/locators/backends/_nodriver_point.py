"""Helper-функции и JS-скрипты для vision-точек nodriver-адаптера локаторов."""

from __future__ import annotations

import json
from typing import Any

from browser_stealth.locators.backends._js import build_probe_script
from browser_stealth.locators.backends.protocol import TopLevelPoint
from browser_stealth.locators.models import LocatorState


def _is_point_handle(handle: Any) -> bool:
    """Проверяет, является ли handle координатной точкой vision-цели."""
    return isinstance(handle, dict) and handle.get("kind") == "point"


def _point_coords(handle: dict[str, Any]) -> tuple[float, float]:
    """Извлекает координаты точки из handle (поддерживает вложенный и плоский формат)."""
    nested = handle.get("point")
    if isinstance(nested, dict):
        return float(nested.get("x", 0.0)), float(nested.get("y", 0.0))
    return float(handle.get("x", 0.0)), float(handle.get("y", 0.0))


def _point_target_expr(handle: dict[str, Any]) -> str:
    """Строит JS-выражение для получения элемента, сохранённого для vision-точки."""
    token = handle.get("token")
    if isinstance(token, str) and token:
        return f"((window.__bsVisionTargets || {{}})[{json.dumps(token)}] || null)"
    x, y = _point_coords(handle)
    return f"document.elementFromPoint({x}, {y})"


def _build_handle_probe_script(handle: dict[str, Any]) -> str:
    """Строит JS-скрипт повторного поиска элемента по сохранённому дескриптору handle."""
    return build_probe_script(
        kind=handle["kind"],
        selector=handle.get("selector"),
        xpath=handle.get("xpath"),
        test_id=handle.get("test_id"),
        role=handle.get("role"),
        name=handle.get("name"),
        text=handle.get("text"),
        exact=bool(handle.get("exact", False)),
        scope=handle.get("scope"),
        shadow=bool(handle.get("shadow", False)),
        expected_state=str(handle.get("expected_state", "attached")),
        return_element=True,
        select_index=int(handle.get("index", 0)),
    )


def build_point_state_script(handle: dict[str, Any]) -> str:
    """Строит JS-скрипт перепроверки состояния vision-точки nodriver.

    Args:
        handle: Дескриптор vision-точки с сохранённым токеном или координатами.

    Returns:
        Текст JS-скрипта для выполнения в вкладке nodriver.
    """
    return f"""(() => {{
                  const el = {_point_target_expr(handle)};
                  if (!el || !el.isConnected) return null;
                  const style = window.getComputedStyle(el);
                  const visible = Boolean(
                    style && style.display !== 'none' && style.visibility !== 'hidden'
                    && parseFloat(style.opacity || '1') > 0
                    && el.getBoundingClientRect().width > 0
                    && el.getBoundingClientRect().height > 0
                  );
                  const enabled = Boolean(!el.disabled && el.getAttribute('aria-disabled') !== 'true');
                  const tag = (el.tagName || 'element').toLowerCase();
                  return {{
                    kind: tag === 'input' || tag === 'select' || tag === 'textarea' ? tag : 'element',
                    attached: true,
                    visible,
                    enabled,
                    editable: Boolean(
                      (tag === 'textarea' || tag === 'input' || tag === 'select')
                      && !el.readOnly && enabled
                    ) || Boolean(el.isContentEditable && enabled),
                  }};
                }})()"""


def build_hit_test_script(point: TopLevelPoint, target_expr: str) -> str:
    """Строит JS-скрипт hit-test в точке для nodriver Tab.

    Args:
        point: Точка в координатах top-level viewport.
        target_expr: JS-выражение, возвращающее ожидаемый элемент.

    Returns:
        Текст JS-скрипта hit-test.
    """
    return f"""(() => {{
              const x = {point.x};
              const y = {point.y};
              const vw = window.innerWidth || document.documentElement.clientWidth || 0;
              const vh = window.innerHeight || document.documentElement.clientHeight || 0;
              if (x < 0 || y < 0 || x >= vw || y >= vh) return {{ status: 'outside_viewport', top_element: null }};
              const top = document.elementFromPoint(x, y);
              if (!top) return {{ status: 'no_hit', top_element: null }};
              const target = {target_expr};
              const desc = (top.tagName || 'unknown').toLowerCase() + (top.id ? '#' + top.id : '');
              if (!target || top === target) return {{ status: 'target', top_element: desc }};
              let cur = top;
              while (cur) {{
                if (cur === target) return {{ status: 'descendant', top_element: desc }};
                cur = cur.parentNode || cur.host || null;
              }}
              return {{ status: 'overlay', top_element: desc }};
            }})()"""


def build_elements_from_point_script(point: TopLevelPoint, expected_state: LocatorState) -> str:
    """Строит JS-скрипт поиска элемента по top-level координатам.

    Args:
        point: Точка в координатах top-level viewport.
        expected_state: Ожидаемое состояние искомого элемента.

    Returns:
        Текст JS-скрипта поиска элемента по координатам.
    """
    return f"""(() => {{
              const stack = document.elementsFromPoint({point.x}, {point.y});
              if (!stack || !stack.length) return {{ count: 0, candidates: [], token: null }};
              const top = stack[0];
              const visible = Boolean(top && top.isConnected && top.getBoundingClientRect().width > 0);
              const enabled = Boolean(top && !top.disabled && top.getAttribute('aria-disabled') !== 'true');
              const ok = {json.dumps(expected_state)} === 'attached' ? Boolean(top && top.isConnected)
                       : {json.dumps(expected_state)} === 'visible' ? visible
                       : visible && enabled;
              if (!ok) return {{ count: 0, candidates: [], token: null }};
              const token = 'v' + Date.now().toString(36) + Math.random().toString(36).slice(2);
              window.__bsVisionTargets = window.__bsVisionTargets || {{}};
              window.__bsVisionTargets[token] = top;
              return {{
                count: 1,
                token,
                candidates: [{{ index: 0, kind: 'element', attached: true, visible, enabled, editable: false }}]
              }};
            }})()"""


__all__ = [
    "_build_handle_probe_script",
    "_is_point_handle",
    "_point_coords",
    "_point_target_expr",
    "build_elements_from_point_script",
    "build_hit_test_script",
    "build_point_state_script",
]
