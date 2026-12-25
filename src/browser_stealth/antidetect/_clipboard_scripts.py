"""JS-скрипты изоляции буфера обмена (вынесены из clipboard.py)."""

INSTALL_CLIPBOARD_HOOK_JS = """
(() => {
    if (typeof window.__lastCopiedText === 'undefined') {
        window.__lastCopiedText = null;
    }
    if (!window.__clipboardHookInstalled) {
        window.__clipboardHookInstalled = true;

        const nativeAddEventListener = (() => {
            try {
                if (typeof EventTarget !== 'undefined' && EventTarget.prototype && EventTarget.prototype.addEventListener) {
                    return EventTarget.prototype.addEventListener;
                }
            } catch (err) {}
            try {
                if (typeof document !== 'undefined' && document && document.addEventListener) {
                    return document.addEventListener;
                }
            } catch (err) {}
            try {
                if (typeof window !== 'undefined' && window && window.addEventListener) {
                    return window.addEventListener;
                }
            } catch (err) {}
            return null;
        })();
        const nativeRemoveEventListener = (() => {
            try {
                if (typeof EventTarget !== 'undefined' && EventTarget.prototype && EventTarget.prototype.removeEventListener) {
                    return EventTarget.prototype.removeEventListener;
                }
            } catch (err) {}
            try {
                if (typeof document !== 'undefined' && document && document.removeEventListener) {
                    return document.removeEventListener;
                }
            } catch (err) {}
            try {
                if (typeof window !== 'undefined' && window && window.removeEventListener) {
                    return window.removeEventListener;
                }
            } catch (err) {}
            return null;
        })();
        const addEventListenerSafe = (target, type, listener, options) => {
            if (!target) return;
            try {
                if (nativeAddEventListener) {
                    nativeAddEventListener.call(target, type, listener, options);
                    return;
                }
            } catch (err) {}
            try {
                if (typeof target.addEventListener === 'function') {
                    target.addEventListener(type, listener, options);
                }
            } catch (err) {}
        };
        const removeEventListenerSafe = (target, type, listener, options) => {
            if (!target) return;
            try {
                if (nativeRemoveEventListener) {
                    nativeRemoveEventListener.call(target, type, listener, options);
                    return;
                }
            } catch (err) {}
            try {
                if (typeof target.removeEventListener === 'function') {
                    target.removeEventListener(type, listener, options);
                }
            } catch (err) {}
        };

        const __bsSystemCopyGrant = "__BS_SYSTEM_COPY_GRANT__";
        const nativeClipboard = (() => {
            try {
                return navigator.clipboard || null;
            } catch (err) {
                return null;
            }
        })();
        const nativeWriteText = (nativeClipboard && typeof nativeClipboard.writeText === 'function')
            ? nativeClipboard.writeText.bind(nativeClipboard)
            : null;
        function clearSelectionWithoutClipboard() {
            try {
                const el = document.activeElement;
                if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
                    // Вырезание допустимо только в редактируемом поле.
                    if (el.readOnly || el.disabled) return;
                    const start = el.selectionStart;
                    const end = el.selectionEnd;
                    if (typeof start === 'number' && typeof end === 'number' && end > start) {
                        if (typeof el.setRangeText === 'function') {
                            el.setRangeText('', start, end, 'end');
                        } else {
                            el.value = el.value.substring(0, start) + el.value.substring(end);
                        }
                        try {
                            el.dispatchEvent(new Event('input', { bubbles: true }));
                        } catch (err) {}
                        return;
                    }
                }
                if (window.getSelection) {
                    const sel = window.getSelection();
                    const node = sel && sel.anchorNode;
                    const anchorEl = node && (node.nodeType === 1 ? node : node.parentElement);
                    // Удаляем только выделение внутри contenteditable, не трогая обычный текст страницы.
                    if (anchorEl && anchorEl.isContentEditable && sel.rangeCount > 0 && sel.deleteFromDocument) {
                        sel.deleteFromDocument();
                    }
                }
            } catch (err) {}
        }

        function saveIsolatedText(text) {
            if (typeof text === 'string' && text.length > 0) {
                window.__lastCopiedText = text.trim();
                try {
                    if (window.top && window.top !== window) {
                        window.top.__lastCopiedText = window.__lastCopiedText;
                    }
                } catch (e) {}
                try {
                    if (window.parent && window.parent !== window) {
                        window.parent.__lastCopiedText = window.__lastCopiedText;
                    }
                } catch (e) {}
            }
            return window.__lastCopiedText;
        }

        function extractAndSaveCopiedText(e) {
            let text = '';
            try {
                const el = document.activeElement;
                if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
                    const start = el.selectionStart;
                    const end = el.selectionEnd;
                    if (typeof start === 'number' && typeof end === 'number' && end > start) {
                        text = el.value.substring(start, end);
                    } else if (el.value) {
                        text = el.value;
                    }
                }
            } catch (err) {}

            if (!text) {
                try {
                    if (window.getSelection) {
                        const sel = window.getSelection();
                        if (sel) text = sel.toString();
                    }
                } catch (err) {}
            }

            if (!text && e && e.clipboardData) {
                try {
                    text = e.clipboardData.getData('text/plain') || e.clipboardData.getData('text') || '';
                } catch (err) {}
            }

            return saveIsolatedText(text);
        }

        const virtualClipboard = {
            writeText: async (text) => {
                saveIsolatedText(String(text || ''));
                return Promise.resolve();
            },
            readText: async () => {
                return Promise.resolve(window.__lastCopiedText || '');
            },
            write: async (items) => {
                if (items && Array.isArray(items)) {
                    for (const item of items) {
                        if (item && item.types) {
                            for (const type of item.types) {
                                if (type === 'text/plain' || type === 'text') {
                                    try {
                                        const blob = await item.getType(type);
                                        const txt = await blob.text();
                                        saveIsolatedText(txt);
                                    } catch (e) {}
                                }
                            }
                        }
                    }
                }
                return Promise.resolve();
            },
            read: async () => {
                return Promise.resolve([]);
            }
        };
        try {
            virtualClipboard.writeText.__bsVirtualClipboard = true;
            virtualClipboard.write.__bsVirtualClipboard = true;
        } catch (err) {}

        try {
            if (typeof DataTransfer !== 'undefined' && DataTransfer.prototype) {
                const origSetData = DataTransfer.prototype.setData;
                DataTransfer.prototype.setData = function(format, data) {
                    const fmt = String(format).toLowerCase();
                    if (fmt === 'text/plain' || fmt === 'text') {
                        saveIsolatedText(String(data));
                        return;
                    }
                    return origSetData ? origSetData.call(this, format, data) : undefined;
                };
            }
        } catch (err) {}

        try {
            if (typeof Clipboard !== 'undefined' && Clipboard.prototype) {
                try {
                    Clipboard.prototype.writeText = virtualClipboard.writeText;
                    Clipboard.prototype.readText = virtualClipboard.readText;
                    Clipboard.prototype.write = virtualClipboard.write;
                    Clipboard.prototype.read = virtualClipboard.read;
                } catch (e) {}
            }
        } catch (err) {}

        try {
            if (navigator.clipboard) {
                try {
                    navigator.clipboard.writeText = virtualClipboard.writeText;
                    navigator.clipboard.readText = virtualClipboard.readText;
                    navigator.clipboard.write = virtualClipboard.write;
                    navigator.clipboard.read = virtualClipboard.read;
                } catch (e) {}
            }
            try {
                Object.defineProperty(navigator, 'clipboard', {
                    value: virtualClipboard,
                    configurable: true,
                    writable: true
                });
            } catch (e) {}
            try {
                if (typeof Navigator !== 'undefined' && Navigator.prototype) {
                    Object.defineProperty(Navigator.prototype, 'clipboard', {
                        get: () => virtualClipboard,
                        configurable: true,
                        enumerable: true
                    });
                }
            } catch (e) {}
        } catch (err) {}

        try {
            const patchExecCommand = (target) => {
                if (target && target.execCommand) {
                    const origExec = target.execCommand;
                    target.execCommand = function(cmd, ...args) {
                        const command = String(cmd).toLowerCase();
                        if (command === 'copy') {
                            extractAndSaveCopiedText();
                            return true;
                        }
                        if (command === 'cut') {
                            extractAndSaveCopiedText();
                            clearSelectionWithoutClipboard();
                            return true;
                        }
                        if (command === 'paste') {
                            return false;
                        }
                        return origExec ? origExec.apply(this, [cmd, ...args]) : false;
                    };
                }
            };
            if (typeof Document !== 'undefined' && Document.prototype) {
                patchExecCommand(Document.prototype);
            }
            if (typeof document !== 'undefined') {
                patchExecCommand(document);
            }
        } catch (err) {}

        const copyHandler = (e) => {
            try {
                extractAndSaveCopiedText(e);
                if (e.preventDefault) {
                    e.preventDefault();
                }
                if (e.clipboardData && e.clipboardData.clearData) {
                    try {
                        e.clipboardData.clearData();
                    } catch (err) {}
                }
                if (e.stopImmediatePropagation) {
                    e.stopImmediatePropagation();
                }
            } catch (err) {}
        };

        const cutHandler = (e) => {
            try {
                extractAndSaveCopiedText(e);
                if (e.preventDefault) {
                    e.preventDefault();
                }
                if (e.clipboardData && e.clipboardData.clearData) {
                    try {
                        e.clipboardData.clearData();
                    } catch (err) {}
                }
                if (e.stopImmediatePropagation) {
                    e.stopImmediatePropagation();
                }
                clearSelectionWithoutClipboard();
            } catch (err) {}
        };

        if (typeof document !== 'undefined' && document) {
            addEventListenerSafe(document, 'copy', copyHandler, true);
            addEventListenerSafe(document, 'cut', cutHandler, true);
        }
        if (typeof window !== 'undefined' && window) {
            addEventListenerSafe(window, 'copy', copyHandler, true);
            addEventListenerSafe(window, 'cut', cutHandler, true);
        }

        const copyToSystemClipboard = async (token, text) => {
            if (token !== __bsSystemCopyGrant) {
                return false;
            }
            const value = (text === null || typeof text === 'undefined')
                ? ''
                : (typeof text === 'string' ? text : ('' + text));
            // Копирование выполняется только нативным Clipboard API страницы.
            // DOM-fallback с textarea не используется: он помещал бы программно
            // копируемый текст в DOM, доступный обработчикам недоверенной страницы.
            if (!nativeWriteText) {
                return false;
            }
            try {
                await nativeWriteText(value);
                return true;
            } catch (err) {
                return false;
            }
        };

        try {
            Object.defineProperty(window, '__bsCopyToSystemClipboard', {
                value: copyToSystemClipboard,
                configurable: false,
                enumerable: false,
                writable: false
            });
        } catch (err) {}

        const enableSystemCopyMenu = (token, options) => {
            if (token !== __bsSystemCopyGrant) {
                return false;
            }
            if (window.__bsSystemCopyMenuInstalled) {
                return true;
            }
            window.__bsSystemCopyMenuInstalled = true;
            const opts = options && typeof options === 'object' ? options : {};
            const systemLabel = typeof opts.label === 'string' && opts.label
                ? opts.label
                : 'Копировать в системный буфер';
            const isolatedLabel = typeof opts.isolatedLabel === 'string' && opts.isolatedLabel
                ? opts.isolatedLabel
                : 'Копировать в изолированный буфер';
            let host = null;

            const closeMenu = () => {
                if (host && host.parentNode) {
                    host.parentNode.removeChild(host);
                }
                host = null;
                removeEventListenerSafe(document, 'mousedown', onOutside, true);
                removeEventListenerSafe(document, 'keydown', onKey, true);
                removeEventListenerSafe(window, 'scroll', closeMenu, true);
                removeEventListenerSafe(window, 'resize', closeMenu, true);
            };
            const onOutside = (e) => {
                if (host && !host.contains(e.target)) {
                    closeMenu();
                }
            };
            const onKey = (e) => {
                if (e.key === 'Escape') {
                    closeMenu();
                }
            };
            const selectedText = () => {
                try {
                    const el = document.activeElement;
                    if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
                        const start = el.selectionStart;
                        const end = el.selectionEnd;
                        if (typeof start === 'number' && typeof end === 'number' && end > start) {
                            return el.value.substring(start, end);
                        }
                    }
                    if (window.getSelection) {
                        return window.getSelection().toString();
                    }
                } catch (err) {}
                return '';
            };
            const makeItem = (text, handler) => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.textContent = text;
                btn.style.cssText = 'display:block;width:100%;padding:8px 14px;border:0;background:transparent;color:#1f1f1f;font:13px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;text-align:left;cursor:pointer;white-space:nowrap;';
                addEventListenerSafe(btn, 'mouseenter', () => {
                    btn.style.background = '#e9e9e9';
                });
                addEventListenerSafe(btn, 'mouseleave', () => {
                    btn.style.background = 'transparent';
                });
                addEventListenerSafe(btn, 'click', (ev) => {
                    if (!ev || ev.isTrusted !== true) {
                        return;
                    }
                    ev.preventDefault();
                    ev.stopPropagation();
                    handler();
                    closeMenu();
                });
                return btn;
            };
            const onContextMenu = (e) => {
                if (!e || e.isTrusted !== true) {
                    return;
                }
                const text = selectedText();
                if (!text) {
                    return;
                }
                e.preventDefault();
                closeMenu();
                host = document.createElement('div');
                host.setAttribute('data-bs-context-menu', '');
                host.style.cssText = 'position:fixed;z-index:2147483647;min-width:220px;padding:4px 0;background:#ffffff;border:1px solid rgba(0,0,0,0.16);border-radius:8px;box-shadow:0 8px 24px rgba(0,0,0,0.18);';
                host.appendChild(makeItem(systemLabel, () => {
                    copyToSystemClipboard(__bsSystemCopyGrant, text);
                }));
                host.appendChild(makeItem(isolatedLabel, () => {
                    saveIsolatedText(text);
                }));
                document.documentElement.appendChild(host);
                const rect = host.getBoundingClientRect();
                const x = Math.min(e.clientX, Math.max(0, window.innerWidth - rect.width - 4));
                const y = Math.min(e.clientY, Math.max(0, window.innerHeight - rect.height - 4));
                host.style.left = x + 'px';
                host.style.top = y + 'px';
                addEventListenerSafe(document, 'mousedown', onOutside, true);
                addEventListenerSafe(document, 'keydown', onKey, true);
                addEventListenerSafe(window, 'scroll', closeMenu, true);
                addEventListenerSafe(window, 'resize', closeMenu, true);
            };
            addEventListenerSafe(document, 'contextmenu', onContextMenu, true);
            return true;
        };

        try {
            Object.defineProperty(window, '__bsEnableSystemCopyMenu', {
                value: enableSystemCopyMenu,
                configurable: false,
                enumerable: false,
                writable: false
            });
        } catch (err) {}
    }
    return true;
})();
"""

