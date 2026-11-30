"""Единый JS-контракт для probe, state, scope, shadow DOM и hit-test."""

from __future__ import annotations

import json

_SHARED_HELPERS_JS = r"""
const INTERACTIVE_ROLES = new Set([
  'button', 'link', 'textbox', 'checkbox', 'radio', 'switch',
  'tab', 'menuitem', 'option', 'combobox', 'searchbox', 'spinbutton', 'slider'
]);

const normalizeWS = (val) => (val || '').replace(/\s+/g, ' ').trim();

const isAttached = (el) => Boolean(el && el.isConnected);

const isVisible = (el) => {
  if (!el || !el.isConnected) return false;
  const style = window.getComputedStyle(el);
  if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
  if (parseFloat(style.opacity || '1') === 0) return false;
  const rects = el.getClientRects();
  if (!rects || rects.length === 0) return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
};

const isEnabled = (el) => {
  if (!el || !el.isConnected) return false;
  if ('disabled' in el && el.disabled) return false;
  if (el.getAttribute && el.getAttribute('aria-disabled') === 'true') return false;
  if (el.closest && el.closest('fieldset[disabled]')) {
    const fs = el.closest('fieldset[disabled]');
    const legend = fs.querySelector(':scope > legend');
    if (!legend || !legend.contains(el)) return false;
  }
  return true;
};

const isEditable = (el) => {
  if (!el || !el.isConnected) return false;
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'textarea' || tag === 'select') return !el.readOnly && isEnabled(el);
  if (tag === 'input') {
    const t = (el.type || 'text').toLowerCase();
    if (['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image', 'hidden'].includes(t)) {
      return false;
    }
    return !el.readOnly && isEnabled(el);
  }
  return Boolean(el.isContentEditable) && isEnabled(el);
};

const matchesState = (el, state) => {
  if (!isAttached(el)) return false;
  if (state === 'attached') return true;
  if (!isVisible(el)) return false;
  if (state === 'visible') return true;
  if (!isEnabled(el)) return false;
  if (state === 'enabled') return true;
  if (state === 'editable') return isEditable(el);
  return false;
};

const getRole = (el) => {
  const explicit = el.getAttribute && el.getAttribute('role');
  if (explicit) return explicit.trim().toLowerCase();
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'button') return 'button';
  if (tag === 'a' && el.hasAttribute('href')) return 'link';
  if (tag === 'select') return 'combobox';
  if (tag === 'textarea') return 'textbox';
  if (tag === 'summary') return 'button';
  if (tag === 'input') {
    const t = (el.type || 'text').toLowerCase();
    if (t === 'button' || t === 'submit' || t === 'reset') return 'button';
    if (t === 'checkbox') return 'checkbox';
    if (t === 'radio') return 'radio';
    if (t === 'search') return 'searchbox';
    if (t === 'number') return 'spinbutton';
    if (t === 'range') return 'slider';
    if (t !== 'hidden') return 'textbox';
  }
  return '';
};

const getCandidateKind = (el) => {
  const role = getRole(el);
  if (['button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'option', 'combobox'].includes(role)) {
    return role;
  }
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'select' || tag === 'textarea') return tag;
  if (isInteractive(el)) return 'interactive';
  return 'element';
};

const getAccessibleName = (el) => {
  const ariaLabel = el.getAttribute && el.getAttribute('aria-label');
  if (ariaLabel && ariaLabel.trim()) return normalizeWS(ariaLabel);
  const labelledBy = el.getAttribute && el.getAttribute('aria-labelledby');
  if (labelledBy) {
    const parts = labelledBy.trim().split(/\s+/)
      .map((id) => document.getElementById(id))
      .filter(Boolean)
      .map((node) => normalizeWS(node.innerText || node.textContent || ''));
    if (parts.length) return normalizeWS(parts.join(' '));
  }
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select') {
    if (el.id) {
      const label = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (label) return normalizeWS(label.innerText || label.textContent || '');
    }
    const parentLabel = el.closest && el.closest('label');
    if (parentLabel) return normalizeWS(parentLabel.innerText || parentLabel.textContent || '');
    const ph = el.getAttribute('placeholder');
    if (ph) return normalizeWS(ph);
    if (tag === 'input' && ['button', 'submit', 'reset'].includes((el.type || '').toLowerCase())) {
      return normalizeWS(el.value || '');
    }
  }
  const title = el.getAttribute && el.getAttribute('title');
  const txt = normalizeWS(el.innerText || el.textContent || '');
  return txt || normalizeWS(title || '');
};

const isInteractive = (el) => {
  if (!el || el.nodeType !== 1) return false;
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'button' || tag === 'select' || tag === 'textarea' || tag === 'summary') return true;
  if (tag === 'a' && el.hasAttribute('href')) return true;
  if (tag === 'input' && (el.type || '').toLowerCase() !== 'hidden') return true;
  if (el.isContentEditable) return true;
  const ti = el.getAttribute && el.getAttribute('tabindex');
  if (ti !== null && ti !== '' && !Number.isNaN(Number(ti)) && Number(ti) >= 0) return true;
  const role = getRole(el);
  return INTERACTIVE_ROLES.has(role);
};

const collectElements = (root, shadow) => {
  const out = [];
  const walk = (node) => {
    if (!node) return;
    if (node.nodeType === 1) out.push(node);
    const children = node.children || [];
    for (let i = 0; i < children.length; i += 1) {
      walk(children[i]);
    }
    if (shadow && node.nodeType === 1 && node.shadowRoot) {
      walk(node.shadowRoot);
    }
  };
  walk(root);
  return out;
};

const queryCssAll = (root, selector, shadow) => {
  if (!shadow) {
    return Array.from(root.querySelectorAll(selector));
  }
  const results = [];
  const seen = new Set();
  const walkRoot = (r) => {
    try {
      for (const el of r.querySelectorAll(selector)) {
        if (!seen.has(el)) {
          seen.add(el);
          results.push(el);
        }
      }
    } catch (e) {
      throw e;
    }
    const all = r.querySelectorAll('*');
    for (const el of all) {
      if (el.shadowRoot) walkRoot(el.shadowRoot);
    }
  };
  walkRoot(root);
  return results;
};

const resolveScopeRoot = (scopeSelector, shadow) => {
  if (!scopeSelector) return { root: document, error: null };
  let matches = [];
  try {
    matches = queryCssAll(document, scopeSelector, shadow);
  } catch (e) {
    return { root: null, error: 'invalid_selector' };
  }
  if (matches.length === 0) return { root: null, error: 'scope_not_found' };
  if (matches.length > 1) return { root: null, error: 'scope_ambiguous', count: matches.length };
  return { root: matches[0], error: null };
};
"""


