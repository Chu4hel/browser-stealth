"""JS-инструментарий быстрого наблюдения за изменениями страницы.

Скрипты ставят на страницу лёгкий наблюдатель: ``MutationObserver`` на весь
документ плюс покадровую выборку компактного отпечатка через
``requestAnimationFrame``. Каждое событие пишется в журнал с меткой
``performance.now``, поэтому отклик длиной 250–300 мс не теряется между
опросами из Python.

Скрипты не зависят от backend: их выполняет любой ``evaluate``, принимающий
строку (Playwright, nodriver, Selenium через execute_script).
"""

from __future__ import annotations

_JS_CHANGE_WATCH = r"""
function(options) {
  var opts = options || {};
  var selectors = Array.isArray(opts.selectors) ? opts.selectors : [];
  var textLimit = typeof opts.textLimit === 'number' && opts.textLimit > 0 ? opts.textLimit : 4000;
  var maxEvents = typeof opts.maxEvents === 'number' && opts.maxEvents > 0 ? opts.maxEvents : 400;
  var sampleInterval = typeof opts.sampleInterval === 'number' && opts.sampleInterval >= 0
    ? opts.sampleInterval : 50;
  var token = opts.token === undefined || opts.token === null ? '' : String(opts.token);
  var WATCH_ATTR = '__browserStealthChangeWatch';
  var WATCHES_ATTR = '__browserStealthChangeWatches';
  var win = typeof window !== 'undefined' ? window
    : (typeof globalThis !== 'undefined' ? globalThis : null);
  if (!win) return {ok: false, reason: 'no-window'};
  var doc = typeof document !== 'undefined' ? document : null;
  if (!doc) return {ok: false, reason: 'no-document'};

  var registry = win[WATCHES_ATTR];
  if (!registry || typeof registry !== 'object') {
    registry = {};
    win[WATCHES_ATTR] = registry;
  }
  try {
    // Снимаем только собственный предыдущий наблюдатель того же токена,
    // не затрагивая параллельные change() на этой же вкладке.
    var previous = token ? registry[token] : win[WATCH_ATTR];
    if (previous && typeof previous.stop === 'function') previous.stop();
  } catch (e) {}

  var now = function() {
    if (typeof performance !== 'undefined' && performance &&
        typeof performance.now === 'function') return performance.now();
    return Date.now();
  };

  var events = [];
  var frames = 0;
  var dropped = 0;
  var lastEventAt = 0;
  var timerId = null;
  var observer = null;

  function textOf(el) {
    if (!el) return '';
    var value = '';
    try { value = el.innerText; } catch (e) { value = ''; }
    if (typeof value !== 'string' || value === '') {
      try { value = el.textContent || ''; } catch (e) { value = ''; }
    }
    return String(value).replace(/\s+/g, ' ').trim();
  }

  function classList(el) {
    var raw = '';
    try {
      if (el && typeof el.className === 'string') raw = el.className;
      else if (el && typeof el.getAttribute === 'function') raw = el.getAttribute('class') || '';
    } catch (e) { raw = ''; }
    return String(raw).split(/\s+/).filter(Boolean).sort();
  }

  function isVisible(el) {
    if (!el) return false;
    try {
      if (el.hidden) return false;
    } catch (e) {}
    try {
      if (typeof el.getBoundingClientRect === 'function') {
        var rect = el.getBoundingClientRect();
        if (rect && (rect.width > 0 || rect.height > 0)) return true;
      }
    } catch (e) {}
    try {
      if (typeof el.offsetWidth === 'number' && el.offsetWidth > 0) return true;
      if (typeof el.offsetHeight === 'number' && el.offsetHeight > 0) return true;
      if (el.offsetParent) return true;
    } catch (e) {}
    return false;
  }

  function scrollPosition() {
    var x = 0;
    var y = 0;
    try { x = Number(win.scrollX || win.pageXOffset || 0); } catch (e) {}
    try { y = Number(win.scrollY || win.pageYOffset || 0); } catch (e) {}
    return [x || 0, y || 0];
  }

  function url() {
    try { return String(doc.location ? doc.location.href : ''); } catch (e) { return ''; }
  }

  function find(sel) {
    try { return doc.querySelector(sel); } catch (e) { return null; }
  }

  function controlsState() {
    var state = {};
    for (var i = 0; i < selectors.length; i++) {
      var sel = selectors[i];
      if (!sel) continue;
      var el = find(sel);
      if (!el) { state[sel] = null; continue; }
      state[sel] = {
        classes: classList(el),
        text: textOf(el).slice(0, 200),
        visible: isVisible(el),
        disabled: Boolean(el.disabled),
        value: el.value === undefined || el.value === null ? '' : String(el.value)
      };
    }
    return state;
  }

  function fingerprint() {
    var body = doc.body;
    var nodes = 0;
    try { nodes = body ? body.getElementsByTagName('*').length : 0; } catch (e) { nodes = 0; }
    return {
      url: url(),
      title: String(doc.title || ''),
      readyState: String(doc.readyState || ''),
      text: (body ? textOf(body) : '').slice(0, textLimit),
      nodes: nodes,
      bodyClasses: classList(body),
      scroll: scrollPosition(),
      controls: controlsState()
    };
  }

  function digest() {
    var controls = {};
    for (var i = 0; i < selectors.length; i++) {
      var sel = selectors[i];
      if (!sel) continue;
      var el = find(sel);
      controls[sel] = el ? classList(el).join('.') + '|' + (isVisible(el) ? '1' : '0') : null;
    }
    return JSON.stringify({
      url: url(),
      title: String(doc.title || ''),
      readyState: String(doc.readyState || ''),
      scroll: scrollPosition(),
      controls: controls
    });
  }

  function changedKeys(previous, current) {
    var keys = [];
    try {
      var before = JSON.parse(previous) || {};
      var after = JSON.parse(current) || {};
      for (var key in after) {
        if (JSON.stringify(before[key]) !== JSON.stringify(after[key])) keys.push(key);
      }
      for (var old in before) {
        if (!(old in after)) keys.push(old);
      }
    } catch (e) {}
    return keys.join(',');
  }

  function describe(el) {
    if (!el) return '';
    if (el.nodeType !== 1) {
      if (el.parentElement) return describe(el.parentElement) + ' > #text';
      return '#text';
    }
    var parts = [];
    var current = el;
    var depth = 0;
    while (current && current.nodeType === 1 && depth < 3) {
      var tag = String(current.tagName || '').toLowerCase();
      if (!tag) break;
      var id = current.id ? '#' + String(current.id) : '';
      if (id) { parts.unshift(tag + id); break; }
      var classes = classList(current);
      parts.unshift(tag + (classes.length ? '.' + classes[0] : ''));
      current = current.parentElement;
      depth += 1;
    }
    return parts.join(' > ');
  }

  function push(event) {
    lastEventAt = event.at;
    if (events.length >= maxEvents) { dropped += 1; return; }
    events.push(event);
  }

  function attributeValue(node, name) {
    try {
      if (node && typeof node.getAttribute === 'function') {
        var value = node.getAttribute(name);
        return value === null || value === undefined ? '' : String(value);
      }
    } catch (e) {}
    return '';
  }

  function onMutations(records) {
    var at = now();
    for (var i = 0; i < records.length; i++) {
      var record = records[i];
      if (!record) continue;
      var target = record.target || null;
      if (record.type === 'attributes') {
        var name = String(record.attributeName || '');
        if (!name) continue;
        var from = record.oldValue === null || record.oldValue === undefined
          ? '' : String(record.oldValue);
        var to = attributeValue(target, name);
        for (var j = i + 1; j < records.length; j++) {
          var next = records[j];
          if (!next || next.type !== 'attributes' || next.target !== target) continue;
          if (String(next.attributeName || '') !== name) continue;
          if (next.oldValue !== null && next.oldValue !== undefined) to = String(next.oldValue);
          break;
        }
        push({kind: 'attr', at: at, target: describe(target), name: name, from: from, to: to});
      } else if (record.type === 'characterData') {
        var data = '';
        try { data = String(target && target.data !== undefined ? target.data : ''); } catch (e) {}
        push({
          kind: 'text', at: at, target: describe(target), name: '#text',
          from: record.oldValue === null || record.oldValue === undefined
            ? '' : String(record.oldValue),
          to: data
        });
      } else {
        var added = record.addedNodes ? record.addedNodes.length : 0;
        var removed = record.removedNodes ? record.removedNodes.length : 0;
        if (added === 0 && removed === 0) continue;
        var summary = '';
        try {
          var first = added > 0 ? record.addedNodes[0] : record.removedNodes[0];
          summary = first && first.nodeType === 1 ? describe(first) : '#text';
        } catch (e) { summary = ''; }
        push({
          kind: 'childList', at: at, target: describe(target), name: summary,
          from: '', to: '', added: added, removed: removed
        });
      }
    }
  }

  if (typeof MutationObserver === 'function') {
    try {
      observer = new MutationObserver(onMutations);
      observer.observe(doc, {
        subtree: true,
        childList: true,
        attributes: true,
        attributeOldValue: true,
        characterData: true,
        characterDataOldValue: true
      });
    } catch (e) { observer = null; }
  }

  var initial = null;
  try { initial = fingerprint(); } catch (e) { initial = null; }
  events.length = 0;
  dropped = 0;
  lastEventAt = 0;

  var lastDigest = null;
  try { lastDigest = digest(); } catch (e) { lastDigest = null; }

  var lastSampleAt = -Infinity;

  function sample() {
    // Дорогой digest с getBoundingClientRect выполняется не на каждом rAF,
    // а не чаще раза в sampleInterval мс; мутации всё равно ловит MutationObserver.
    var sampleTime = now();
    if (sampleTime - lastSampleAt < sampleInterval) return;
    lastSampleAt = sampleTime;
    var current = null;
    try { current = digest(); } catch (e) { return; }
    if (lastDigest !== null && current !== lastDigest) {
      push({kind: 'frame', at: sampleTime, target: '', name: changedKeys(lastDigest, current), from: '', to: ''});
    }
    lastDigest = current;
  }

  function schedule() {
    if (typeof requestAnimationFrame === 'function') {
      timerId = requestAnimationFrame(loop);
      return;
    }
    timerId = setTimeout(loop, 16);
  }

  function loop() {
    frames += 1;
    try { sample(); } catch (e) {}
    schedule();
  }

  schedule();

  var controller = {
    token: token,
    state: function() {
      return {
        ok: true,
        events: events,
        frames: frames,
        dropped: dropped,
        lastEventAt: lastEventAt,
        now: now(),
        observer: observer !== null
      };
    },
    snapshot: function() {
      try { return fingerprint(); } catch (e) { return null; }
    },
    stop: function() {
      try { if (observer) observer.disconnect(); } catch (e) {}
      try {
        if (timerId !== null) {
          if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(timerId);
          if (typeof clearTimeout === 'function') clearTimeout(timerId);
        }
      } catch (e) {}
      timerId = null;
      try {
        if (registry && registry[token] === controller) delete registry[token];
        if (win[WATCH_ATTR] === controller) delete win[WATCH_ATTR];
      } catch (e) {}
      return true;
    }
  };
  registry[token] = controller;
  win[WATCH_ATTR] = controller;
  try {
    if (!doc.__browserStealthChangeTokens || typeof doc.__browserStealthChangeTokens !== 'object') {
      doc.__browserStealthChangeTokens = {};
    }
    doc.__browserStealthChangeTokens[token] = true;
  } catch (e) {}

  return {ok: true, initial: initial, selectors: selectors, t0: now(), observer: observer !== null, token: token};
}
"""