GET_COPIED_CLIPBOARD_JS = """
(() => {
    try {
        if (window.__lastCopiedText) return window.__lastCopiedText;
        if (window.top && window.top.__lastCopiedText) return window.top.__lastCopiedText;
    } catch (e) {}
    return null;
})()
"""

SET_COPIED_CLIPBOARD_JS = """
((text) => {
    try {
        if (typeof window !== 'undefined') {
            window.__lastCopiedText = text;
            try {
                if (window.top && window.top !== window) {
                    window.top.__lastCopiedText = text;
                }
            } catch (e) {}
            try {
                if (window.parent && window.parent !== window) {
                    window.parent.__lastCopiedText = text;
                }
            } catch (e) {}
            return true;
        }
    } catch (e) {}
    return false;
})
"""


COPY_TO_SYSTEM_CLIPBOARD_JS = """
(async (token, text) => {
    try {
        if (typeof window !== 'undefined' && typeof window.__bsCopyToSystemClipboard === 'function') {
            return await window.__bsCopyToSystemClipboard(token, text);
        }
        if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText
            && !navigator.clipboard.writeText.__bsVirtualClipboard) {
            await navigator.clipboard.writeText(text);
            return true;
        }
    } catch (err) {}
    return false;
})
"""


ENABLE_SYSTEM_COPY_MENU_JS = """
(token, options) => {
    try {
        if (typeof window !== 'undefined' && typeof window.__bsEnableSystemCopyMenu === 'function') {
            return !!window.__bsEnableSystemCopyMenu(token, options || {});
        }
    } catch (err) {}
    return false;
}
"""


__all__ = [
    "COPY_TO_SYSTEM_CLIPBOARD_JS",
    "ENABLE_SYSTEM_COPY_MENU_JS",
    "GET_COPIED_CLIPBOARD_JS",
    "INSTALL_CLIPBOARD_HOOK_JS",
    "SET_COPIED_CLIPBOARD_JS",
]