def build_probe_script(
    *,
    kind: str,
    selector: str | None,
    xpath: str | None,
    test_id: str | None,
    role: str | None,
    name: str | None,
    text: str | None,
    exact: bool,
    scope: str | None,
    shadow: bool,
    expected_state: str,
    return_element: bool = False,
    select_index: int | None = None,
) -> str:
    """Строит JS-скрипт подсчёта кандидатов и опционального возврата одного элемента.

    Args:
        kind: Тип стратегии поиска (``css``, ``xpath``, ``test_id``, ``role``, ``text``).
        selector: CSS-селектор.
        xpath: XPath-выражение.
        test_id: Значение ``data-testid``.
        role: ARIA-роль элемента.
        name: Доступное имя элемента.
        text: Текст элемента.
        exact: Точное совпадение текста.
        scope: CSS-селектор контейнера области поиска.
        shadow: Проникать ли в открытый Shadow DOM.
        expected_state: Ожидаемое состояние элемента.
        return_element: Возвращать ли найденный DOM-элемент.
        select_index: Индекс выбираемого кандидата при нескольких совпадениях.

    Returns:
        Строка с самовызывающимся JS-выражением (IIFE).
    """
    params = json.dumps(
        {
            "kind": kind,
            "selector": selector,
            "xpath": xpath,
            "test_id": test_id,
            "role": role,
            "name": name,
            "text": text,
            "exact": exact,
            "scope": scope,
            "shadow": shadow,
            "expected_state": expected_state,
            "return_element": return_element,
            "select_index": select_index,
        }
    )
    return (
        "(() => {\n"
        + _SHARED_HELPERS_JS
        + f"\nconst params = {params};\n"
        + r"""
const scopeRes = resolveScopeRoot(params.scope, params.shadow);
if (scopeRes.error) {
  return { error: scopeRes.error, count: scopeRes.count || 0, candidates: [] };
}
const root = scopeRes.root;
let rawMatches = [];

try {
  if (params.kind === 'css') {
    rawMatches = queryCssAll(root, params.selector, params.shadow);
  } else if (params.kind === 'xpath') {
    const contextNode = root === document ? document : root;
    const snap = document.evaluate(
      params.xpath,
      contextNode,
      null,
      XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,
      null
    );
    for (let i = 0; i < snap.snapshotLength; i += 1) {
      const node = snap.snapshotItem(i);
      if (node && node.nodeType === 1) rawMatches.push(node);
    }
  } else if (params.kind === 'test_id') {
    const tid = `[data-testid="${CSS.escape(params.test_id)}"]`;
    rawMatches = queryCssAll(root, tid, params.shadow);
  } else if (params.kind === 'role') {
    const all = collectElements(root, params.shadow);
    const wantedRole = params.role.trim().toLowerCase();
    const wantedName = params.name !== null ? normalizeWS(params.name) : null;
    rawMatches = all.filter((el) => {
      if (getRole(el) !== wantedRole) return false;
      if (wantedName !== null && getAccessibleName(el) !== wantedName) return false;
      if (params.text !== null) {
        const elText = normalizeWS(el.innerText || el.textContent || '');
        const wantedText = normalizeWS(params.text);
        if (params.exact ? elText !== wantedText : !elText.includes(wantedText)) return false;
      }
      return true;
    });
  } else if (params.kind === 'text') {
    const all = collectElements(root, params.shadow);
    const wantedText = normalizeWS(params.text);
    rawMatches = all.filter((el) => {
      const tag = (el.tagName || '').toLowerCase();
      if (tag === 'html' || tag === 'body' || tag === 'script' || tag === 'style') return false;
      const ownText = normalizeWS(el.innerText || el.textContent || '');
      const matchesOwn = params.exact ? ownText === wantedText : ownText.includes(wantedText);
      if (!matchesOwn) return false;
      // Предпочитаем наиболее специфичный узел, если ни один прямой потомок не совпадает точно так же
      const childMatches = Array.from(el.children || []).some((ch) => {
        const chText = normalizeWS(ch.innerText || ch.textContent || '');
        return params.exact ? chText === wantedText : chText.includes(wantedText);
      });
      return !childMatches;
    });
  } else if (params.kind === 'visible_candidate') {
    const all = collectElements(root, params.shadow);
    rawMatches = all.filter((el) => isInteractive(el));
  }
} catch (e) {
  return { error: 'invalid_selector', count: 0, candidates: [] };
}

const qualified = rawMatches.filter((el) => matchesState(el, params.expected_state));
const candidates = qualified.map((el, index) => ({
  index,
  kind: getCandidateKind(el),
  attached: isAttached(el),
  visible: isVisible(el),
  enabled: isEnabled(el),
  editable: isEditable(el),
}));

let element = null;
if (params.return_element && params.select_index !== null && params.select_index < qualified.length) {
  element = qualified[params.select_index];
}
return {
  error: null,
  count: qualified.length,
  candidates,
  element,
};
})()
"""
    )