"""Установка наблюдателя: ``(function(options) {...})``.

Принимает ``options`` с ключами ``selectors`` (список CSS-селекторов для
отслеживания состояния), ``textLimit``, ``maxEvents``, ``token`` и
``sampleInterval``. Возвращает ``{"ok": true, "initial": <отпечаток>,
"selectors": [...], "t0": <мс>, "token": <токен>}``.
"""

_JS_CHANGE_STATE = r"""
function(args) {
  var win = typeof window !== 'undefined' ? window
    : (typeof globalThis !== 'undefined' ? globalThis : null);
  if (!win) return null;
  var token = args && args.token !== undefined && args.token !== null ? String(args.token) : '';
  var registry = win['__browserStealthChangeWatches'];
  var watch = null;
  if (token) {
    if (registry && typeof registry === 'object') watch = registry[token] || null;
  } else {
    watch = win['__browserStealthChangeWatch'];
  }
  if (!watch || typeof watch.state !== 'function') {
    var known = token && typeof document !== 'undefined' && document &&
      document.__browserStealthChangeTokens &&
      document.__browserStealthChangeTokens[token];
    if (known) {
      return {
        ok: false, reason: 'stopped', events: [], frames: 0, dropped: 0,
        lastEventAt: 0, now: 0, observer: false
      };
    }
    return null;
  }
  try { return watch.state(); } catch (e) { return null; }
}
"""

