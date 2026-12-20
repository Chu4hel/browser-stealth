"""Песочница и изолированный виртуальный буфер обмена для браузерных сессий."""

from __future__ import annotations

import inspect
import json
from typing import Any

from browser_stealth.logging import get_logger

logger = get_logger(__name__)

INSTALL_CLIPBOARD_HOOK_JS = """
(() => {
    if (typeof window.__lastCopiedText === 'undefined') {
        window.__lastCopiedText = null;
    }
    if (!window.__clipboardHookInstalled) {
        window.__clipboardHookInstalled = true;

        let systemCopyAllowed = false;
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
        const nativeExecCommand = (() => {
            try {
                if (typeof Document !== 'undefined' && Document.prototype && Document.prototype.execCommand) {
                    return Document.prototype.execCommand;
                }
                if (typeof document !== 'undefined' && document && document.execCommand) {
                    return document.execCommand;
                }
            } catch (err) {}
            return null;
        })();

        function clearSelectionWithoutClipboard() {
            try {
                const el = document.activeElement;
                if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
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
                    if (sel && sel.rangeCount > 0 && sel.deleteFromDocument) {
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
                if (systemCopyAllowed) {
                    if (e.stopImmediatePropagation) {
                        e.stopImmediatePropagation();
                    }
                    return;
                }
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
                if (systemCopyAllowed) {
                    if (e.stopImmediatePropagation) {
                        e.stopImmediatePropagation();
                    }
                    return;
                }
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

        if (typeof document !== 'undefined' && document.addEventListener) {
            document.addEventListener('copy', copyHandler, true);
            document.addEventListener('cut', cutHandler, true);
        }
        if (typeof window !== 'undefined' && window.addEventListener) {
            window.addEventListener('copy', copyHandler, true);
            window.addEventListener('cut', cutHandler, true);
        }

        const copyToSystemClipboard = async (text) => {
            const value = String(text === null || typeof text === 'undefined' ? '' : text);
            let ok = false;
            try {
                if (nativeWriteText) {
                    await nativeWriteText(value);
                    ok = true;
                }
            } catch (err) {}
            if (!ok) {
                let area = null;
                try {
                    if (typeof document !== 'undefined' && document && document.body) {
                        area = document.createElement('textarea');
                        area.value = value;
                        area.setAttribute('readonly', '');
                        area.style.position = 'fixed';
                        area.style.top = '-9999px';
                        area.style.left = '-9999px';
                        document.body.appendChild(area);
                        area.focus();
                        area.select();
                        if (nativeExecCommand) {
                            systemCopyAllowed = true;
                            try {
                                ok = !!nativeExecCommand.call(document, 'copy');
                            } finally {
                                systemCopyAllowed = false;
                            }
                        }
                    }
                } catch (err) {
                    systemCopyAllowed = false;
                } finally {
                    if (area) {
                        try {
                            area.remove();
                        } catch (err) {}
                    }
                }
            }
            if (ok) {
                saveIsolatedText(value);
            }
            return ok;
        };

        try {
            Object.defineProperty(window, '__bsCopyToSystemClipboard', {
                value: copyToSystemClipboard,
                configurable: true,
                enumerable: false,
                writable: false
            });
        } catch (err) {}

        const enableSystemCopyMenu = (options) => {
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
                document.removeEventListener('mousedown', onOutside, true);
                document.removeEventListener('keydown', onKey, true);
                window.removeEventListener('scroll', closeMenu, true);
                window.removeEventListener('resize', closeMenu, true);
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
                btn.addEventListener('mouseenter', () => {
                    btn.style.background = '#e9e9e9';
                });
                btn.addEventListener('mouseleave', () => {
                    btn.style.background = 'transparent';
                });
                btn.addEventListener('click', (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    handler();
                    closeMenu();
                });
                return btn;
            };
            const onContextMenu = (e) => {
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
                    copyToSystemClipboard(text);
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
                document.addEventListener('mousedown', onOutside, true);
                document.addEventListener('keydown', onKey, true);
                window.addEventListener('scroll', closeMenu, true);
                window.addEventListener('resize', closeMenu, true);
            };
            document.addEventListener('contextmenu', onContextMenu, true);
            return true;
        };

        try {
            Object.defineProperty(window, '__bsEnableSystemCopyMenu', {
                value: enableSystemCopyMenu,
                configurable: true,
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


async def apply_clipboard_isolation(page_or_tab: Any) -> bool:
    """Применяет изолированный буфер обмена к странице/вкладке (Playwright, nodriver, Selenium).

    Предотвращает запись в системный буфер ОС и считывание системного буфера веб-страницами.

    Args:
        page_or_tab: Объект страницы Playwright (Page), вкладки nodriver (Tab) или Selenium WebDriver.

    Returns:
        True, если изоляция успешно установлена, иначе False.
    """
    if page_or_tab is None:
        return False

    success = False

    # 1. nodriver (CDP tab with send)
    if hasattr(page_or_tab, "send") and callable(page_or_tab.send):
        try:
            from nodriver.cdp import page as cdp_page

            res_send = page_or_tab.send(
                cdp_page.add_script_to_evaluate_on_new_document(source=INSTALL_CLIPBOARD_HOOK_JS)
            )
            if inspect.isawaitable(res_send):
                await res_send
            if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
                res_eval = page_or_tab.evaluate(INSTALL_CLIPBOARD_HOOK_JS)
                if inspect.isawaitable(res_eval):
                    await res_eval
            return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в nodriver: %s", exc)

    # 2. Playwright (Page / BrowserContext)
    if hasattr(page_or_tab, "add_init_script") and callable(page_or_tab.add_init_script):
        try:
            res_init = page_or_tab.add_init_script(INSTALL_CLIPBOARD_HOOK_JS)
            if inspect.isawaitable(res_init):
                await res_init
            if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
                res_eval = page_or_tab.evaluate(INSTALL_CLIPBOARD_HOOK_JS)
                if inspect.isawaitable(res_eval):
                    await res_eval
            return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в Playwright: %s", exc)

    # 3. Selenium
    if hasattr(page_or_tab, "execute_cdp_cmd") and callable(page_or_tab.execute_cdp_cmd):
        try:
            page_or_tab.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": INSTALL_CLIPBOARD_HOOK_JS},
            )
            if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
                page_or_tab.execute_script(INSTALL_CLIPBOARD_HOOK_JS)
            return True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена в Selenium CDP: %s", exc)

    # Fallback evaluate/execute_script
    if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
        try:
            res_eval = page_or_tab.evaluate(INSTALL_CLIPBOARD_HOOK_JS)
            if inspect.isawaitable(res_eval):
                await res_eval
            success = True
        except Exception as exc:
            logger.debug("Сбой установки изоляции буфера обмена через evaluate: %s", exc)

    return success


async def get_isolated_clipboard_text(page_or_tab: Any) -> str | None:
    """Извлекает скопированный в песочнице текст без обращения к системному буферу ОС.

    Args:
        page_or_tab: Объект страницы или вкладки.

    Returns:
        Текст последнего скопированного фрагмента или None.
    """
    if page_or_tab is None:
        return None

    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(GET_COPIED_CLIPBOARD_JS)
            if inspect.isawaitable(res):
                res = await res
            return str(res) if res is not None else None
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            res = page_or_tab.execute_script(GET_COPIED_CLIPBOARD_JS)
            return str(res) if res is not None else None
    except Exception as exc:
        logger.debug("Не удалось получить текст из изолированного буфера: %s", exc)

    return None


async def set_isolated_clipboard_text(page_or_tab: Any, text: str) -> bool:
    """Устанавливает текст в изолированный виртуальный буфер обмена страницы/вкладки.

    Args:
        page_or_tab: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.
        text: Текст для сохранения в изолированном буфере.

    Returns:
        True, если текст успешно установлен, иначе False.
    """
    if page_or_tab is None:
        return False

    script = f"({SET_COPIED_CLIPBOARD_JS})({json.dumps(text)})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            res = page_or_tab.execute_script(script)
            return bool(res)
    except Exception as exc:
        logger.debug("Не удалось установить текст в изолированный буфер: %s", exc)

    return False


COPY_TO_SYSTEM_CLIPBOARD_JS = """
(async (text) => {
    try {
        if (typeof window !== 'undefined' && typeof window.__bsCopyToSystemClipboard === 'function') {
            return await window.__bsCopyToSystemClipboard(text);
        }
        if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
            return true;
        }
    } catch (err) {}
    return false;
})
"""


async def copy_to_system_clipboard(page_or_tab: Any, text: str) -> bool:
    """Явно копирует текст в системный буфер обмена ОС в обход изоляции.

    Args:
        page_or_tab: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.
        text: Текст для копирования в системный буфер.

    Returns:
        True, если копирование выполнено, иначе False.
    """
    if page_or_tab is None:
        return False

    script = f"({COPY_TO_SYSTEM_CLIPBOARD_JS})({json.dumps(text, ensure_ascii=False)})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_async_script") and callable(
            page_or_tab.execute_async_script
        ):
            wrapper = (
                "const cb = arguments[arguments.length - 1];"
                f"Promise.resolve({script}).then((v) => cb(!!v), () => cb(false));"
            )
            return bool(page_or_tab.execute_async_script(wrapper))
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            res = page_or_tab.execute_script(script)
            return bool(res)
    except Exception as exc:
        logger.debug("Не удалось скопировать текст в системный буфер: %s", exc)

    return False


ENABLE_SYSTEM_COPY_MENU_JS = """
(options) => {
    try {
        if (typeof window !== 'undefined' && typeof window.__bsEnableSystemCopyMenu === 'function') {
            return !!window.__bsEnableSystemCopyMenu(options || {});
        }
    } catch (err) {}
    return false;
}
"""


async def enable_system_copy_menu(
    page_or_tab: Any,
    *,
    label: str = "Копировать в системный буфер",
    isolated_label: str = "Копировать в изолированный буфер",
) -> bool:
    """Включает собственное контекстное меню копирования при выделенном тексте.

    Меню открывается по ПКМ только при наличии выделения и заменяет нативное
    меню на этой странице; без выделения нативное меню ПКМ остаётся прежним.
    Требует предварительно установленной изоляции буфера обмена.

    Args:
        page_or_tab: Объект страницы Playwright, вкладки nodriver или драйвера Selenium.
        label: Текст пункта для копирования в системный буфер.
        isolated_label: Текст пункта для копирования в изолированный буфер.

    Returns:
        True, если меню включено, иначе False.
    """
    if page_or_tab is None:
        return False

    options = json.dumps({"label": label, "isolatedLabel": isolated_label}, ensure_ascii=False)
    script = f"({ENABLE_SYSTEM_COPY_MENU_JS})({options})"
    try:
        if hasattr(page_or_tab, "evaluate") and callable(page_or_tab.evaluate):
            res = page_or_tab.evaluate(script)
            if inspect.isawaitable(res):
                res = await res
            return bool(res)
        if hasattr(page_or_tab, "execute_script") and callable(page_or_tab.execute_script):
            return bool(page_or_tab.execute_script(script))
    except Exception as exc:
        logger.debug("Не удалось включить меню копирования буфера обмена: %s", exc)

    return False


__all__ = [
    "COPY_TO_SYSTEM_CLIPBOARD_JS",
    "ENABLE_SYSTEM_COPY_MENU_JS",
    "GET_COPIED_CLIPBOARD_JS",
    "INSTALL_CLIPBOARD_HOOK_JS",
    "SET_COPIED_CLIPBOARD_JS",
    "apply_clipboard_isolation",
    "copy_to_system_clipboard",
    "enable_system_copy_menu",
    "get_isolated_clipboard_text",
    "set_isolated_clipboard_text",
]
