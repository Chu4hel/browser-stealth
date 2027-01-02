"""JS-скрипты Playwright-адаптера локаторов (вынесены из playwright.py)."""

ELEMENT_AT_POINT_JS = """({ x, y, expectedState }) => {
              const isVisible = (el) => {
                if (!el || !el.isConnected) return false;
                const style = window.getComputedStyle(el);
                if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
                if (parseFloat(style.opacity || '1') === 0) return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
              };
              const isEnabled = (el) => Boolean(
                el && el.isConnected && !('disabled' in el && el.disabled)
                && el.getAttribute('aria-disabled') !== 'true'
              );
              const isEditable = (el) => {
                if (!el || !el.isConnected) return false;
                const tag = (el.tagName || '').toLowerCase();
                if (tag === 'textarea' || tag === 'select' || tag === 'input') {
                  return !el.readOnly && isEnabled(el);
                }
                return Boolean(el.isContentEditable) && isEnabled(el);
              };
              const stateOk = (el) => {
                if (!el || !el.isConnected) return false;
                if (expectedState === 'attached') return true;
                if (!isVisible(el)) return false;
                if (expectedState === 'visible') return true;
                if (!isEnabled(el)) return false;
                if (expectedState === 'enabled') return true;
                if (expectedState === 'editable') return isEditable(el);
                return false;
              };
              let stack = Array.from(document.elementsFromPoint(x, y) || []);
              let guard = 0;
              while (
                stack.length && stack[0].shadowRoot
                && typeof stack[0].shadowRoot.elementsFromPoint === 'function'
                && guard < 16
              ) {
                const inner = Array.from(stack[0].shadowRoot.elementsFromPoint(x, y) || []);
                if (!inner.length || inner[0] === stack[0]) break;
                stack = inner.concat(stack.slice(1));
                guard += 1;
              }
              const distinct = [];
              for (const el of stack) {
                if (!el || !el.isConnected) continue;
                let isAncestor = false;
                for (const chosen of distinct) {
                  if (
                    el.contains(chosen)
                    || (chosen.getRootNode && chosen.getRootNode().host === el)
                  ) {
                    isAncestor = true;
                    break;
                  }
                }
                if (!isAncestor) distinct.push(el);
              }
              const qualified = distinct.filter((el) => stateOk(el));
              if (!qualified.length) return { count: 0, candidates: [], element: null };
              const kindOf = (el) => {
                const role = ((el.getAttribute && el.getAttribute('role')) || '').toLowerCase();
                if (['button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'option', 'combobox'].includes(role)) return role;
                const tag = (el.tagName || '').toLowerCase();
                if (tag === 'button') return 'button';
                if (tag === 'a' && el.hasAttribute('href')) return 'link';
                if (tag === 'input' || tag === 'select' || tag === 'textarea') return tag;
                return 'element';
              };
              const candidates = qualified.map((el, index) => ({
                index,
                kind: kindOf(el),
                attached: true,
                visible: isVisible(el),
                enabled: isEnabled(el),
                editable: isEditable(el),
              }));
              return { count: qualified.length, candidates, element: qualified[0] };
            }"""

__all__ = ["ELEMENT_AT_POINT_JS"]