"""Чтение журнала событий: ``(function() {...})``.

Возвращает ``None``, если наблюдатель не установлен (например, документ
заменён навигацией). Для явного токена снятый в том же документе наблюдатель
возвращает ``{"ok": false, "reason": "stopped"}``, чтобы не путать его с
навигацией.
"""

_JS_CHANGE_SNAPSHOT = r"""
function(args) {
  var win = typeof window !== 'undefined' ? window
    : (typeof globalThis !== 'undefined' ? globalThis : null);
  if (!win) return null;
  var token = args && args.token !== undefined && args.token !== null ? String(args.token) : '';
  var registry = win['__browserStealthChangeWatches'];
  var watch = null;
  if (token) {
    if (registry && typeof registry === 'object') watch = registry[token] || null;
  } else {
    watch = win['__browserStealthChangeWatch'];
  }
  if (!watch || typeof watch.snapshot !== 'function') return null;
  try { return {ok: true, fingerprint: watch.snapshot()}; } catch (e) { return null; }
}
"""

"""Итоговый отпечаток страницы: ``(function() {...})``. ``None`` — наблюдателя нет."""
_JS_CHANGE_PROBE = r"""
function() {
  try {
    return {
      ok: true,
      url: typeof location !== 'undefined' ? String(location.href) : '',
      title: typeof document !== 'undefined' ? String(document.title || '') : '',
      readyState: typeof document !== 'undefined' ? String(document.readyState || '') : ''
    };
  } catch (e) { return {ok: false}; }
}
"""

"""Дешёвая проба документа после возможной навигации: ``(function() {...})``."""

_JS_CHANGE_STOP = r"""
function(args) {
  var win = typeof window !== 'undefined' ? window
    : (typeof globalThis !== 'undefined' ? globalThis : null);
  if (!win) return false;
  var token = args && args.token !== undefined && args.token !== null ? String(args.token) : '';
  var registry = win['__browserStealthChangeWatches'];
  var watch = null;
  if (token) {
    if (registry && typeof registry === 'object') watch = registry[token] || null;
  } else {
    watch = win['__browserStealthChangeWatch'];
  }
  if (!watch || typeof watch.stop !== 'function') return false;
  try { watch.stop(); return true; } catch (e) { return false; }
}
"""

"""Снятие наблюдателя: ``(function() {...})``. ``False`` — уже нечего снимать.
С явным токеном снимается только наблюдатель этой сессии."""

__all__ = [
    "_JS_CHANGE_PROBE",
    "_JS_CHANGE_SNAPSHOT",
    "_JS_CHANGE_STATE",
    "_JS_CHANGE_STOP",
    "_JS_CHANGE_WATCH",
]