def build_element_state_script() -> str:
    """Возвращает JS-функцию (el) => state DTO.

    Returns:
        Строка с JS-функцией, возвращающей словарь состояния элемента.
    """
    return (
        "(el) => {\n"
        + _SHARED_HELPERS_JS
        + r"""
return {
  index: 0,
  kind: getCandidateKind(el),
  attached: isAttached(el),
  visible: isVisible(el),
  enabled: isEnabled(el),
  editable: isEditable(el),
};
}"""
    )


def build_hit_test_at_point_script() -> str:
    """Возвращает JS-функцию ({x, y, target}) для hit-test в frame-local координатах.

    Returns:
        Строка с JS-функцией, выполняющей проверку ``elementFromPoint``.
    """
    return r"""({ x, y, target }) => {
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  if (x < 0 || y < 0 || x >= vw || y >= vh) {
    return { status: 'outside_viewport', top_element: null };
  }
  let top = document.elementFromPoint(x, y);
  while (top && top.shadowRoot && typeof top.shadowRoot.elementFromPoint === 'function') {
    const inner = top.shadowRoot.elementFromPoint(x, y);
    if (!inner || inner === top) break;
    top = inner;
  }
  if (!top) {
    return { status: 'no_hit', top_element: null };
  }
  const describe = (el) => {
    const tag = (el.tagName || 'unknown').toLowerCase();
    const id = el.id ? '#' + el.id : '';
    return tag + id;
  };
  if (!target) {
    return { status: 'target', top_element: describe(top) };
  }
  if (top === target) {
    return { status: 'target', top_element: describe(top) };
  }
  const containsDeep = (container, node) => {
    let cur = node;
    while (cur) {
      if (cur === container) return true;
      if (cur.parentNode) {
        cur = cur.parentNode;
      } else if (cur.host) {
        cur = cur.host;
      } else {
        break;
      }
    }
    return false;
  };
  if (containsDeep(target, top)) {
    return { status: 'descendant', top_element: describe(top) };
  }
  return { status: 'overlay', top_element: describe(top) };
}"""


__all__ = [
    "build_element_state_script",
    "build_hit_test_at_point_script",
    "build_probe_script",
]
